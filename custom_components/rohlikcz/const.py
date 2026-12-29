"""
Defining constants for the project.
"""
from __future__ import annotations

from aiohttp import ClientTimeout
from typing import Final

from rohlik_api import SITES, Site


HTTP_TIMEOUT: Final = ClientTimeout(total=10)
DOMAIN = "rohlikcz"

""" Sites """
# The shops (base URL, currency, timezone) come from rohlik-api's SITES, keyed
# by the same codes stored in config entries: cz, de, at, hu, ro.

CONF_SITE = "site"
DEFAULT_SITE = "cz"

# Alternative to email and password: the cookie of a session the user opened in
# a browser, stored as ``name=value``. An entry has either this or a password.
CONF_SESSION_COOKIE = "session_cookie"


def get_site(key: str | None) -> Site:
    """Return the site for a config entry's site key.

    Entries created before site selection existed have no key and are Rohlík.cz.
    """
    return SITES.get(key or DEFAULT_SITE, SITES[DEFAULT_SITE])


# ID of the shop's reusable bags when telling it how many will be returned, per
# site. Only Rohlík.cz's has been observed; the action takes others as a field.
BAG_TYPE_IDS: Final[dict[str, int]] = {"cz": 85}

"""Icons"""
ICON_PARENTCLUB = "mdi:human-male-female-child"
ICON_CREDIT = "mdi:cash-multiple"
ICON_REUSABLE = "mdi:recycle"
ICON_UPDATE = "mdi:update"
ICON_NO_LIMIT = "mdi:cash-100"
ICON_FREE_EXPRESS = "mdi:truck-snowflake"
ICON_PREMIUM = "mdi:medal"
ICON_ORDER = "mdi:package-variant-closed"
ICON_TIMESLOT = "mdi:calendar-clock"
ICON_DELIVERY = "mdi:truck-delivery"
ICON_BAGS = "mdi:shopping"
ICON_NOTIFICATION = "mdi:bell-outline"
ICON_CART = "mdi:cart"
ICON_ACCOUNT = "mdi:account"
ICON_EMAIL = "mdi:email"
ICON_PHONE = "mdi:phone"
ICON_PREMIUM_DAYS = "mdi:calendar-clock"
ICON_LAST_ORDER = "mdi:calendar-range"
ICON_NEXT_ORDER_SINCE = "mdi:clock-start"
ICON_NEXT_ORDER_TILL = "mdi:clock-end"
ICON_CALENDAR_CHECK = "mdi:calendar-check"
ICON_CALENDAR_REMOVE = "mdi:calendar-remove"
ICON_INFO = "mdi:information-outline"
ICON_DELIVERY_TIME = "mdi:timer-sand"
ICON_MONTHLY_SPENT = "mdi:cash-register"
ICON_YEARLY_SPENT = "mdi:calendar-text"
ICON_ALLTIME_SPENT = "mdi:chart-line"
ICON_DELIVERY_CALENDAR = "mdi:calendar-clock"
ICON_CATEGORY_SPENDING = "mdi:shape"
ICON_DELIVERY_REMAINING = "mdi:timer-outline"
ICON_LAST_MILE = "mdi:truck-fast"
ICON_LAST_MILE_OFF = "mdi:truck-outline"
ICON_DELIVERY_STATUS = "mdi:truck-delivery-outline"
ICON_STOPS_BEFORE = "mdi:map-marker-path"
ICON_COURIER_AT_DOOR = "mdi:doorbell"
ICON_COURIER_AWAY = "mdi:doorbell-outline"
ICON_COURIER = "mdi:moped"
ICON_COURIER_DISTANCE = "mdi:map-marker-distance"

""" Service attributes """
ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_PRODUCT_ID = "product_id"
ATTR_QUANTITY = "quantity"
ATTR_PRODUCT_NAME = "product_name"
ATTR_SHOPPING_LIST_ID = "shopping_list_id"
ATTR_LIMIT = "limit"
ATTR_FAVOURITE_ONLY = "favourite"
ATTR_ORDER_ID = "order_id"
ATTR_BAG_TYPE_ID = "bag_type_id"

""" Service names """
SERVICE_ADD_TO_CART = "add_to_cart"
SERVICE_SEARCH_PRODUCT = "search_product"
SERVICE_GET_SHOPPING_LIST = "get_shopping_list"
SERVICE_GET_CART_CONTENT = "get_cart_content"
SERVICE_SEARCH_AND_ADD_PRODUCT = "search_and_add_to_cart"
SERVICE_GET_PRODUCT = "get_product"
SERVICE_GET_FAVOURITES = "get_favourites"
SERVICE_GET_DELIVERY_SLOTS = "get_delivery_slots"
SERVICE_UPDATE_DATA = "update_data"
SERVICE_FETCH_ORDER_HISTORY = "fetch_order_history"
SERVICE_ENRICH_ORDERS = "enrich_orders"
SERVICE_REFRESH_SLOTS = "refresh_slots"
SERVICE_UPDATE_DELIVERY_TIMES = "update_delivery_times"
SERVICE_DECLARE_RETURNED_BAGS = "declare_returned_bags"

# The only event type of the Shop Notification entity: the shop does not label
# its messages, so telling advertising apart is left to automations.
EVENT_TYPE_RECEIVED: Final = "received"

""" Analytics options """
CONF_ANALYTICS = "analytics"
CONF_TOP_N = "top_n"
ANALYTICS_OPTIONS = [
    "categories_l0",
    "categories_l1",
    "categories_l2",
    "categories_l3",
    "per_item",
]
DEFAULT_ANALYTICS = []  # Nothing enabled by default (opt-in)
DEFAULT_TOP_N = 10
CONF_HIDE_DISCONTINUED = "hide_discontinued"
DEFAULT_HIDE_DISCONTINUED = True

""" Delivery time options """
CONF_LAST_MILE_LEAD = "last_mile_lead"
DEFAULT_LAST_MILE_LEAD = 5  # minutes before the ETA
CONF_AUTO_REFRESH_ETA = "auto_refresh_eta"
DEFAULT_AUTO_REFRESH_ETA = True
CONF_ETA_REFRESH_INTERVAL = "eta_refresh_interval"
DEFAULT_ETA_REFRESH_INTERVAL = 60  # seconds
