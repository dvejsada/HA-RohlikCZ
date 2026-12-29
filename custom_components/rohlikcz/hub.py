from __future__ import annotations
import asyncio
import hashlib
import json
import logging
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.event import async_call_later, async_track_point_in_time
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from rohlik_api import (
    CourierPosition,
    DeliveryTracking,
    DeliverySlot,
    InvalidCredentialsError,
    LoginBlockedError,
    RohlikAPI,
    RohlikAPIError,
    Site,
    TrackingStatus,
    UpcomingOrder,
)

from .const import (
    BAG_TYPE_IDS, DOMAIN, get_site,
    DEFAULT_AUTO_REFRESH_ETA, DEFAULT_ETA_REFRESH_INTERVAL, DEFAULT_LAST_MILE_LEAD,
)
from .eta import MAX_OVERDUE, DeliveryEtaTracker, eta_storage_key, soonest_upcoming
from .notifications import NotificationTracker, notifications_storage_key
from .utils import get_earliest_order

#: How often the integration refreshes data from the Rohlik API.
UPDATE_INTERVAL = timedelta(seconds=600)
# The user has to sign in again: wrong credentials, an ended browser session (a
# subclass of InvalidCredentialsError), or a login the shop refuses.
SIGN_IN_ERRORS = (InvalidCredentialsError, LoginBlockedError)
#: The favourites list changes rarely and costs one request per 50 products,
#: so it is refreshed far less often than the rest of the data.
FAVOURITES_INTERVAL = timedelta(hours=1)
#: Likewise the shop's messages: they are rare and none is urgent.
NOTIFICATIONS_INTERVAL = timedelta(hours=1)

#: How old the last check of the browser session may be, in seconds, before an
#: empty list of upcoming orders is trusted.
ORDER_SESSION_MAX_AGE = 5

#: Longest a cart action waits for the cart re-read after its change is done.
CART_REFRESH_TIMEOUT = 10

#: Automatic ETA refresh runs from this long before the ETA ...
ETA_POLL_BEFORE = timedelta(minutes=30)
#: ... until this long after it.
ETA_POLL_AFTER = timedelta(minutes=10)

#: Delivery tracking is fetched once the soonest slot starts within this long.
TRACKING_LOOKAHEAD = timedelta(hours=4)
#: Kept tracking without a successful fetch for this long counts as unknown.
TRACKING_MAX_AGE = timedelta(minutes=15)
#: A courier position older than this (by its own timestamp, else by when the
#: tracking was fetched) is not shown on the map or used for the distance.
COURIER_POSITION_MAX_AGE = timedelta(minutes=5)
#: A delivered order's tracking is shown for this long after delivery.
DELIVERED_HOLD = timedelta(minutes=30)
#: Tracking of an order that left the upcoming list is dropped after this long.
LEFT_LIST_EXPIRY = timedelta(minutes=30)
#: Fetches for an order that left the upcoming list, to catch DELIVERED.
FINAL_FETCH_ATTEMPTS = 3
#: A delivered order is shown at least this long before the next order's
#: tracking replaces it, so "delivered" is always observable.
DELIVERED_MIN_SHOW = timedelta(minutes=5)
#: An order that answered 404 is asked again after this long.
NO_TRACKING_RETRY = timedelta(minutes=30)
#: Longest automatic refresh interval once the courier is close.
LATE_STAGE_INTERVAL = timedelta(seconds=60)
#: Latches and late-stage polling end at the latest this long after the slot end.
LATCH_HARD_CAP = timedelta(hours=4)
#: Statuses in which the courier is on the way or at the door.
COURIER_COMING = (TrackingStatus.ON_THE_WAY, TrackingStatus.ARRIVED, TrackingStatus.HANDING_OVER)


@dataclass
class TrackedOrder:
    """Delivery tracking of one order, as last fetched by the hub."""

    order_id: int
    tracking: DeliveryTracking
    fetched_at: datetime
    not_upcoming_since: datetime | None = None
    delivered_at: datetime | None = None
    final_fetches: int = 0

    def is_fresh(self, now: datetime) -> bool:
        """Whether the last successful fetch is recent enough to trust.

        A delivered order is final and never fetched again, so it stays
        fresh for its whole DELIVERED_HOLD.
        """
        return self.delivered_at is not None or now - self.fetched_at <= TRACKING_MAX_AGE

    def is_expired(self, now: datetime) -> bool:
        """Whether this tracking should be dropped altogether."""
        if self.delivered_at is not None and now - self.delivered_at > DELIVERED_HOLD:
            return True
        return (
            self.not_upcoming_since is not None
            and now - self.not_upcoming_since > LEFT_LIST_EXPIRY
        )

    def change_key(self) -> tuple:
        """What entities care about; seconds-level ETA jitter is ignored."""
        t = self.tracking
        eta = t.estimated_arrival
        position = t.courier_position
        return (
            self.order_id,
            t.status,
            eta.replace(second=0, microsecond=0) if eta else None,
            t.stops_before,
            t.early_delivery_requested,
            # The courier map and distance follow every reported move.
            (position.latitude, position.longitude, position.recorded_at) if position else None,
            t.progress.courier_location_stale if t.progress else None,
        )

_LOGGER = logging.getLogger(__name__)

_NOTIFICATIONS = {
    "en": {
        "title_progress": "Rohlik: Enrichment in progress",
        "title_complete": "Rohlik: Enrichment complete",
        "phase1": "Phase 1/2: Fetching item details for {count} orders...",
        "phase2": "Phase 2/2: Categorizing {count} products...",
        "phase2_progress": "Phase 2/2: Categorizing products: {done}/{total} ({pct}%)",
        "complete": (
            "Enrichment complete!\n"
            "Orders enriched: {orders_enriched}\n"
            "Products categorized: {products_categorized}\n"
            "Total orders: {total_orders} (enriched: {enriched_orders})\n"
            "Products in cache: {products_in_cache}"
        ),
    },
    "cs": {
        "title_progress": "Rohlik: Probíhá obohacování dat",
        "title_complete": "Rohlik: Obohacování dokončeno",
        "phase1": "Fáze 1/2: Stahování položek pro {count} objednávek...",
        "phase2": "Fáze 2/2: Kategorizace {count} produktů...",
        "phase2_progress": "Fáze 2/2: Kategorizace produktů: {done}/{total} ({pct} %)",
        "complete": (
            "Obohacování dokončeno!\n"
            "Obohacené objednávky: {orders_enriched}\n"
            "Kategorizované produkty: {products_categorized}\n"
            "Celkem objednávek: {total_orders} (obohacených: {enriched_orders})\n"
            "Produktů v mezipaměti: {products_in_cache}"
        ),
    },
}


#: Storage schema version for the order store.
STORE_VERSION = 3


