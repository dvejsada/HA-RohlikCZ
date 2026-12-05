# Cart changes: refresh only the cart, report failed adds — plan (rev. 2, after review)

Source: issue #121 (`add_to_cart` waits for a full account refresh), plus two
bugs found while reviewing it.

## Problems

1. **Full refresh after every cart change.** `RohlikAccount.add_to_cart` and
   `delete_from_cart` (`hub.py`) await `async_update()` → `async_refresh()` →
   `RohlikAPI.get_data()`: 11 sequential requests plus delivery tracking, for a
   change that only affects `data["cart"]`.
   - Latency: ~12 round trips for a one-request action (barcode scanner, voice).
   - Bursts: N adds → N full refreshes. Deleting N items from the cart todo list
     → N full refreshes.
   - Availability: `async_refresh()` swallows errors but sets
     `last_update_success = False`, so a hiccup on any unrelated request makes
     **every entity unavailable** right after a successful cart change.
2. **Failed adds report success.** `rohlik_api` `CartService.add_items` logs HTTP
   errors and omits the product from its return list instead of raising, so the
   `add_to_cart` action returns `{"added_products": []}` as a success.
3. **`search_and_add` ignores the add result** and always returns
   `"success": True` (also reached from the todo "create item" path).

## Design

### Cart-only refresh (hub.py)

New coordinator method:

```python
async def async_refresh_cart(self) -> None:
    """Re-fetch only the cart (one request) and notify entities.

    A failure is logged and leaves the current data and the coordinator's
    availability untouched; the next regular refresh catches up.
    """
    if self._closed or not self.data:
        return
    try:
        cart = await self._client.cart.get_content()
    except RohlikAPIError as err:
        _LOGGER.warning("Cart refresh failed: %s", err)
        return
    if self._closed:
        return
    self.data["cart"] = cart
    self.async_update_listeners()
```

- **Awaited, not backgrounded.** Keeps today's guarantee that the cart sensor
  and todo list are current when the action returns (automations may read them
  right after), at 1 extra request instead of 11.
- **In-place mutation + `async_update_listeners()`**, the pattern `refresh_slots`
  and `refresh_delivery_times` already use. Not `async_set_updated_data()`: that
  reschedules the 10-minute poll, so a steady stream of adds would postpone it
  indefinitely, and it would also flip `last_update_success` to True.
- `InvalidCredentialsError` is a `RohlikAPIError` subclass — swallowed here too;
  the regular refresh raises `ConfigEntryAuthFailed` and starts reauth.
- Known, accepted race: a regular full refresh already in flight can finish
  after the cart-only fetch and write a cart fetched before the add. It
  self-heals on the next poll; today's code has the same window.

### add_to_cart

```python
added = await self._client.cart.add_items([...])
if product_id not in added:
    raise HomeAssistantError(f"Rohlik did not add product {product_id} to the cart")
await self.async_refresh_cart()
return {"added_products": added}
```

- `product_id` is compared as `int` (`add_items` returns `int(product_id)`;
  service schema already coerces with `cv.positive_int`).
- No cart refresh on failure — nothing changed.
- Response shape on success is unchanged.

### delete_from_cart

```python
async def delete_from_cart(self, order_field_id: str, refresh: bool = True) -> None:
    await self._client.cart.delete_item(order_field_id)   # raises on failure
    if refresh:
        await self.async_refresh_cart()
```

`todo.async_delete_todo_items` deletes each uid with `refresh=False`, keeps its
per-item error logging, then calls `async_refresh_cart()` once in a `finally`
(N deletes → 1 cart fetch).

### search_and_add

Let `add_to_cart`'s `HomeAssistantError` propagate (no more unconditional
`"success": True`). The "no product matched" path keeps returning
`{"success": False, ...}` — unchanged contract.

- services.py `async_search_and_add_product_service`: re-raise
  `HomeAssistantError` as-is (its message is already user-facing); keep the
  generic wrap for other exceptions.
- todo.py `async_create_todo_item`: a `HomeAssistantError` from the add now
  propagates with its own message instead of being misreported as
  "Product not found".

### Out of scope

- `rohlikcz.update_data` still does a full refresh — that is its purpose.
- Fixing `add_items`' error swallowing in the library (separate repo); the
  integration check above covers it.

## Behaviour changes (for the changelog)

- `add_to_cart`, `search_and_add_to_cart`, and the cart todo list return after
  2 requests instead of ~12; other entities update at the next regular poll.
- `add_to_cart` / `search_and_add_to_cart` now **fail** when the shop rejects
  the add, instead of returning an empty/"success" response. The sample
  barcode automation then stops before its "added" announcement — desired.
- A transient error after a cart change no longer makes all entities
  unavailable.

## Tests (tests/test_cart.py)

Set up the entry with patched `get_data` (as `test_init.py` does), then patch
`rohlik_api` `CartService` methods:

1. `add_to_cart` calls `add_items` once, `get_content` once, `get_data` not
   again; `data["cart"]` replaced; cart price sensor state updated.
