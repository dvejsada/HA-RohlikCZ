"""Tests for the Shop Notification event entity.

All messages are made up. No real account data.
"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util.yaml import parse_yaml
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)
from rohlik_api import Notification, RohlikAPIError

from custom_components.rohlikcz.const import DOMAIN
from custom_components.rohlikcz.hub import NOTIFICATIONS_INTERVAL
from custom_components.rohlikcz.notifications import notifications_storage_key

from fixtures_data import sample_api_data

ROOT = Path(__file__).parent.parent
ENTRY_DATA = {CONF_EMAIL: "test@example.com", CONF_PASSWORD: "secret"}
PROFILE = "https://www.rohlik.cz/uzivatel/profil"


def message(number: int, link: str | None = PROFILE) -> Notification:
    return Notification(
        id=number, title=f"Title {number}", text=f"Text {number}", link=link,
        date="27.12.", clicked=False,
    )


@pytest.fixture
def shop(freezer):
    """The shop's answers (get_data, get_notifications) and the clock."""
    with (
        patch("custom_components.rohlikcz.hub.RohlikAPI.get_data",
              new=AsyncMock(side_effect=lambda: sample_api_data())) as data,
        patch("rohlik_api.services.account.AccountService.get_notifications",
              new=AsyncMock(return_value=[message(2), message(1)])) as notifications,
    ):
        yield SimpleNamespace(data=data, messages=notifications, clock=freezer)


async def _setup(hass: HomeAssistant, enabled: bool = True) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, unique_id="123456", data=ENTRY_DATA, options={})
    entry.add_to_hass(hass)
    if enabled:
        # As if the user had enabled the disabled-by-default entity.
        er.async_get(hass).async_get_or_create(
            "event", DOMAIN, "123456_shop_notification", config_entry=entry, disabled_by=None
        )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _entity_id(hass: HomeAssistant) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        "event", DOMAIN, "123456_shop_notification"
    )
    assert entity_id
    return entity_id


def _fired(hass: HomeAssistant, changes: list) -> list[int]:
    """IDs of the messages an automation on the entity's state would have seen."""
    ids = []
    for change in changes:
        old, new = change.data["old_state"], change.data["new_state"]
        if (
            change.data["entity_id"] == _entity_id(hass) and old and new
            and old.state != new.state
            and "unavailable" not in (old.state, new.state)
        ):
            ids.append(new.attributes["id"])
    return ids


async def _refresh(
    hass: HomeAssistant, shop: SimpleNamespace, entry: MockConfigEntry, due: bool = True
) -> None:
    account = entry.runtime_data
    if due and account._notifications_fetched is not None:
        account._notifications_fetched -= NOTIFICATIONS_INTERVAL
    await account.async_refresh()
    await _let_events_fire(hass, shop)