class OrderStore:
    """Persistent storage for order history backed by Home Assistant's Store helper."""

    def __init__(self, hass: HomeAssistant, user_id: str):
        self._hass = hass
        self._user_id = user_id
        self._key = f"rohlikcz_{user_id}_orders"
        self._store: Store[dict] = Store(hass, STORE_VERSION, self._key)
        # Path of the pre-Store implementation, imported once if present.
        self._legacy_path = hass.config.path(".storage", f"{self._key}.json")
        self._data = self._default_data(user_id)

    @staticmethod
    def _default_data(user_id: str) -> dict:
        return {"version": STORE_VERSION, "user_id": user_id, "tracking_since": None,
                "backfill_complete": False, "orders": {}, "product_categories": {}}

    @classmethod
    async def async_create(cls, hass: HomeAssistant, user_id: str) -> "OrderStore":
        """Create and load an OrderStore asynchronously."""
        store = cls(hass, user_id)
        await store._async_load()
        return store

    async def _async_load(self) -> None:
        """Load from Store, importing the legacy JSON file on first run."""
        data = await self._store.async_load()
        if data is not None:
            self._data = data
            return

        # No Store data yet: import the legacy file if one exists.
        legacy = await self._hass.async_add_executor_job(self._load_legacy_sync)
        if legacy is not None:
            self._data = self._migrate_legacy(legacy, self._user_id)
            await self._store.async_save(self._data)
            await self._hass.async_add_executor_job(self._remove_legacy_sync)
            _LOGGER.info("Imported legacy order store for user %s into HA storage", self._user_id)

    def _load_legacy_sync(self) -> dict | None:
        """Read the legacy JSON file (blocking, run in executor)."""
        if not os.path.exists(self._legacy_path):
            return None
        try:
            with open(self._legacy_path, "r") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError) as err:
            _LOGGER.error("Failed to load legacy order store: %s", err)
            return None

    def _remove_legacy_sync(self) -> None:
        """Delete the legacy JSON file after a successful import."""
        try:
            os.remove(self._legacy_path)
        except OSError as err:
            _LOGGER.warning("Could not remove legacy order store file %s: %s", self._legacy_path, err)

    @staticmethod
    def _migrate_legacy(data: dict, user_id: str = "") -> dict:
        """Bring imported legacy data up to the current schema (v1/v2 -> v3)."""
        if not isinstance(data, dict):
            return OrderStore._default_data(user_id)
        data = dict(data)  # avoid mutating the caller's dict
        data.setdefault("orders", {})
        data.setdefault("product_categories", {})
        if "backfill_complete" not in data:
            # A store that already had a tracking_since had completed backfill.
            data["backfill_complete"] = data.get("tracking_since") is not None
        data["version"] = STORE_VERSION
        return data

    async def async_save(self) -> None:
        """Persist the order store asynchronously."""
        await self._store.async_save(self._data)

    def process_orders(self, orders: list) -> int:
        """Process a list of order dicts from the API. Returns count of new orders added.

        Note: Caller must call await async_save() after this if new_count > 0.
        """
        if not orders:
            return 0

        new_count = 0
        for order in orders:
            order_id = str(order.get("id", ""))
            if not order_id or order_id in self._data["orders"]:
                continue

            price_comp = order.get("priceComposition", {})
            if not isinstance(price_comp, dict):
                continue

            total = price_comp.get("total", {})
            if not isinstance(total, dict):
                continue
            amount = total.get("amount")
            if amount is None:
                continue

            try:
                amount = float(amount)
            except (ValueError, TypeError):
                continue

            order_time = order.get("orderTime", "")
            date_str = order_time[:10] if order_time else ""

            self._data["orders"][order_id] = {"date": date_str, "amount": amount}
            new_count += 1

        if new_count > 0:
            if not self._data["tracking_since"]:
                self._data["tracking_since"] = dt_util.now().isoformat()
            _LOGGER.info(f"Added {new_count} new orders to store. Total: {len(self._data['orders'])}")

        return new_count

    @property
    def orders(self) -> dict:
        return self._data["orders"]

    @property
    def tracking_since(self) -> str | None:
        return self._data.get("tracking_since")

    @property
    def backfill_complete(self) -> bool:
        """Whether the initial full order history download has finished."""
        return self._data.get("backfill_complete", False)

    def mark_backfill_complete(self) -> None:
        """Mark the initial backfill as done (caller must async_save)."""
        self._data["backfill_complete"] = True

    def yearly_total(self, year: str) -> float:
        """Sum of order amounts for a given year (e.g. '2026')."""
        return sum(
            o["amount"] for o in self._data["orders"].values()
            if o["date"].startswith(year)
        )

    def yearly_count(self, year: str) -> int:
        """Count of orders for a given year."""
        return sum(1 for o in self._data["orders"].values() if o["date"].startswith(year))

    def yearly_enriched_count(self, year: str) -> int:
        """Count of enriched orders (with item details) for a given year."""
        return sum(1 for o in self._data["orders"].values() if o["date"].startswith(year) and "items" in o)

    def yearly_breakdown(self) -> dict[str, dict]:
        """Per-year totals and counts for every tracked year.

        Returns a mapping like {"2025": {"total": 1234.5, "order_count": 12}, ...}
        sorted by year descending (most recent first).
        """
        breakdown: dict[str, dict] = {}
        for order in self._data["orders"].values():
            date = order.get("date") or ""
            year = date[:4]
            if len(year) != 4:
                continue
            entry = breakdown.setdefault(year, {"total": 0.0, "order_count": 0})
            entry["total"] += order["amount"]
            entry["order_count"] += 1

        for entry in breakdown.values():
            entry["total"] = round(entry["total"], 2)

        return {year: breakdown[year] for year in sorted(breakdown, reverse=True)}

    def alltime_total(self) -> float:
        """Sum of all order amounts."""
        return sum(o["amount"] for o in self._data["orders"].values())

    def alltime_count(self) -> int:
        """Count of all orders."""
        return len(self._data["orders"])

    def first_order_date(self) -> str | None:
        """Date of the earliest order."""
        dates = [o["date"] for o in self._data["orders"].values() if o["date"]]
        return min(dates) if dates else None

    def add_items_to_order(self, order_id: str, items: list) -> bool:
        """Add item details to an existing order. Returns True if added."""
        if order_id not in self._data["orders"]:
            return False
        if "items" in self._data["orders"][order_id]:
            return False  # Already has items
        self._data["orders"][order_id]["items"] = items
        return True

    def update_product_categories(self, categories_map: dict[int, list]) -> int:
        """Update the product->category cache. Returns count of new entries.

        Note: Caller must call await async_save() after this if new_count > 0.
        """
        new_count = 0
        for pid, cats in categories_map.items():
            pid_str = str(pid)
            if pid_str not in self._data["product_categories"]:
                # Store simplified: {pid: {l0: name, l1: name, l2: name, l3: name}}
                cat_dict = {}
                for cat in cats:
                    level = cat.get("level")
                    if level is not None:
                        cat_dict[f"l{level}"] = cat.get("name", "Unknown")
                self._data["product_categories"][pid_str] = cat_dict
                new_count += 1
        return new_count

    def get_product_category(self, product_id: int, level: int = 1) -> str:
        """Get category name for a product at a given level. Returns 'Uncategorized' if not found."""
        pid_str = str(product_id)
        cat_data = self._data.get("product_categories", {}).get(pid_str, {})
        return cat_data.get(f"l{level}", "Uncategorized")

    def _is_discontinued(self, product_id: int) -> bool:
        """Check if a product is discontinued (has sentinel 'Discontinued' category)."""
        pid_str = str(product_id)
        cat_data = self._data.get("product_categories", {}).get(pid_str, {})
        return cat_data.get("l1") == "Discontinued"

    @property
    def unenriched_order_ids(self) -> list[str]:
        """Order IDs that don't have item details yet."""
        return [oid for oid, o in self._data["orders"].items() if "items" not in o]

    @property
    def enriched_count(self) -> int:
        """Count of orders with item details."""
        return sum(1 for o in self._data["orders"].values() if "items" in o)

    @property
    def cached_product_count(self) -> int:
        """Count of products with cached categories."""
        return len(self._data.get("product_categories", {}))

    def uncategorized_product_ids(self) -> list[int]:
        """Product IDs found in enriched orders but not yet in category cache."""
        known = set(self._data.get("product_categories", {}).keys())
        found = set()
        for order in self._data["orders"].values():
            for item in order.get("items", []):
                pid = item.get("id")
                if pid is not None:
                    found.add(str(pid))
        return [int(pid) for pid in found - known]

    def category_totals(self, year: str | None = None, level: int = 1, hide_discontinued: bool = False) -> list[dict]:
        """Aggregate spending by category at given level. Optionally filter by year/month prefix.

        Returns sorted list: [{"name": "Dairy", "spent": 5000.0, "units": 200, "avg_unit_price": 25.0}]
        """
        from collections import defaultdict
        cats = defaultdict(lambda: {"spent": 0.0, "units": 0})

        for order in self._data["orders"].values():
            if year and not order["date"].startswith(year):
                continue
            for item in order.get("items", []):
                pid = item.get("id")
                if hide_discontinued and pid and self._is_discontinued(pid):
                    continue
                cat_name = self.get_product_category(pid, level) if pid else "Uncategorized"
                cats[cat_name]["spent"] += item.get("price", 0)
                cats[cat_name]["units"] += item.get("quantity", 1)

        if hide_discontinued:
            cats.pop("Discontinued", None)

        result = []
        for name, vals in cats.items():
            avg = round(vals["spent"] / vals["units"], 2) if vals["units"] > 0 else 0.0
            result.append({
                "name": name,
                "spent": round(vals["spent"], 2),
                "units": vals["units"],
                "avg_unit_price": avg,
            })
        result.sort(key=lambda x: x["spent"], reverse=True)
        return result

    def item_totals(self, year: str | None = None, hide_discontinued: bool = False) -> list[dict]:
        """Aggregate spending by individual product. Optionally filter by year.

        Returns sorted list: [{"name": "Tchibo Barista", "id": 1328327, "spent": 500.0, "units": 10, "avg_unit_price": 50.0}]
        """
        from collections import defaultdict
        items = defaultdict(lambda: {"name": "", "spent": 0.0, "units": 0})

        for order in self._data["orders"].values():
            if year and not order["date"].startswith(year):
                continue
            for item in order.get("items", []):
                pid = item.get("id")
                if not pid:
                    continue
                if hide_discontinued and self._is_discontinued(pid):
                    continue
                items[pid]["name"] = item.get("name", "Unknown")
                items[pid]["spent"] += item.get("price", 0)
                items[pid]["units"] += item.get("quantity", 1)

        result = []
        for pid, vals in items.items():
            avg = round(vals["spent"] / vals["units"], 2) if vals["units"] > 0 else 0.0
            result.append({
                "name": vals["name"],
                "id": pid,
                "spent": round(vals["spent"], 2),
                "units": vals["units"],
                "avg_unit_price": avg,
            })
        result.sort(key=lambda x: x["spent"], reverse=True)
        return result


