"""Tests for the declare_returned_bags action and its example automation."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.setup import async_setup_component
from homeassistant.util.yaml import load_yaml, parse_yaml
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service

from rohlik_api import APIRequestFailedError, ReturnablesDeclaration, SessionExpiredError, UpcomingOrder

from custom_components.rohlikcz.const import DOMAIN

from fixtures_data import sample_api_data
from test_init import ENTRY_DATA

ROOT = Path(__file__).resolve().parents[1]
ORDERS = "rohlik_api.services.orders.OrderService"
CONFIRMATION = ReturnablesDeclaration(
    title="Hotovo, uvidíme se u dveří!",
    description="Váš seznam tašek k vrácení je připraven.",
    total_refund=None,
    currency="CZK",
)


def _order(order_id: int) -> UpcomingOrder:
    return UpcomingOrder.from_api({"id": order_id})


@pytest.fixture
def api():
    """Mock the library's order requests: (get_upcoming, declare_returnables)."""
    with (
        patch(
            "custom_components.rohlikcz.hub.RohlikAPI.get_data",
            new=AsyncMock(side_effect=lambda: sample_api_data()),
        ),
        patch(f"{ORDERS}.get_upcoming", new=AsyncMock(return_value=[_order(11), _order(22)])) as upcoming,
        patch(f"{ORDERS}.declare_returnables", new=AsyncMock(return_value=CONFIRMATION)) as declare,
    ):
        yield upcoming, declare


