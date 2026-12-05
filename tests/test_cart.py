"""Tests for cart actions: cart-only re-read, failure reporting, races."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from rohlik_api import (
    APIRequestFailedError,
    Cart,
    CartItem,
    InvalidCredentialsError,
    ProductSearchResult,
    SearchResults,
)

from custom_components.rohlikcz.const import DOMAIN
from custom_components.rohlikcz.hub import RohlikAccount

from fixtures_data import sample_api_data
from test_init import ENTRY_DATA

CART_SERVICE = "rohlik_api.services.cart.CartService"


def _cart(total: float, *ids: str) -> Cart:
    return Cart(
        total_price=total,
        total_items=len(ids),
        can_make_order=False,
        products=[
            CartItem(id=i, cart_item_id=f"line-{i}", name=f"Item {i}", quantity=1, price=1.0)
            for i in ids
        ],
    )


@pytest.fixture
def get_data():
    """get_data returning a fresh data dict on each call (in-place writes don't leak)."""
    mock = AsyncMock(side_effect=lambda: sample_api_data())
    with patch("custom_components.rohlikcz.hub.RohlikAPI.get_data", new=mock):
        yield mock


@pytest.fixture
def cart_api():
    """Mock the library's cart requests (get_data is mocked, so no login happens)."""
    with (
        patch(f"{CART_SERVICE}.add_items", new=AsyncMock(side_effect=lambda items: [
            int(items[0]["product_id"])
        ])) as add_items,
        patch(f"{CART_SERVICE}.get_content", new=AsyncMock(return_value=_cart(42.0, "1"))) as get_content,
        patch(f"{CART_SERVICE}.delete_item", new=AsyncMock(return_value=None)) as delete_item,
    ):
        yield add_items, get_content, delete_item


@pytest.fixture
async def account(hass: HomeAssistant, get_data) -> RohlikAccount:
    entry = MockConfigEntry(domain=DOMAIN, unique_id="123456", data=ENTRY_DATA, options={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    get_data.reset_mock()
    return entry.runtime_data


def _entity_id(hass: HomeAssistant, domain: str, unique_id: str) -> str:
    return er.async_get(hass).async_get_entity_id(domain, DOMAIN, unique_id)


async def _add(hass: HomeAssistant, account: RohlikAccount, product_id=123, quantity=1):
    return await hass.services.async_call(
        DOMAIN,
        "add_to_cart",
        {"config_entry_id": account.config_entry.entry_id, "product_id": product_id, "quantity": quantity},
        blocking=True,
        return_response=True,
    )


async def test_add_rereads_only_the_cart(hass: HomeAssistant, account, get_data, cart_api) -> None:
    """Adding makes one add and one cart request, no full refresh, and updates entities."""
    add_items, get_content, _ = cart_api

    response = await _add(hass, account)

    assert response == {"added_products": [123]}
    add_items.assert_awaited_once_with([{"product_id": 123, "quantity": 1}])
    get_content.assert_awaited_once()
    get_data.assert_not_awaited()
    assert account.data["cart"].total_price == 42.0
    price = hass.states.get(_entity_id(hass, "sensor", "123456_cart_price"))
    assert float(price.state) == 42.0


async def test_add_failure_raises_and_still_rereads(
    hass: HomeAssistant, account, cart_api
) -> None:
    """add_items swallowing an error fails the action; the cart is re-read anyway."""
    add_items, get_content, _ = cart_api
    add_items.side_effect = None
    add_items.return_value = []

    with pytest.raises(HomeAssistantError) as exc:
        await _add(hass, account)

    assert str(exc.value) == "Could not confirm that product 123 was added to the cart"
    get_content.assert_awaited_once()


async def test_add_with_string_product_id(account, cart_api) -> None:
    """The hub compares ids as ints: a string id that was added counts as added."""
    assert await account.add_to_cart("123", 2) == {"added_products": [123]}


@pytest.mark.parametrize(
    "error", [APIRequestFailedError("down"), ValueError("bad json"), AttributeError("null"), TimeoutError()]
)
async def test_cart_reread_failure_keeps_data_and_availability(
    hass: HomeAssistant, account, cart_api, error
) -> None:
    """A failed re-read after a successful add: action succeeds, nothing else changes."""
    _, get_content, _ = cart_api
    get_content.side_effect = error
    before = account.data["cart"]

    assert await _add(hass, account) == {"added_products": [123]}

    assert account.data["cart"] is before
    assert account.last_update_success is True
    price = hass.states.get(_entity_id(hass, "sensor", "123456_cart_price"))
    assert price.state != "unavailable"


async def test_cart_reread_auth_failure_starts_reauth(hass: HomeAssistant, account, cart_api) -> None:
    _, get_content, _ = cart_api
    get_content.side_effect = InvalidCredentialsError("bad password")

    with patch.object(account.config_entry, "async_start_reauth") as reauth:
        assert await _add(hass, account) == {"added_products": [123]}

    reauth.assert_called_once()


async def test_cart_reread_while_coordinator_failed(hass: HomeAssistant, account, cart_api) -> None:
    """A cart re-read doesn't mark a failed coordinator as recovered."""
    account.last_update_success = False

    await account.async_refresh_cart()

    assert account.last_update_success is False
    assert account.data["cart"].total_price == 42.0


async def test_cart_reread_does_not_rearm_eta_poll(account, cart_api) -> None:
    with patch.object(account, "_schedule_eta_poll") as schedule:
        await account.async_refresh_cart()
    schedule.assert_not_called()


async def test_full_refresh_in_flight_keeps_newer_cart(
    hass: HomeAssistant, account, get_data, cart_api
) -> None:
    """A poll that fetched the cart before an add must not overwrite the re-read cart."""
    _, get_content, _ = cart_api
    release = asyncio.Event()
    fetched = asyncio.Event()

    async def slow_get_data():
        data = sample_api_data()  # cart fetched before the add: empty
        fetched.set()
        await release.wait()
        return data

    get_data.side_effect = slow_get_data
    refresh = hass.async_create_task(account.async_refresh())
    await fetched.wait()

    await account.add_to_cart(123, 1)  # re-reads the cart: total 42
    release.set()
    await refresh

    assert account.data["cart"].total_price == 42.0


async def test_full_refresh_in_flight_rereads_cart_once_more(
    hass: HomeAssistant, account, get_data, cart_api
) -> None:
    """A change made elsewhere after the add's re-read is not lost to the poll."""
    _, get_content, _ = cart_api
    get_content.side_effect = [_cart(42.0, "1"), _cart(50.0, "1", "X")]
    release = asyncio.Event()
    fetched = asyncio.Event()

    async def slow_get_data():
        data = sample_api_data()
        fetched.set()
        await release.wait()
        return data

    get_data.side_effect = slow_get_data
    refresh = hass.async_create_task(account.async_refresh())
    await fetched.wait()
    await account.add_to_cart(123, 1)  # re-read: 42
    release.set()
    await refresh

    assert get_content.await_count == 2
    assert account.data["cart"].total_price == 50.0


async def test_full_refresh_cart_reread_failure_keeps_add(
    hass: HomeAssistant, account, get_data, cart_api
) -> None:
    _, get_content, _ = cart_api
    get_content.side_effect = [_cart(42.0, "1"), APIRequestFailedError("down")]
    release = asyncio.Event()
    fetched = asyncio.Event()

    async def slow_get_data():
        data = sample_api_data()
        fetched.set()
        await release.wait()
        return data

    get_data.side_effect = slow_get_data
    refresh = hass.async_create_task(account.async_refresh())
    await fetched.wait()
    await account.add_to_cart(123, 1)
    release.set()
    await refresh

    assert account.data["cart"].total_price == 42.0
    assert account.last_update_success is True


async def test_concurrent_rereads_newest_wins_and_coalesce(account, cart_api) -> None:
    """Parallel adds: the last stored cart is the newest, and waiting re-reads coalesce."""
    _, get_content, _ = cart_api
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    responses = iter([_cart(1.0, "1"), _cart(3.0, "1", "2", "3")])

    async def get_content_impl():
        if not first_started.is_set():
            first_started.set()
            await release_first.wait()
        return next(responses)

    get_content.side_effect = get_content_impl

    first = asyncio.create_task(account.async_refresh_cart())
    await first_started.wait()
    # Two more cart changes land while the first re-read is in flight.
    second = asyncio.create_task(account.async_refresh_cart())
    third = asyncio.create_task(account.async_refresh_cart())
    await asyncio.sleep(0)
    release_first.set()
    await asyncio.gather(first, second, third)

    assert get_content.await_count == 2  # second and third share one re-read
    assert account.data["cart"].total_price == 3.0


async def test_reread_after_unload_is_noop(hass: HomeAssistant, account, cart_api) -> None:
    _, get_content, _ = cart_api
    assert await hass.config_entries.async_unload(account.config_entry.entry_id)

    await account.async_refresh_cart()

    get_content.assert_not_awaited()


async def test_todo_delete_batches_one_reread(hass: HomeAssistant, account, get_data, cart_api) -> None:
    """Removing several todo items deletes each and re-reads the cart once."""
    _, get_content, delete_item = cart_api
    account.data["cart"] = _cart(3.0, "1", "2", "3")
    account.async_update_listeners()
    entity_id = _entity_id(hass, "todo", "123456-cart")

    await hass.services.async_call(
        "todo",
        "remove_item",
        {"entity_id": entity_id, "item": ["line-1", "line-2", "line-3"]},
        blocking=True,
    )

    assert [c.args[-1] for c in delete_item.await_args_list] == ["line-1", "line-2", "line-3"]
    get_content.assert_awaited_once()
    get_data.assert_not_awaited()


async def test_delete_failure_reports_failed_items(account, cart_api) -> None:
    _, get_content, delete_item = cart_api
    delete_item.side_effect = [None, APIRequestFailedError("nope"), None]

    with pytest.raises(HomeAssistantError, match="Could not delete 1 of 3 cart items: b"):
        await account.delete_many_from_cart(["a", "b", "c"])

    assert delete_item.await_count == 3
    get_content.assert_awaited_once()


async def test_delete_all_fail(account, cart_api) -> None:
    _, get_content, delete_item = cart_api
    delete_item.side_effect = APIRequestFailedError("nope")

    with pytest.raises(HomeAssistantError, match="Could not delete 2 of 2"):
        await account.delete_many_from_cart(["a", "b"])

    get_content.assert_awaited_once()


async def test_delete_auth_failure_skips_reread(account, cart_api) -> None:
    """After an auth failure, no re-read logs in again with the bad credentials."""
    _, get_content, delete_item = cart_api
    delete_item.side_effect = InvalidCredentialsError("bad password")

    with (
        patch.object(account.config_entry, "async_start_reauth") as reauth,
        pytest.raises(HomeAssistantError),
    ):
        await account.delete_many_from_cart(["a", "b"])

    assert delete_item.await_count == 1
    get_content.assert_not_awaited()
    reauth.assert_called_once()


async def test_delete_unexpected_error_continues(account, cart_api) -> None:
    _, get_content, delete_item = cart_api
    delete_item.side_effect = [None, TypeError("odd"), None]

    with pytest.raises(HomeAssistantError, match="Could not delete 1 of 3 cart items: b"):
        await account.delete_many_from_cart(["a", "b", "c"])

    assert delete_item.await_count == 3
    get_content.assert_awaited_once()


def _search(*ids):
    return patch(
        "rohlik_api.services.products.ProductService.search",
        new=AsyncMock(return_value=SearchResults(
            results=[ProductSearchResult(id=i, name=f"P{i}", price="1 Kč") for i in ids]
        )),
    )


async def test_search_and_add_failed_add_raises(hass: HomeAssistant, account, cart_api) -> None:
    add_items, _, _ = cart_api
    add_items.side_effect = None
    add_items.return_value = []

    with _search(7), pytest.raises(HomeAssistantError) as exc:
        await hass.services.async_call(
            DOMAIN,
            "search_and_add_to_cart",
            {"config_entry_id": account.config_entry.entry_id, "product_name": "milk", "quantity": 1},
            blocking=True,
            return_response=True,
        )
    assert str(exc.value) == "Could not confirm that product 7 was added to the cart"


async def test_search_and_add_skips_results_without_id(account, cart_api) -> None:
    add_items, _, _ = cart_api
    with _search(None, 8):
        result = await account.search_and_add("milk", 1)
    assert result["success"] is True
    add_items.assert_awaited_once_with([{"product_id": 8, "quantity": 1}])


async def test_todo_create_failed_add_is_not_product_not_found(
    hass: HomeAssistant, account, cart_api
) -> None:
    add_items, _, _ = cart_api
    add_items.side_effect = None
    add_items.return_value = []
    entity_id = _entity_id(hass, "todo", "123456-cart")

    with _search(7), pytest.raises(HomeAssistantError) as exc:
        await hass.services.async_call(
            "todo", "add_item", {"entity_id": entity_id, "item": "milk"}, blocking=True
        )
    assert "Product not found" not in str(exc.value)
    assert "Could not confirm" in str(exc.value)


async def _queued_rereads(account, get_content, outcomes, waiters=2):
    """Run one re-read that blocks, queue `waiters` more behind it, then release."""
    started = asyncio.Event()
    release = asyncio.Event()
    results = iter(outcomes)

    async def impl():
        if not started.is_set():
            started.set()
            await release.wait()
        result = next(results)
        if isinstance(result, Exception):
            raise result
        return result

    get_content.side_effect = impl
    first = asyncio.create_task(account.async_refresh_cart())
    await started.wait()
    others = [asyncio.create_task(account.async_refresh_cart()) for _ in range(waiters)]
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(first, *others)


async def test_failed_reread_is_retried_by_a_waiting_request(account, cart_api) -> None:
    """A waiting cart action doesn't skip its re-read because the one covering it failed.

    Two actions queue behind an in-flight re-read; the next re-read covers both
    and fails, so the second one must retry.
    """
    _, get_content, _ = cart_api
    await _queued_rereads(
        account, get_content, [_cart(1.0, "1"), APIRequestFailedError("down"), _cart(7.0, "1")]
    )

    assert get_content.await_count == 3
    assert account.data["cart"].total_price == 7.0


async def test_outage_costs_two_rereads_not_one_per_request(account, cart_api) -> None:
    """In an outage the queued actions give up after a retry, not one timeout each."""
    _, get_content, _ = cart_api
    await _queued_rereads(
        account,
        get_content,
        [_cart(1.0, "1"), APIRequestFailedError("down"), APIRequestFailedError("down")],
        waiters=5,
    )

    assert get_content.await_count == 3
    assert account.data["cart"].total_price == 1.0


async def test_delete_auth_failure_reports_progress(account, cart_api) -> None:
    _, get_content, delete_item = cart_api
    delete_item.side_effect = [None, APIRequestFailedError("500"), InvalidCredentialsError("401")]

    with (
        patch.object(account.config_entry, "async_start_reauth"),
        pytest.raises(HomeAssistantError) as exc,
    ):
        await account.delete_many_from_cart(["a", "b", "c", "d"])

    assert "deleted 1 of 4 items, could not delete b" in str(exc.value)
    assert delete_item.await_count == 3
    get_content.assert_not_awaited()


async def test_cancelled_delete_does_not_reread(account, cart_api) -> None:
    _, get_content, delete_item = cart_api
    delete_item.side_effect = asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await account.delete_many_from_cart(["a"])

    get_content.assert_not_awaited()


async def test_search_request_failure_is_not_no_match(hass: HomeAssistant, account, cart_api) -> None:
    """A failed search request raises instead of reporting that nothing matched."""
    add_items, _, _ = cart_api
    entity_id = _entity_id(hass, "todo", "123456-cart")

    with (
        patch(
            "rohlik_api.services.products.ProductService.search",
            new=AsyncMock(return_value=None),
        ),
        pytest.raises(HomeAssistantError) as exc,
    ):
        await hass.services.async_call(
            "todo", "add_item", {"entity_id": entity_id, "item": "milk"}, blocking=True
        )

    assert str(exc.value) == 'Searching for "milk" failed'
    add_items.assert_not_awaited()


async def test_search_auth_failure_starts_reauth(account, cart_api) -> None:
    with (
        patch(
            "rohlik_api.services.products.ProductService.search",
            new=AsyncMock(side_effect=InvalidCredentialsError("401")),
        ),
        patch.object(account.config_entry, "async_start_reauth") as reauth,
        pytest.raises(HomeAssistantError, match="Product search failed"),
    ):
        await account.search_and_add("milk", 1)

    reauth.assert_called_once()


async def test_full_refresh_cart_reread_auth_failure_starts_reauth(
    hass: HomeAssistant, account, get_data, cart_api
) -> None:
    _, get_content, _ = cart_api
    get_content.side_effect = [_cart(42.0, "1"), InvalidCredentialsError("401")]
    release = asyncio.Event()
    fetched = asyncio.Event()

    async def slow_get_data():
        data = sample_api_data()
        fetched.set()
        await release.wait()
        return data

    get_data.side_effect = slow_get_data
    with patch.object(account.config_entry, "async_start_reauth") as reauth:
        refresh = hass.async_create_task(account.async_refresh())
        await fetched.wait()
        await account.add_to_cart(123, 1)
        release.set()
        await refresh

    reauth.assert_called_once()
    assert account.data["cart"].total_price == 42.0