class RohlikAccount(DataUpdateCoordinator[dict]):
    """RohlikCZ account modelled as a Home Assistant data update coordinator."""

    def __init__(
        self,
        hass: HomeAssistant,
        username: str,
        password: str,
        analytics: list[str] | None = None,
        top_n: int = 10,
        hide_discontinued: bool = True,
        entry: ConfigEntry | None = None,
        site: str | None = None,
        auto_refresh_eta: bool = DEFAULT_AUTO_REFRESH_ETA,
        eta_refresh_interval: int = DEFAULT_ETA_REFRESH_INTERVAL,
        last_mile_lead: int = DEFAULT_LAST_MILE_LEAD,
        session_cookie: str | None = None,
    ) -> None:
        """Initialize account info.

        With ``session_cookie`` the account uses that browser session, and the
        username and password are ignored.
        """
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
            config_entry=entry,
        )
        self._username: str = username
        self._password: str = password
        self._site: Site = get_site(site)
        # get_time_zone is cached; async_setup_entry preloads the zone off the
        # event loop, so this does no file I/O there.
        self._timezone: ZoneInfo = dt_util.get_time_zone(self._site.timezone)
        # A dedicated, HA-managed aiohttp session (own cookie jar) keeps each
        # account's auth cookies isolated from other integrations and from a
        # second Rohlik account. The client logs in lazily and re-authenticates
        # transparently on a 401, reusing this session across calls.
        self._session = async_create_clientsession(hass)
        if session_cookie:
            self._client = RohlikAPI.from_session_cookie(
                session_cookie, base_url=self._site.base_url, session=self._session
            )
        else:
            self._client = RohlikAPI(
                self._username, self._password, base_url=self._site.base_url, session=self._session
            )
        self._order_store: OrderStore | None = None
        self._last_refresh: datetime | None = None
        # The soonest order's delivery ETA, shared by the delivery-time entities.
        self._eta = DeliveryEtaTracker(
            hass,
            eta_storage_key(entry.entry_id) if entry is not None else None,
            self._timezone,
        )
        self._eta_stale_unsub: CALLBACK_TYPE | None = None
        self._eta_poll_unsub: CALLBACK_TYPE | None = None
        # When the armed ETA poll is due (None when none is armed).
        self._eta_poll_due: datetime | None = None
        # Live delivery tracking (kept outside self.data, which stays raw JSON).
        self._tracked: TrackedOrder | None = None
        # Orders that answered 404, with when: asked again after NO_TRACKING_RETRY.
        self._no_tracking: dict[int, datetime] = {}
        self._closed = False
        self._auto_refresh_eta = auto_refresh_eta
        self._eta_refresh_interval = timedelta(seconds=eta_refresh_interval)
        self._last_mile_lead = timedelta(minutes=last_mile_lead)
        # _store_lock guards brief in-memory store mutations (contended by the
        # refresh cycle). _enrich_lock serializes whole enrichment runs and may
        # be held across network I/O without blocking the refresh.
        self._store_lock = asyncio.Lock()
        self._enrich_lock = asyncio.Lock()
        # Cart-only refreshes after cart actions (see async_refresh_cart).
        # _cart_lock serialises the re-reads so a slower, older response can't
        # overwrite a newer one. _cart_requested counts requests; _cart_covered
        # is the request count the last finished re-read started after, so
        # waiting requests it already covers skip their own. A failed re-read
        # covers nothing the first time (a waiting request retries) but does
        # after a second failure in a row (_cart_failed), so an outage costs
        # two timeouts, not one per request. _cart_version changes on each
        # write, so a full refresh in flight keeps the newer cart.
        self._cart_lock = asyncio.Lock()
        self._cart_requested = 0
        self._cart_covered = 0
        self._cart_failed = False
        self._cart_version = 0
        self._analytics: list[str] = analytics or []
        self._top_n: int = top_n
        self._hide_discontinued: bool = hide_discontinued
        # Line items of the earliest upcoming order (see next_order_items) and
        # the (order id, item count, total) they were fetched for, so the extra
        # request only runs when the order is new or has changed.
        self._next_order_items: list[dict[str, Any]] = []
        self._next_order_items_key: tuple | None = None
        # Delivery windows built from the last timeslots payload (see
        # delivery_slots), so they are parsed once per refresh, not per read.
        self._slots_source: Any = None
        self._slots: list[dict[str, Any]] = []
        self._slots_revision = ""
        # The user's favourite products (see favourites) and when they were
        # last fetched; None until the first successful fetch.
        self._favourites: list[dict[str, Any]] | None = None
        self._favourites_fetched: datetime | None = None
        # The shop's messages not reported yet, and when they were last fetched.
        self._notifications = NotificationTracker(
            hass, notifications_storage_key(entry.entry_id) if entry is not None else None
        )
        self._notifications_fetched: datetime | None = None

    @property
    def analytics_enabled(self) -> bool:
        """Whether any analytics level is selected."""
        return len(self._analytics) > 0

    @property
    def analytics(self) -> list[str]:
        """Selected analytics levels."""
        return self._analytics

    @property
    def top_n(self) -> int:
        """Number of top items to include in sensor attributes."""
        return self._top_n

    @property
    def hide_discontinued(self) -> bool:
        """Whether to exclude discontinued products from top N."""
        return self._hide_discontinued

    @property
    def eta(self) -> DeliveryEtaTracker:
        """Delivery ETA of the soonest upcoming order."""
        return self._eta

    @property
    def last_mile_lead(self) -> timedelta:
        """How long before the ETA the Last Mile sensor turns on."""
        return self._last_mile_lead

    @property
    def currency(self) -> str:
        """ISO currency code of the account's shop, e.g. ``CZK``."""
        return self._site.currency

    @property
    def timezone(self) -> ZoneInfo:
        """Local timezone of the account's shop."""
        return self._timezone

    @property
    def has_address(self) -> bool:
        return bool((self.data or {}).get("next_delivery_slot"))

    @property
    def device_info(self) -> DeviceInfo:
        """ Provides a device info. """
        return {"identifiers": {(DOMAIN, self.data["login"]["data"]["user"]["id"])}, "name": self.data["login"]["data"]["user"]["name"], "manufacturer": self._site.name}

    @property
    def account_name(self) -> str:
        """Provides display name for the account holder.

        Note: ``name`` is reserved by DataUpdateCoordinator, so the account's
        display name is exposed separately.
        """
        return self.data["login"]["data"]["user"]["name"]

    @property
    def unique_id(self) -> str:
        """Return the unique ID for this account."""
        return self.data["login"]["data"]["user"]["id"]

    @property
    def is_ordered(self) -> bool:
        return len(self.data.get('next_order') or []) > 0

    @property
    def next_order_items(self) -> list[dict[str, Any]]:
        """Line items (name, quantity, price, image …) of the earliest upcoming order."""
        return self._next_order_items

    @property
    def order_store(self) -> OrderStore | None:
        return self._order_store

    @property
    def last_refresh(self) -> datetime | None:
        """Timestamp of the last data fetch from the API."""
        return self._last_refresh

    @callback
    def async_update_listeners(self) -> None:
        """Resolve the ETA, re-arm the timers that depend on it, notify entities."""
        # After unload, a late update (e.g. an in-flight service call) must
        # not touch the ETA state or arm timers.
        if not self._closed:
            self._eta.update(self.data, self.tracking, self.tracking_order_id)
            self._arm_eta_stale_timer()
            self._schedule_eta_poll()
        super().async_update_listeners()

    # ---------------------------------------------------------- delivery tracking

    @property
    def tracking(self) -> DeliveryTracking | None:
        """The tracked order's delivery tracking, if fresh and not expired."""
        tracked = self._tracked
        now = dt_util.utcnow()
        if tracked is None or not tracked.is_fresh(now) or tracked.is_expired(now):
            return None
        return tracked.tracking

    @property
    def courier_position(self) -> CourierPosition | None:
        """The courier's current position, or None.

        Only while the courier is on the way or at the door, never a position
        the shop itself flags as stale, and never one older than
        COURIER_POSITION_MAX_AGE (see courier_position_valid_until).
        """
        valid_until = self.courier_position_valid_until
        if valid_until is None or dt_util.utcnow() > valid_until:
            return None
        return self.tracking.courier_position if self.tracking else None

    @property
    def courier_position_valid_until(self) -> datetime | None:
        """When the current courier position stops being shown (UTC), or None.

        Measured from the position's own timestamp, or from the fetch when it
        has none, so a frozen position (failed fetches, rare refreshes) does
        not linger on the map until the whole tracking expires.
        """
        tracking = self.tracking
        tracked = self._tracked
        if (
            tracking is None
            or tracked is None
            or tracking.status not in COURIER_COMING
            or tracking.progress is None
            or tracking.progress.courier_location_stale
            or (position := tracking.courier_position) is None
        ):
            return None
        # A timestamp ahead of the fetch (clock skew) counts from the fetch.
        recorded = position.recorded_at
        since = min(recorded, tracked.fetched_at) if recorded is not None else tracked.fetched_at
        return since + COURIER_POSITION_MAX_AGE

    @property
    def courier_distance(self) -> float | None:
        """Straight-line metres from the current courier position to the address."""
        tracking = self.tracking
        position = self.courier_position
        if tracking is None or position is None or tracking.destination is None:
            return None
        return position.distance_to(tracking.destination)

    @property
    def tracking_order_id(self) -> int | None:
        """The order ID of the valid tracking (from the hub, not the response)."""
        return self._tracked.order_id if self._tracked is not None and self.tracking else None

    @property
    def tracked_order(self) -> TrackedOrder | None:
        """The raw tracked-order state (for diagnostics)."""
        return self._tracked

    @property
    def tracking_valid_until(self) -> datetime | None:
        """When the current tracking stops counting as valid (UTC), or None."""
        tracked = self._tracked
        if tracked is None or self.tracking is None:
            return None
        limits = []
        if tracked.delivered_at is None:
            limits.append(tracked.fetched_at + TRACKING_MAX_AGE)
        else:
            limits.append(tracked.delivered_at + DELIVERED_HOLD)
        if tracked.not_upcoming_since is not None:
            limits.append(tracked.not_upcoming_since + LEFT_LIST_EXPIRY)
        return min(limits)

    async def _fetch_tracking(self, order_id: int) -> tuple[str, DeliveryTracking | None]:
        """Fetch tracking: ("ok", t), ("not_found", None) or ("failed", None)."""
        try:
            tracking = await self._client.orders.get_delivery_tracking(
                order_id, raise_on_error=True
            )
        except (RohlikAPIError, ValueError, TypeError) as err:
            _LOGGER.debug("Delivery tracking for order %s failed: %s", order_id, err)
            return "failed", None
        if tracking is None:
            return "not_found", None
        return "ok", tracking

    def _store_tracking(self, order_id: int, tracking: DeliveryTracking, now: datetime) -> bool:
        """Store a successful fetch. Returns True when it just became DELIVERED."""
        tracked = self._tracked
        if tracked is None or tracked.order_id != order_id:
            tracked = self._tracked = TrackedOrder(order_id, tracking, now)
        else:
            tracked.tracking = tracking
            tracked.fetched_at = now
        if tracking.is_delivered and tracked.delivered_at is None:
            tracked.delivered_at = now
            return True
        return False

    async def _async_refresh_tracking(self, data: dict | None) -> tuple[bool, bool]:
        """Refresh delivery tracking from fresh coordinator ``data``.

        Returns (changed, just_delivered). Never raises: tracking is optional.
        """
        now = dt_util.utcnow()
        before = self._tracking_key(now)
        just_delivered = False
        raw_orders = (data or {}).get("next_order")
        if raw_orders is not None:  # None: the upcoming request failed, keep state
            upcoming = UpcomingOrder.list_from_api(raw_orders)
            upcoming_ids = {order.id for order in upcoming}
            soonest, _raw = soonest_upcoming(data)
            tracked = self._tracked

            # The tracked order left the upcoming list (delivered or cancelled).
            if tracked is not None:
                if tracked.order_id in upcoming_ids:
                    tracked.not_upcoming_since = None
                elif tracked.not_upcoming_since is None:
                    tracked.not_upcoming_since = now

            self._no_tracking = {
                order_id: at
                for order_id, at in self._no_tracking.items()
                if now - at < NO_TRACKING_RETRY
            }

            # 1. A tracked order that left the list: fetch it again to catch
            #    DELIVERED (bounded), independently of the next order.
            if (
                tracked is not None
                and tracked.not_upcoming_since is not None
                and not tracked.tracking.is_delivered
                and tracked.final_fetches < FINAL_FETCH_ATTEMPTS
            ):
                tracked.final_fetches += 1
                outcome, tracking = await self._fetch_tracking(tracked.order_id)
                if outcome == "ok" and tracking is not None:
                    just_delivered = self._store_tracking(tracked.order_id, tracking, now)
                elif outcome == "not_found":
                    self._tracked = None

            # 2. The soonest order, once its slot is within the lookahead; a
            #    just-delivered other order is shown for DELIVERED_MIN_SHOW first.
            held = self._tracked
            showing_delivered = (
                held is not None
                and held.delivered_at is not None
                and now - held.delivered_at < DELIVERED_MIN_SHOW
                and soonest is not None
                and held.order_id != soonest.id
            )
            if (
                soonest is not None
                and not showing_delivered
                and soonest.id not in self._no_tracking
                and (
                    soonest.slot_since is None
                    or soonest.slot_since - now <= TRACKING_LOOKAHEAD
                )
            ):
                # Tracking for it replaces any held (delivered or departed) order.
                outcome, tracking = await self._fetch_tracking(soonest.id)
                if outcome == "ok" and tracking is not None:
                    just_delivered = self._store_tracking(soonest.id, tracking, now) or just_delivered
                elif outcome == "not_found":
                    self._no_tracking[soonest.id] = now
                    if self._tracked is not None and self._tracked.order_id == soonest.id:
                        self._tracked = None
                # "failed": keep what we had; it ages out via TRACKING_MAX_AGE.

        if self._tracked is not None and self._tracked.is_expired(now):
            self._tracked = None
        return self._tracking_key(now) != before, just_delivered

    def _tracking_key(self, now: datetime) -> tuple | None:
        tracked = self._tracked
        if tracked is None or not tracked.is_fresh(now) or tracked.is_expired(now):
            return None
        return tracked.change_key()

    def announcement_received_at(self, announcement: dict) -> datetime:
        """Return when a delivery announcement's current text was first received."""
        return self._eta.received_at(announcement)

    @callback
    def _arm_eta_stale_timer(self) -> None:
        """Notify entities when the kept courier ETA expires without new data."""
        if self._eta_stale_unsub is not None:
            self._eta_stale_unsub()
            self._eta_stale_unsub = None
        if (stale_at := self._eta.stale_at) is not None:
            self._eta_stale_unsub = async_track_point_in_time(
                self.hass, self._handle_eta_stale, stale_at + timedelta(seconds=1)
            )

    @callback
    def _handle_eta_stale(self, _now: datetime) -> None:
        self._eta_stale_unsub = None
        self.async_update_listeners()

    def _late_stage(self, now: datetime) -> bool:
        """Whether the courier is close: poll often, even past ETA + 10 min.

        True while tracking shows the courier on the way or at the door, or
        at most one stop before this order, until the courier estimate plus
        MAX_OVERDUE. Bounded: stale tracking (TRACKING_MAX_AGE) ends it.
        """
        tracking = self.tracking
        if tracking is None or tracking.is_delivered:
            return False
        stops = tracking.stops_before
        if tracking.status not in COURIER_COMING and (stops is None or stops > 1):
            return False
        # Bounded by the estimate, else the slot end, plus MAX_OVERDUE, and
        # absolutely by the slot end + LATCH_HARD_CAP.
        limit = tracking.estimated_arrival or tracking.slot_till
        if limit is None:
            return False
        end = limit + MAX_OVERDUE
        if tracking.slot_till is not None:
            end = min(end, tracking.slot_till + LATCH_HARD_CAP)
        return now <= end

    def _poll_window(self) -> tuple[datetime, datetime] | None:
        """ETA-30 min .. ETA+10 min around the courier's uncapped estimate.

        Using the uncapped estimate means a courier well ahead of the slot is
        still polled for, although the shown ETA is held at the slot start.
        """
        tracking = self.tracking
        if (
            tracking is not None
            and tracking.estimated_arrival is not None
            and not tracking.is_delivered
            and self._eta.order_id == str(self.tracking_order_id)
        ):
            estimate = tracking.estimated_arrival
            return estimate - ETA_POLL_BEFORE, estimate + ETA_POLL_AFTER
        return self._eta.window(ETA_POLL_BEFORE, ETA_POLL_AFTER)

    def _next_eta_poll(self, now: datetime) -> tuple[datetime | None, bool]:
        """When the next automatic ETA refresh is due, and if that is an interval.

        Returns (None, False) when none is needed. The flag is True for the
        interval polls (inside the window and in the late stage), False for a
        fixed point in time (the window's start, the end of a delivered hold).
        """
        if not self._auto_refresh_eta or self._closed:
            return None, False
        # A just-delivered order is shown for DELIVERED_MIN_SHOW; fetch the
        # next order's tracking right when that ends, not at the next refresh.
        held = self._tracked
        soonest, _raw = soonest_upcoming(self.data)
        if (
            held is not None
            and held.delivered_at is not None
            and soonest is not None
            and soonest.id != held.order_id
            and now < held.delivered_at + DELIVERED_MIN_SHOW
        ):
            return held.delivered_at + DELIVERED_MIN_SHOW + timedelta(seconds=1), False
        if self._late_stage(now):
            return now + min(self._eta_refresh_interval, LATE_STAGE_INTERVAL), True
        if (window := self._poll_window()) is None:
            return None, False
        start, end = window
        if now < start:
            return start, False
        if now <= end:
            return now + self._eta_refresh_interval, True
        return None, False

    @callback
    def _schedule_eta_poll(self) -> None:
        """Arm the next automatic ETA refresh.

        Runs from ETA-30 min to ETA+10 min, and in the late stage (courier
        close, see _late_stage) at least every LATE_STAGE_INTERVAL.

        Called on every entity notify. An armed interval poll due no later than
        the new one is kept: restarting it each time would let frequent
        notifies (refresh_slots polled every few seconds) postpone it forever.
        """
        now = dt_util.utcnow()
        due, interval = self._next_eta_poll(now)
        if (
            interval
            and due is not None
            and self._eta_poll_unsub is not None
            and self._eta_poll_due is not None
            and self._eta_poll_due <= due
        ):
            return
        if self._eta_poll_unsub is not None:
            self._eta_poll_unsub()
            self._eta_poll_unsub = None
        self._eta_poll_due = due
        if due is None:
            return
        if interval:
            self._eta_poll_unsub = async_call_later(
                self.hass, due - now, self._handle_eta_poll
            )
        else:
            self._eta_poll_unsub = async_track_point_in_time(
                self.hass, self._handle_eta_poll, due
            )

    @callback
    def _handle_eta_poll(self, _now: datetime) -> None:
        self._eta_poll_unsub = None
        self._eta_poll_due = None
        self.config_entry.async_create_background_task(
            self.hass, self._async_eta_poll(), "rohlik_eta_refresh"
        )

    async def _async_eta_poll(self) -> None:
        """Refresh the delivery announcement, then arm the next refresh."""
        try:
            await self.refresh_delivery_times()
        except Exception as err:  # noqa: BLE001 - never let polling break
            _LOGGER.debug("Automatic delivery time refresh failed: %s", err)
        # Re-arm also when the request failed (it then notifies nobody).
        self._schedule_eta_poll()

    async def _async_update_data(self) -> dict:
        """Fetch data from the Rohlik API (called by the coordinator)."""
        cart_version = self._cart_version
        try:
            data = await self._client.get_data()
        except SIGN_IN_ERRORS as err:
            # Credentials or the browser session are no longer valid, or the
            # shop blocks the login: trigger the reauth flow. Retrying would
            # only repeat a login the shop has already refused.
            raise ConfigEntryAuthFailed(str(err)) from err
        except RohlikAPIError as err:
            raise UpdateFailed(str(err)) from err

        self._last_refresh = datetime.now(self._timezone)

        # Delivery tracking from the fresh data (self.data is still the
        # previous cycle's here, or None on the first refresh).
        if not self._closed:
            try:
                await self._async_refresh_tracking(data)
            except Exception as err:  # noqa: BLE001 - tracking is optional
                _LOGGER.debug("Delivery tracking refresh failed: %s", err)

        # Optional extras; not started once the entry is unloading.
        if not self._closed:
            await self._update_next_order_items(data)
        if not self._closed and self._entity_enabled(data, "sensor", "favourites"):
            await self._update_favourites()
        if not self._closed:
            if self._entity_enabled(data, "event", "shop_notification"):
                await self._update_notifications()
            else:
                self._notifications.reset()

        # Initialize order store on first update (only if analytics enabled)
        if self._analytics and not self._order_store and data.get("login"):
            user_id = str(data["login"]["data"]["user"]["id"])
            self._order_store = await OrderStore.async_create(self.hass, user_id)

        # Process delivered orders into persistent store and auto-enrich new ones
        if self._analytics and self._order_store and data.get("delivered_orders"):
            async with self._store_lock:
                new = self._order_store.process_orders(data["delivered_orders"])
                if new > 0:
                    await self._order_store.async_save()
            if new > 0:
                # Schedule enrichment in background (don't block update cycle / setup)
                self.config_entry.async_create_background_task(
                    self.hass, self._auto_enrich_new_orders(new), "rohlik_auto_enrich"
                )

        if self._cart_version != cart_version and self.data and not self._closed:
            # A cart action re-read the cart while this cycle ran, maybe after
            # get_data fetched it, maybe before. Read it once more so the cart
            # stored is newer than both. Under the cart lock no re-read can
            # write meanwhile, and releasing it doesn't yield: re-reads waiting
            # on it run only after the coordinator has stored this data.
            async with self._cart_lock:
                try:
                    async with asyncio.timeout(CART_REFRESH_TIMEOUT):
                        data["cart"] = await self._client.cart.get_content()
                except Exception as err:  # noqa: BLE001 - keep the re-read cart
                    _LOGGER.warning("Cart re-read after refresh failed: %s", err)
                    if isinstance(err, SIGN_IN_ERRORS):
                        self._start_reauth()
                    data["cart"] = self.data["cart"]

        return data

    async def _update_next_order_items(self, data: dict) -> None:
        """Fetch the line items of the earliest upcoming order when it changed.

        The upcoming-orders payload only carries item count and a few
        pictures, not the item names, so the items (pictures included) come
        from the library's ``orders.get_items``. They are fetched again only
        when the order ID, its item count or its total changes.
        """
        order = get_earliest_order(data.get("next_order") or [])
        if not order or order.get("id") is None:
            self._next_order_items = []
            self._next_order_items_key = None
            return

        total = ((order.get("priceComposition") or {}).get("total") or {}).get("amount")
        key = (str(order["id"]), order.get("itemsCount"), total)
        if key == self._next_order_items_key:
            return

        try:
            items = await self._client.orders.get_items(int(order["id"]))
        except Exception as err:  # noqa: BLE001 - optional extra, must never fail the refresh
            _LOGGER.warning("Failed to fetch items of upcoming order %s: %s", order.get("id"), err)
            items = None

        if items is None:
            # Keep the previous list for the same order and retry next refresh;
            # drop it if it belonged to another order.
            if self._next_order_items_key and self._next_order_items_key[0] != key[0]:
                self._next_order_items = []
                self._next_order_items_key = None
            return

        rows = [
            {
                "id": item.id,
                "name": item.name,
                "quantity": item.quantity,
                "price": item.price,
                "textual_amount": item.textual_amount,
                "image": item.image,
            }
            for item in items
        ]
        self._next_order_items = rows
        self._next_order_items_key = key

    @property
    def favourites(self) -> list[dict[str, Any]] | None:
        """The user's favourite products, or None if not fetched (yet).

        Each entry has ``id``, ``name``, ``amount``, ``price``, ``currency``,
        ``in_stock``, ``on_sale`` and ``image``.
        """
        return self._favourites

    @property
    def favourites_fetched(self) -> datetime | None:
        """When the favourites were last fetched successfully."""
        return self._favourites_fetched

    def _entity_enabled(self, data: dict, platform: str, key: str) -> bool:
        """Whether an entity that costs extra requests (disabled by default) is enabled.

        Takes the freshly fetched ``data``: ``self.data`` is still empty on the
        first refresh.
        """
        user_id = (((data.get("login") or {}).get("data") or {}).get("user") or {}).get("id")
        registry = er.async_get(self.hass)
        entity_id = registry.async_get_entity_id(platform, DOMAIN, f"{user_id}_{key}")
        entry = registry.async_get(entity_id) if entity_id else None
        return entry is not None and entry.disabled_by is None

    async def _update_favourites(self, force: bool = False) -> bool:
        """Fetch the favourites when due (hourly) or when forced.

        Optional extra: a failure is logged and keeps the previous list, it
        never fails the regular refresh. Returns True when a new list arrived.
        """
        now = datetime.now(self._timezone)
        if (
            not force
            and self._favourites_fetched is not None
            and now - self._favourites_fetched < FAVOURITES_INTERVAL
        ):
            return False
        try:
            cards = await self._client.products.get_favourites()
        except Exception as err:  # noqa: BLE001 - optional extra, must never fail the refresh
            _LOGGER.warning("Failed to fetch favourite products: %s", err)
            cards = None
        if cards is None:
            # Retry at the next refresh rather than waiting another hour.
            return False
        self._favourites = [
            {
                "id": card.id,
                "name": card.name,
                "amount": card.amount,
                "price": card.price,
                "currency": card.currency,
                "in_stock": card.in_stock,
                "on_sale": card.on_sale,
                "image": card.image,
            }
            for card in cards
        ]
        self._favourites_fetched = now
        return True

    async def refresh_favourites(self) -> list[dict[str, Any]] | None:
        """Fetch the favourites now and notify entities (service call)."""
        if await self._update_favourites(force=True):
            self.async_update_listeners()
        return self._favourites

    @property
    def notifications(self) -> NotificationTracker:
        """The shop's new messages, for the Shop Notification entity."""
        return self._notifications

    async def _update_notifications(self) -> None:
        """Fetch the shop's latest messages when due (hourly).

        Optional extra: a failure never fails the regular refresh, and is
        retried at the next one.
        """
        now = dt_util.utcnow()
        if (
            self._notifications_fetched is not None
            and now - self._notifications_fetched < NOTIFICATIONS_INTERVAL
        ):
            return
        try:
            notifications = await self._client.account.get_notifications()
        except Exception as err:  # noqa: BLE001 - optional extra, must never fail the refresh
            _LOGGER.warning("Failed to fetch the shop's messages: %s", err)
            return
        if notifications is not None:
            self._notifications.update(notifications)
            self._notifications_fetched = now

    @property
    def delivery_slots(self) -> list[dict[str, Any]]:
        """Every delivery window of the coming days, sorted by start.

        Parsed from the timeslots data the regular refresh already fetches
        (no extra request), once per payload. Compact entries: ``id``,
        ``date``, ``day``, ``since``, ``till``, ``minutes``, ``free``
        (percent, 0 = booked out), ``price``, ``premium`` and ``eco``.
        """
        payload = (self.data or {}).get("next_delivery_slot")
        if payload is not self._slots_source:
            self._slots_source = payload
            self._slots = [
                {
                    "id": slot.id,
                    "date": slot.date,
                    "day": slot.day_label,
                    "since": slot.since.isoformat() if slot.since else None,
                    "till": slot.till.isoformat() if slot.till else None,
                    "minutes": slot.minutes,
                    "free": slot.free_percent,
                    "price": slot.price,
                    "premium": slot.premium,
                    "eco": slot.eco,
                }
                for slot in DeliverySlot.list_from_api(payload)
            ]
            self._slots_revision = hashlib.sha1(
                json.dumps(self._slots, sort_keys=True).encode(), usedforsecurity=False
            ).hexdigest()[:12]
        return self._slots

    @property
    def delivery_slots_revision(self) -> str:
        """Changes whenever the list of delivery windows changes."""
        _ = self.delivery_slots
        return self._slots_revision

    async def async_update(self) -> None:
        """Force an immediate full data refresh (the update_data action)."""
        await self.async_refresh()

    async def _auto_enrich_new_orders(self, new_count: int) -> None:
        """Auto-enrich recently added orders in the background.

        The store lock is held only around in-memory reads/writes, never during
        network I/O, so a slow enrichment doesn't block the regular refresh
        cycle (which also takes the lock).
        """
        try:
            # Serialize against manual backfill/enrichment runs.
            async with self._enrich_lock:
                # Snapshot which orders still need enrichment.
                async with self._store_lock:
                    unenriched = list(self._order_store.unenriched_order_ids)
                    recent_unenriched = unenriched[-new_count:] if len(unenriched) >= new_count else unenriched
                if not recent_unenriched:
                    return

                # Fetch item details (network I/O, store lock released).
                items_map = await self._fetch_order_items(recent_unenriched)

                # Apply item results and find products needing categories.
                async with self._store_lock:
                    for order_id, items in items_map.items():
                        self._order_store.add_items_to_order(order_id, items)
                    uncategorized = self._order_store.uncategorized_product_ids()

                # Fetch categories (network I/O, store lock released).
                cat_map = {}
                if uncategorized:
                    cat_map = await self._fetch_product_categories(uncategorized)

                # Persist all results.
                enriched = False
                async with self._store_lock:
                    if cat_map:
                        self._order_store.update_product_categories(cat_map)
                    if items_map:
                        await self._order_store.async_save()
                        enriched = True

            if enriched:
                _LOGGER.info(f"Auto-enriched {len(items_map)} new orders")
                self.async_update_listeners()
        except Exception as err:
            _LOGGER.warning(f"Auto-enrichment of new orders failed: {err}")

    async def fetch_full_order_history(self, hass=None) -> dict:
        """Fetch all historical orders, enrich with items, and categorize products.

        Returns dict with stats.
        """
        async with self._enrich_lock:
            # Step 1: Fetch order list (network I/O, store lock released)
            all_orders = await self._client.orders.get_all_delivered()
            new_orders = 0
            if self._order_store and all_orders:
                async with self._store_lock:
                    new_orders = self._order_store.process_orders(all_orders)
                    if new_orders > 0:
                        await self._order_store.async_save()

            # Step 2: Enrich with items and categories (manages its own lock)
            if self._order_store:
                enrich_stats = await self._enrich_order_details(hass=hass)
                enrich_stats["new_orders"] = new_orders
                # Mark backfill as done so we don't re-download on next restart
                if not self._order_store.backfill_complete:
                    async with self._store_lock:
                        self._order_store.mark_backfill_complete()
                        await self._order_store.async_save()
                return enrich_stats

            return {"total_orders": 0, "new_orders": 0}

    def _t(self, key: str) -> str:
        """Get localized notification string based on HA language."""
        lang = self.hass.config.language or "en"
        return _NOTIFICATIONS.get(lang, _NOTIFICATIONS["en"]).get(key, _NOTIFICATIONS["en"][key])

    async def _notify(self, hass, message: str, title: str, notification_id: str = "rohlik_enrichment") -> None:
        """Create a persistent notification via service call."""
        if not hass:
            return
        await hass.services.async_call(
            "persistent_notification", "create",
            {"message": message, "title": title, "notification_id": notification_id},
        )

    async def enrich_order_details(self, hass=None) -> dict:
        """Fetch item details and categories for all unenriched orders.

        Public entry point — serializes enrichment runs via _enrich_lock.
        """
        async with self._enrich_lock:
            return await self._enrich_order_details(hass=hass)

    async def _enrich_order_details(self, hass=None) -> dict:
        """Internal enrichment logic — caller must hold _enrich_lock.

        Two-phase enrichment:
        1. Fetch items for orders missing them
        2. Fetch categories for products not yet in cache

        The store lock is taken only around in-memory mutations, never during
        the network calls, so the regular refresh cycle isn't blocked.

        Returns stats dict.
        """
        if not self._order_store:
            return {"error": "Order store not initialized"}

        stats = {"orders_enriched": 0, "products_categorized": 0, "errors": 0}

        # Phase 1: Fetch items for unenriched orders
        async with self._store_lock:
            unenriched = list(self._order_store.unenriched_order_ids)
        if unenriched:
            await self._notify(hass,
                self._t("phase1").format(count=len(unenriched)),
                self._t("title_progress"))
            _LOGGER.info(f"Enriching {len(unenriched)} orders with item details...")
            items_map = await self._fetch_order_items(unenriched)
            async with self._store_lock:
                for order_id, items in items_map.items():
                    if self._order_store.add_items_to_order(order_id, items):
                        stats["orders_enriched"] += 1
                if stats["orders_enriched"] > 0:
                    await self._order_store.async_save()
            if stats["orders_enriched"] > 0:
                _LOGGER.info(f"Added items to {stats['orders_enriched']} orders")

        # Phase 2: Fetch categories for uncategorized products
        async with self._store_lock:
            uncategorized = self._order_store.uncategorized_product_ids()
        if uncategorized:
            total_products = len(uncategorized)
            await self._notify(hass,
                self._t("phase2").format(count=total_products),
                self._t("title_progress"))

            async def progress_cb(done, total):
                pct = round(done / total * 100) if total > 0 else 0
                _LOGGER.info(f"Category enrichment progress: {done}/{total} ({pct}%)")
                await self._notify(hass,
                    self._t("phase2_progress").format(done=done, total=total, pct=pct),
                    self._t("title_progress"))

            _LOGGER.info(f"Fetching categories for {total_products} products...")
            cat_map = await self._fetch_product_categories(uncategorized, progress_callback=progress_cb)
            async with self._store_lock:
                new_cats = self._order_store.update_product_categories(cat_map)
                stats["products_categorized"] = new_cats
                if new_cats > 0:
                    await self._order_store.async_save()
            _LOGGER.info(f"Categorized {new_cats} products")

        # Done - only notify if something was actually enriched this run.
        if stats["orders_enriched"] > 0 or stats["products_categorized"] > 0:
            await self._notify(hass,
                self._t("complete").format(
                    orders_enriched=stats["orders_enriched"],
                    products_categorized=stats["products_categorized"],
                    total_orders=self._order_store.alltime_count(),
                    enriched_orders=self._order_store.enriched_count,
                    products_in_cache=self._order_store.cached_product_count,
                ),
                self._t("title_complete"))

        self.async_update_listeners()
        return {
            "total_orders": self._order_store.alltime_count(),
            "enriched_orders": self._order_store.enriched_count,
            "unenriched_remaining": len(self._order_store.unenriched_order_ids),
            "products_in_cache": self._order_store.cached_product_count,
            "orders_enriched_this_run": stats["orders_enriched"],
            "products_categorized_this_run": stats["products_categorized"],
        }

    async def _fetch_order_items(self, order_ids: list[str]) -> dict[str, list]:
        """Fetch line items for a list of order IDs.

        Returns ``{order_id: items_list}`` where each item is normalised to the
        shape the OrderStore expects. Orders are fetched one at a time with a
        short delay to stay polite to the API.
        """
        results: dict[str, list] = {}
        total = len(order_ids)
        for i, order_id in enumerate(order_ids):
            try:
                detail = await self._client.orders.get_detail(int(order_id))
            except (ValueError, RohlikAPIError) as err:
                _LOGGER.warning("Failed to fetch items for order %s: %s", order_id, err)
                detail = None
            if detail and detail.get("items"):
                results[order_id] = [
                    {
                        "id": item.get("id"),
                        "name": item.get("name", "Unknown"),
                        "quantity": item.get("amount", 1),
                        "price": item.get("priceComposition", {}).get("total", {}).get("amount", 0),
                        "unit_price": item.get("priceComposition", {}).get("unit", {}).get("amount", 0),
                        "textual_amount": item.get("textualAmount", ""),
                    }
                    for item in detail["items"]
                ]
            if i and i % 50 == 0:
                _LOGGER.info("Fetched items for %d/%d orders", i, total)
            await asyncio.sleep(0.2)
        _LOGGER.info("Item fetch complete: %d/%d orders", len(results), total)
        return results

    async def _fetch_product_categories(self, product_ids: list[int], progress_callback=None) -> dict[int, list]:
        """Fetch the category hierarchy for a batch of product IDs.

        Returns ``{product_id: categories_list}``. A product the API no longer
        knows about (``get_categories`` returns ``None``) is recorded with a
        sentinel "Discontinued" category so it isn't retried every run.
        """
        results: dict[int, list] = {}
        total = len(product_ids)
        for i, pid in enumerate(product_ids):
            try:
                cats = await self._client.products.get_categories(pid)
            except RohlikAPIError as err:
                _LOGGER.debug("Failed to fetch categories for product %s: %s", pid, err)
                cats = []
            if cats is None:
                # Product discontinued (404) - mark with sentinel category.
                results[pid] = [{"level": 1, "name": "Discontinued"}]
            elif cats:
                results[pid] = cats
            if progress_callback and i and i % 50 == 0:
                await progress_callback(i, total)
            await asyncio.sleep(0.2)
        _LOGGER.info("Category fetch complete: %d/%d products", len(results), total)
        return results

    async def refresh_slots(self) -> None:
        """Cheaply refresh only the delivery-slot data (for express-slot polling).

        Updates self.data["next_delivery_slot"] in place and notifies entities,
        without disturbing the rest of the data or the regular refresh cycle.
        """
        if self._closed or not self.data:
            return
        result = await self._client.delivery.get_next_slots()
        if result is not None and not self._closed:
            self.data["next_delivery_slot"] = result
            self.async_update_listeners()

    async def refresh_delivery_times(self) -> None:
        """Cheaply refresh the delivery tracking and/or announcements (ETA).

        Light enough to poll every minute shortly before a delivery. While
        tracking has a courier estimate the announcement request is skipped.
        Updates the hub's tracking and
        self.data["delivery_announcements"] in place and notifies entities
        only if something they show changed.
        """
        if not self.data:
            return
        tracking_changed, just_delivered = await self._async_refresh_tracking(self.data)
        tracking = self.tracking
        announcements = None
        if tracking is None or tracking.estimated_arrival is None:
            announcements = await self._client.delivery.get_announcements()
        changed = tracking_changed
        if announcements is not None and announcements != self.data.get("delivery_announcements"):
            # Unchanged announcements are skipped: notifying would make every
            # entity of the account recompute its state for nothing.
            self.data["delivery_announcements"] = announcements
            changed = True
        if changed:
            self.async_update_listeners()
        if just_delivered and not self._closed:
            # The order leaves the upcoming list right after delivery: pick
            # that up now instead of at the next 10-minute refresh.
            await self.async_request_refresh()

    async def async_close(self) -> None:
        """Release resources held by the API client (called on unload)."""
        self._closed = True
        for unsub in (self._eta_stale_unsub, self._eta_poll_unsub):
            if unsub is not None:
                unsub()
        self._eta_stale_unsub = self._eta_poll_unsub = None
        self._eta_poll_due = None
        await self._eta.async_close()
        await self._notifications.async_close()
        # Logs out (best-effort; a browser session is left logged in, so it
        # survives a reload) and leaves the injected session alone. The
        # session came from async_create_clientsession during entry setup, so
        # Home Assistant detaches it itself when the entry unloads - closing it
        # here would only trip the "custom integration closes the Home
        # Assistant aiohttp session" warning.
        await self._client.close()

    # ------------------------------------------------------------------ cart

    def _raise_if_closed(self) -> None:
        if self._closed:
            raise HomeAssistantError("The Rohlik account is unloaded")

    def _start_reauth(self) -> None:
        """Ask for new credentials (Home Assistant ignores a duplicate request)."""
        if self.config_entry is not None and not self._closed:
            self.config_entry.async_start_reauth(self.hass)

    def _cart_error(self, action: str, err: RohlikAPIError) -> HomeAssistantError:
        if isinstance(err, SIGN_IN_ERRORS):
            self._start_reauth()
        return HomeAssistantError(f"{action}: {err}")

    async def async_refresh_cart(self) -> None:
        """Re-read only the cart (one request) and notify entities.

        Used after cart changes instead of a full refresh. Never raises: on a
        failure the current data and the entities' availability stay as they
        are and the next regular refresh catches up.
        """
        if self._closed or not self.data:
            return
        self._cart_requested += 1
        requested = self._cart_requested
        async with self._cart_lock:
            if self._cart_covered >= requested or self._closed:
                # A re-read that started after this request already ran.
                return
            # Everything requested so far was changed before this re-read
            # starts, so a successful result covers all of them.
            covers = self._cart_requested
            try:
                async with asyncio.timeout(CART_REFRESH_TIMEOUT):
                    cart = await self._client.cart.get_content()
            except SIGN_IN_ERRORS as err:
                # Retrying would only fail the same way.
                _LOGGER.warning("Cart refresh failed: %s", err)
                self._cart_covered = covers
                self._start_reauth()
                return
            except Exception as err:  # noqa: BLE001 - the cart change itself succeeded
                _LOGGER.warning("Cart refresh failed: %s", err)
                if self._cart_failed:
                    self._cart_covered = covers
                self._cart_failed = not self._cart_failed
                return
            self._cart_covered = covers
            self._cart_failed = False
            if self._closed or not self.data:
                return
            self.data["cart"] = cart
            self._cart_version += 1
            # Only the cart changed: notify the entities without the ETA
            # bookkeeping of our override, which would re-arm the ETA poll.
            super().async_update_listeners()

    async def add_to_cart(self, product_id: int, quantity: int) -> dict:
        """Add a product to the shopping cart, then re-read the cart.

        Raises HomeAssistantError when the shop does not confirm the add.
        """
        self._raise_if_closed()
        product_id = int(product_id)
        try:
            added = await self._client.cart.add_items(
                [{"product_id": product_id, "quantity": quantity}]
            )
        except RohlikAPIError as err:
            raise self._cart_error("Failed to add product to cart", err) from err
        # add_items logs request errors, timeouts included, and leaves the
        # product out of its result instead of raising. A timed-out request may
        # still have been applied, so re-read the cart either way.
        await self.async_refresh_cart()
        if not added:
            raise HomeAssistantError(
                f"Could not confirm that product {product_id} was added to the cart"
            )
        return {"added_products": added}

    async def declare_returned_bags(
        self, quantity: int, order_id: int | None = None, bag_type_id: int | None = None
    ) -> dict[str, Any]:
        """Tell the shop how many reusable bags the courier will get back.

        Uses the soonest upcoming order unless ``order_id`` is given. Raises
        HomeAssistantError when the shop does not confirm it.
        """
        self._raise_if_closed()
        if bag_type_id is None:
            bag_type_id = BAG_TYPE_IDS.get(self._site.code)
        if bag_type_id is None:
            raise ServiceValidationError(
                f"The bag type of {self._site.name} is not known, so set bag_type_id"
            )
        action = "Could not report the bags to return"
        try:
            if order_id is None:
                # Asked now: the last refresh may still list a delivered order.
                # With a fresh session check too, because the shop shows an
                # ended session no orders. The report below reuses that check.
                orders = await self._client.orders.get_upcoming(
                    session_max_age=ORDER_SESSION_MAX_AGE
                )
                if orders is None:
                    raise HomeAssistantError(f"{action}: the upcoming orders could not be read")
                if not orders:
                    raise ServiceValidationError("There is no upcoming order to return bags with")
                order_id = orders[0].id
            result = await self._client.orders.declare_returnables(
                order_id, {bag_type_id: quantity}
            )
        except RohlikAPIError as err:
            raise self._cart_error(action, err) from err
        return {
            "order_id": order_id,
            "quantity": quantity,
            "title": result.title,
            "message": result.description,
            "total_refund": result.total_refund,
            "currency": result.currency,
        }

    async def search_product(self, product_name: str, limit: int = 10, favourite: bool = False):
        """Search for a product by name. Returns a SearchResults model (or None)."""
        return await self._client.products.search(product_name, limit, favourite)

    async def get_product(self, product_id: int) -> dict[str, Any]:
        """Name, price, stock and picture of one product, by ID."""
        product = await self._client.products.get_product(product_id)
        return {
            "product_id": product_id,
            "found": product is not None,
            "name": product.name if product else None,
            "price": product.price if product else None,
            "currency": product.currency if product else None,
            "in_stock": product.in_stock if product else None,
            "image": product.image if product else None,
        }

    async def get_shopping_list(self, shopping_list_id: str):
        """Get a shopping list by ID. Returns a ShoppingList model."""
        return await self._client.account.get_shopping_list(shopping_list_id)

    async def get_cart_content(self):
        """Retrieve cart content. Returns a Cart model."""
        return await self._client.cart.get_content()

    async def search_and_add(self, product_name: str, quantity: int, favourite: bool = False) -> dict | None:
        """Search for a product by name and add the top match to the cart.

        Returns success False when nothing matched; raises HomeAssistantError
        when the search request failed or the match could not be added.
        """
        try:
            results = await self.search_product(product_name, limit=5, favourite=favourite)
        except RohlikAPIError as err:
            raise self._cart_error("Product search failed", err) from err
        if results is None:
            # The library returns None when the search request itself failed.
            raise HomeAssistantError(f'Searching for "{product_name}" failed')

        first = next(
            (item for item in results.results if item.id is not None),
            None,
        )
        if first is not None:
            await self.add_to_cart(first.id, quantity)
            return {"success": True, "message": "", "added_to_cart": [asdict(first)]}

        in_fav = " in favourites" if favourite else ""
        return {
            "success": False,
            "message": f'No product matched when searching for "{product_name}"{in_fav}.',
            "added_to_cart": [],
        }

    async def delete_many_from_cart(self, order_field_ids: list[str]) -> None:
        """Delete cart items by orderFieldId, then re-read the cart once.

        Every item is tried; raises HomeAssistantError naming the ones that
        could not be deleted.
        """
        self._raise_if_closed()
        failed: list[str] = []
        for done, order_field_id in enumerate(order_field_ids):
            try:
                await self._client.cart.delete_item(order_field_id)
            except SIGN_IN_ERRORS as err:
                # The rest would fail the same way. No cart re-read either: it
                # would only log in again with the credentials that just failed.
                deleted = done - len(failed)
                detail = f"deleted {deleted} of {len(order_field_ids)} items"
                if failed:
                    detail += f", could not delete {', '.join(failed)}"
                raise self._cart_error(
                    f"Failed to delete from cart ({detail})", err
                ) from err
            except Exception as err:  # noqa: BLE001 - try the other items
                _LOGGER.error("Error deleting cart item %s: %s", order_field_id, err)
                failed.append(order_field_id)
        # Every item was tried (an auth failure or cancellation leaves above).
        await self.async_refresh_cart()
        if failed:
            raise HomeAssistantError(
                f"Could not delete {len(failed)} of {len(order_field_ids)} cart items: "
                + ", ".join(failed)
            )