async def _setup(hass: HomeAssistant, **data) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, unique_id="123456", data={**ENTRY_DATA, **data}, options={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _declare(hass: HomeAssistant, entry: MockConfigEntry, **data):
    return await hass.services.async_call(
        DOMAIN,
        "declare_returned_bags",
        {"config_entry_id": entry.entry_id, **data},
        blocking=True,
        return_response=True,
    )


async def test_uses_the_next_order(hass: HomeAssistant, api) -> None:
    """Without an order ID the soonest upcoming order is used."""
    _, declare = api
    entry = await _setup(hass)

    response = await _declare(hass, entry, quantity=7)

    declare.assert_awaited_once_with(11, {85: 7})
    assert response == {
        "order_id": 11,
        "quantity": 7,
        "title": CONFIRMATION.title,
        "message": CONFIRMATION.description,
        "total_refund": None,
        "currency": "CZK",
    }


async def test_given_order_and_type(hass: HomeAssistant, api) -> None:
    """Explicit IDs are used as they are, without looking up the orders."""
    upcoming, declare = api
    entry = await _setup(hass)
    upcoming.reset_mock()

    await _declare(hass, entry, quantity=0, order_id=33, bag_type_id=90)

    declare.assert_awaited_once_with(33, {90: 0})
    upcoming.assert_not_awaited()


@pytest.mark.parametrize(
    ("orders", "error", "text"),
    [([], ServiceValidationError, "no upcoming order"), (None, HomeAssistantError, "could not be read")],
)
async def test_no_order(hass: HomeAssistant, api, orders, error, text) -> None:
    """No order and a failed lookup are told apart, and nothing is sent."""
    upcoming, declare = api
    entry = await _setup(hass)
    upcoming.return_value = orders

    with pytest.raises(error, match=text):
        await _declare(hass, entry, quantity=7)
    declare.assert_not_awaited()


async def test_ended_session_is_not_no_order(hass: HomeAssistant, api) -> None:
    """The order lookup has the session checked first: it would show no orders."""
    upcoming, _ = api
    entry = await _setup(hass)

    await _declare(hass, entry, quantity=7)

    upcoming.assert_awaited_once()
    # Short enough to notice an ended session, long enough for the report to
    # reuse the check (the library allows 10 seconds for a change).
    assert 0 < upcoming.await_args.kwargs["session_max_age"] <= 10


async def test_other_shop_needs_the_type(hass: HomeAssistant, api) -> None:
    """The bag type of the other shops is unknown, so it is never guessed."""
    _, declare = api
    entry = await _setup(hass, site="de")

    with pytest.raises(ServiceValidationError, match="Knuspr.de.*bag_type_id"):
        await _declare(hass, entry, quantity=7)
    declare.assert_not_awaited()

    await _declare(hass, entry, quantity=7, bag_type_id=5)
    declare.assert_awaited_once_with(11, {5: 7})


async def test_refusal_is_an_error(hass: HomeAssistant, api) -> None:
    """The shop's reason reaches the user, without asking to sign in again."""
    _, declare = api
    entry = await _setup(hass)
    declare.side_effect = APIRequestFailedError("Objednávku už nelze upravit.")

    with pytest.raises(HomeAssistantError, match="už nelze upravit"):
        await _declare(hass, entry, quantity=7)
    await hass.async_block_till_done()
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.parametrize("failing", [0, 1])
async def test_ended_session_asks_to_sign_in(hass: HomeAssistant, api, failing) -> None:
    """An ended session starts the reauth flow, whichever request notices it."""
    entry = await _setup(hass)
    api[failing].side_effect = SessionExpiredError("ended")

    with pytest.raises(HomeAssistantError):
        await _declare(hass, entry, quantity=7)
    await hass.async_block_till_done()
    assert [f["context"]["source"] for f in hass.config_entries.flow.async_progress()] == ["reauth"]


@pytest.mark.parametrize("quantity", [-1, "many", None])
async def test_invalid_quantity(hass: HomeAssistant, api, quantity) -> None:
    """A wrong number never reaches the shop."""
    entry = await _setup(hass)
    with pytest.raises(vol.Invalid):
        await _declare(hass, entry, quantity=quantity)
    api[1].assert_not_awaited()


def test_fields_match_the_schema() -> None:
    """services.yaml documents the action."""
    fields = load_yaml(ROOT / "custom_components/rohlikcz/services.yaml")["declare_returned_bags"]["fields"]
    assert set(fields) == {"config_entry_id", "quantity", "order_id", "bag_type_id"}


EVENT = "mobile_app_notification_action"
ORDER_SENSOR = "binary_sensor.rohlik_cz_next_order_made"


async def _setup_automation(hass: HomeAssistant, entry: MockConfigEntry) -> list:
    """Load the example automation; returns the notifications it sends."""
    notified = async_mock_service(hass, "notify", "mobile_app_your_phone")
    hass.states.async_set(ORDER_SENSOR, "off")
    hass.states.async_set("sensor.rohlik_cz_bags_amount", "7")
    text = (ROOT / "automations/declare_returned_bags.yaml").read_text(encoding="utf-8")
    config = parse_yaml(text.replace("XXXXXXXXXXXXXXXX", entry.entry_id))
    assert await async_setup_component(hass, "automation", {"automation": config})
    await hass.async_block_till_done()
    return notified


async def _place_order(hass: HomeAssistant) -> None:
    hass.states.async_set(ORDER_SENSOR, "off")
    hass.states.async_set(ORDER_SENSOR, "on")
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("reply", "refused", "sent", "title"),
    [
        ("7", False, 7, CONFIRMATION.title),
        (" 0 ", False, 0, CONFIRMATION.title),
        ("seven", False, None, "Bags not confirmed"),
        ("", False, None, "Bags not confirmed"),
        ("7", True, 7, "Bags not confirmed"),
    ],
)
async def test_example_automation(hass: HomeAssistant, api, reply, refused, sent, title) -> None:
    """The example asks after an order and sends only a number the user replied with."""
    _, declare = api
    entry = await _setup(hass)
    if refused:
        declare.side_effect = APIRequestFailedError("no")
    notified = await _setup_automation(hass, entry)

    await _place_order(hass)
    assert len(notified) == 1
    assert "You have 7." in notified[0].data["message"]
    declare.assert_not_awaited()

    action = notified[0].data["data"]["actions"][0]["action"]
    hass.bus.async_fire(EVENT, {"action": "SOMETHING_ELSE", "reply_text": "99"})
    hass.bus.async_fire(EVENT, {"action": action, "reply_text": reply})
    await hass.async_block_till_done()

    if sent is None:
        declare.assert_not_awaited()
    else:
        declare.assert_awaited_once_with(11, {85: sent})
    assert len(notified) == 2
    assert notified[1].data["title"] == title


async def test_example_asks_again_when_ignored(hass: HomeAssistant, api) -> None:
    """A question nobody answered does not block the next order's."""
    entry = await _setup(hass)
    notified = await _setup_automation(hass, entry)

    await _place_order(hass)
    await _place_order(hass)

    assert len(notified) == 2
    api[1].assert_not_awaited()


async def test_example_accepts_a_reply_after_a_restart(hass: HomeAssistant, api) -> None:
    """A late reply needs no run that is still waiting for it."""
    entry = await _setup(hass)
    notified = await _setup_automation(hass, entry)

    # Nothing asked since Home Assistant started: the question came before.
    hass.bus.async_fire(EVENT, {"action": "ROHLIK_BAGS", "reply_text": "4"})
    await hass.async_block_till_done()

    api[1].assert_awaited_once_with(11, {85: 4})
    assert [call.data["title"] for call in notified] == [CONFIRMATION.title]