2. `add_items` returns `[]` → `HomeAssistantError`; `get_content` not called.
3. `get_content` raises `APIRequestFailedError` → action still succeeds,
   `last_update_success` stays True, old cart kept, entities stay available.
4. `delete_from_cart` → one `get_content`, no `get_data`.
5. Todo delete of 3 items → 3 `delete_item`, 1 `get_content`; still 1 fetch if
   one delete raises.
6. `search_and_add` with a failed add → raises; service call
   `rohlikcz.search_and_add_to_cart` raises `HomeAssistantError`.
7. Service `rohlikcz.add_to_cart` with `return_response=True` returns
   `{"added_products": [id]}`.
8. `async_refresh_cart` after unload (`_closed`) is a no-op.

Run the full suite (`pytest`) before pushing.

## Rev. 2 — changes after review

An independent review found problems in rev. 1. Implemented as follows (the
code is the reference; sections above describe rev. 1):

1. **The in-flight-poll race is new, not inherited.** HA runs every refresh
   under `_debounced_refresh.async_lock()`, so today's post-add refresh always
   queues behind a running poll. Fix: `_cart_version` is bumped on every
   cart-only write; `_async_update_data` snapshots it before `get_data()` and,
   if it changed, keeps `self.data["cart"]` (after its last await, so the
   coordinator stores the result before anything else runs).
2. **Concurrent cart actions** (the sample automation runs `mode: parallel`):
   `_cart_lock` serialises re-reads so an older response can't overwrite a
   newer one, and requests are coalesced: a re-read covers every request made
   before it started, so a waiting request it covers skips its own GET.
   A failed re-read also counts as covering them (no retry storm in an outage).
3. **Broad exception handling** in `async_refresh_cart`: `get_content` only
   converts aiohttp/timeout errors; a 200 HTML page or `"data": null` raises
   `JSONDecodeError`/`AttributeError`. Any exception is logged. The re-read is
   bounded by `CART_REFRESH_TIMEOUT` (10 s).
4. `add_to_cart` coerces `product_id` to `int` and checks `if not added`.
5. **Re-read the cart even when the add is not confirmed**: `add_items` also
   swallows timeouts, and a timed-out POST may have been applied. Message:
   "Could not confirm that product N was added to the cart".
6. Both service handlers re-raise `HomeAssistantError` unchanged (no double
   prefix, no misleading "Failed to search for product").
7. `InvalidCredentialsError` on any cart path starts reauth right away.
8. Todo create wraps non-HA errors in `HomeAssistantError`; `search_and_add`
   skips results without an id.
9. Batch deletes go through `delete_many_from_cart(ids)` (no public
   `refresh=False` flag); it tries every item, re-reads once in `finally`, and
   raises naming the items it could not delete (previously only logged).
10. The cart-only notify calls the base `async_update_listeners`, skipping the
    override's ETA bookkeeping, which would restart the ETA poll timer on
    every cart change near a delivery.
11. `add_to_cart` / `delete_many_from_cart` refuse to run after unload.
12. Readme notes the breaking change; `automations/add_to_cart.yaml` uses
    `continue_on_error` and announces a failed add.

Not done: checking that the product appears in the re-read cart (quantities
merge into existing lines, so presence says little); `refresh_slots` also
re-arms the ETA poll on each call (pre-existing, separate fix).

Tests: `tests/test_cart.py`.

## Rev. 3 — after code review

- The in-flight-poll guard (rev. 2, item 1) kept the re-read cart even when
  `get_data()` fetched a newer one (a change made in the app meanwhile). Now,
  when a cart re-read landed during the refresh, the refresh reads the cart
  once more under `_cart_lock` (falling back to the re-read cart on error).
- `delete_many_from_cart` skips the re-read after `InvalidCredentialsError`
  (it would only log in again with the bad credentials) and catches any
  per-item exception, so one odd failure doesn't abort the batch.
- Removed the now-unused `delete_from_cart`.
- ETA poll starvation (pre-existing): `_schedule_eta_poll` restarted the
  interval timer on every entity notify, so `refresh_slots` polled every 15 s
  postponed the ETA poll forever. It now keeps an armed interval poll that is
  due no later than the newly computed one; fixed points in time (window
  start, end of a delivered hold) are still re-armed. `refresh_slots` gained
  the `_closed` guard.

## Rev. 4 — second code review

- A failed cart re-read no longer counts as covering the requests waiting
  behind it: the next one retries. A second failure in a row does cover them,
  so an outage costs two timeouts, not one per queued action.
- The extra cart read in a full refresh logs failures at warning level and
  starts reauth on invalid credentials.
- `delete_many_from_cart` has no `finally` any more: the cart is re-read only
  after every item was tried, not on cancellation. An auth failure partway
  through says how many items were deleted and which failed before it.
- `search_and_add` raises when the search request itself fails (the library
  returns None) instead of reporting "no match", and starts reauth on invalid
  credentials during the search.