async def _let_events_fire(hass: HomeAssistant, shop: SimpleNamespace) -> None:
    for _ in range(4):
        shop.clock.tick(timedelta(seconds=1.5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


async def test_disabled_by_default_and_costs_nothing(hass: HomeAssistant, shop) -> None:
    entry = await _setup(hass, enabled=False)
    registry_entry = er.async_get(hass).async_get(_entity_id(hass))
    assert registry_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    await _refresh(hass, shop, entry)
    shop.messages.assert_not_awaited()


async def test_only_new_messages_fire_once(hass: HomeAssistant, shop) -> None:
    changes = async_capture_events(hass, "state_changed")
    entry = await _setup(hass)
    await _let_events_fire(hass, shop)
    # What was there before is old news.
    assert hass.states.get(_entity_id(hass)).state == "unknown"

    shop.messages.return_value = [message(3), message(2), message(1)]
    await _refresh(hass, shop, entry)
    state = hass.states.get(_entity_id(hass))
    assert {k: state.attributes[k] for k in ("event_type", "id", "title", "text", "link", "date")} == {
        "event_type": "received", "id": 3, "title": "Title 3", "text": "Text 3",
        "link": PROFILE, "date": "27.12.",
    }

    await _refresh(hass, shop, entry)
    assert _fired(hass, changes) == [3]


async def test_several_messages_fire_one_by_one_oldest_first(hass: HomeAssistant, shop) -> None:
    entry = await _setup(hass)
    changes = async_capture_events(hass, "state_changed")
    shop.messages.return_value = [message(5), message(4), message(3), message(2)]
    await _refresh(hass, shop, entry)
    assert _fired(hass, changes) == [3, 4, 5]


async def test_message_during_downtime_fires_once_after_restart(
    hass: HomeAssistant, shop, hass_storage
) -> None:
    entry = await _setup(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    stored = hass_storage[notifications_storage_key(entry.entry_id)]["data"]
    assert stored == {"last_id": 2}

    changes = async_capture_events(hass, "state_changed")
    shop.messages.return_value = [message(3), message(2)]
    for _ in range(2):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await _let_events_fire(hass, shop)
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    assert _fired(hass, changes) == [3]


async def test_fetched_hourly_and_retried_after_a_failure(hass: HomeAssistant, shop) -> None:
    entry = await _setup(hass)
    await _refresh(hass, shop, entry, due=False)
    assert shop.messages.await_count == 1

    changes = async_capture_events(hass, "state_changed")
    shop.messages.return_value = None
    await _refresh(hass, shop, entry)
    shop.messages.side_effect = RuntimeError("boom")
    await _refresh(hass, shop, entry, due=False)
    assert entry.runtime_data.last_update_success
    shop.messages.side_effect = None
    shop.messages.return_value = [message(3)]
    await _refresh(hass, shop, entry, due=False)
    assert shop.messages.await_count == 4
    assert _fired(hass, changes) == [3]


async def test_failed_refresh_keeps_waiting_messages(hass: HomeAssistant, shop) -> None:
    """Messages still queued when the shop stops answering fire afterwards."""
    entry = await _setup(hass)
    changes = async_capture_events(hass, "state_changed")
    account = entry.runtime_data
    shop.messages.return_value = [message(4), message(3)]
    account._notifications_fetched -= NOTIFICATIONS_INTERVAL
    await account.async_refresh()  # Fires 3; 4 is a second away.
    shop.data.side_effect = RohlikAPIError("down")
    await _refresh(hass, shop, entry)
    assert hass.states.get(_entity_id(hass)).state == "unavailable"

    shop.data.side_effect = lambda: sample_api_data()
    await _refresh(hass, shop, entry)
    assert _fired(hass, changes) == [3, 4]


async def test_empty_list_does_not_forget(hass: HomeAssistant, shop) -> None:
    entry = await _setup(hass)
    changes = async_capture_events(hass, "state_changed")
    shop.messages.return_value = []
    await _refresh(hass, shop, entry)
    shop.messages.return_value = [message(2), message(1)]
    await _refresh(hass, shop, entry)
    assert _fired(hass, changes) == []


async def test_first_message_of_an_empty_account_fires(hass: HomeAssistant, shop) -> None:
    shop.messages.return_value = []
    entry = await _setup(hass)
    changes = async_capture_events(hass, "state_changed")
    shop.messages.return_value = [message(7)]
    await _refresh(hass, shop, entry)
    assert _fired(hass, changes) == [7]


async def test_enabling_again_does_not_report_old_messages(hass: HomeAssistant, shop) -> None:
    entry = await _setup(hass)
    registry = er.async_get(hass)
    for disabled_by in (er.RegistryEntryDisabler.USER, None):
        registry.async_update_entity(_entity_id(hass), disabled_by=disabled_by)
        changes = async_capture_events(hass, "state_changed")
        shop.messages.return_value = [message(9), message(8)]
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        await _let_events_fire(hass, shop)
        assert _fired(hass, changes) == []


async def test_removing_the_entry_deletes_the_stored_state(
    hass: HomeAssistant, shop, hass_storage
) -> None:
    entry = await _setup(hass)
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert notifications_storage_key(entry.entry_id) not in hass_storage


async def _setup_automation(hass: HomeAssistant) -> list:
    """Load the example automation; returns the notifications it sends."""
    notified = async_mock_service(hass, "notify", "notify")
    text = (ROOT / "automations/shop_notification.yaml").read_text(encoding="utf-8")
    config = parse_yaml(text.replace("event.rohlik_cz_shop_notification", _entity_id(hass)))
    assert await async_setup_component(hass, "automation", {"automation": config})
    await hass.async_block_till_done()
    return notified


async def test_message_during_downtime_reaches_the_automation(
    hass: HomeAssistant, shop, hass_storage
) -> None:
    """Automations listen only once Home Assistant has started; events wait for that."""
    entry = await _setup(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    # Home Assistant starts again, with two messages waiting. Loading takes
    # longer than the pause between messages, and a refresh runs meanwhile.
    hass.set_state(CoreState.not_running)
    shop.messages.return_value = [message(4), message(3), message(2)]
    assert await hass.config_entries.async_setup(entry.entry_id)
    notified = await _setup_automation(hass)
    await _refresh(hass, shop, entry)
    hass.set_state(CoreState.starting)
    await _refresh(hass, shop, entry)
    assert hass_storage[notifications_storage_key(entry.entry_id)]["data"] == {"last_id": 2}

    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    assert notified == []
    shop.clock.tick(timedelta(seconds=10))
    await _let_events_fire(hass, shop)
    assert [call.data["title"] for call in notified] == ["Title 3", "Title 4"]


async def test_example_automation(hass: HomeAssistant, shop) -> None:
    """The example forwards account messages only, each once."""
    entry = await _setup(hass)
    notified = await _setup_automation(hass)

    shop.messages.return_value = [
        message(6), message(5, "https://www.rohlik.cz/tema/party"), message(4, None), message(3),
    ]
    await _refresh(hass, shop, entry)
    # A failed refresh in between repeats nothing.
    shop.data.side_effect = RohlikAPIError("down")
    await _refresh(hass, shop, entry)
    shop.data.side_effect = lambda: sample_api_data()
    await _refresh(hass, shop, entry)

    assert [(c.data["title"], c.data["message"]) for c in notified] == [
        ("Title 3", "Text 3"), ("Title 6", "Text 6"),
    ]
