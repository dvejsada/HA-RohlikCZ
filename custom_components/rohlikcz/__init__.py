"""Rohlík CZ custom component."""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN, CONF_ANALYTICS, DEFAULT_ANALYTICS,
    CONF_TOP_N, DEFAULT_TOP_N, CONF_HIDE_DISCONTINUED, DEFAULT_HIDE_DISCONTINUED,
    SERVICE_ADD_TO_CART, CONF_SITE, CONF_SESSION_COOKIE, get_site,
    CONF_AUTO_REFRESH_ETA, DEFAULT_AUTO_REFRESH_ETA,
    CONF_ETA_REFRESH_INTERVAL, DEFAULT_ETA_REFRESH_INTERVAL,
    CONF_LAST_MILE_LEAD, DEFAULT_LAST_MILE_LEAD,
)
from .eta import ETA_STORE_VERSION, eta_storage_key
from .hub import RohlikAccount
from .notifications import NOTIFICATIONS_STORE_VERSION, notifications_storage_key
from .services import register_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[str] = ["sensor", "binary_sensor", "todo", "calendar", "device_tracker", "event"]

#: Typed config entry whose runtime_data is the coordinator.
type RohlikConfigEntry = ConfigEntry[RohlikAccount]


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate old config entries to new format."""
    _LOGGER.debug("Migrating from version %s", entry.version)

    if entry.version < 1:
        # Pre-analytics entries: set empty analytics (opt-in)
        new_options = {**entry.options, CONF_ANALYTICS: DEFAULT_ANALYTICS}
        hass.config_entries.async_update_entry(entry, options=new_options, version=1)
        _LOGGER.info("Migrated config entry to version 1 (analytics disabled by default)")

    return True


async def async_setup_entry(hass: HomeAssistant, entry: RohlikConfigEntry) -> bool:
    """Set up Rohlik integration from a config entry flow."""
    analytics = entry.options.get(CONF_ANALYTICS, DEFAULT_ANALYTICS)
    top_n = int(entry.options.get(CONF_TOP_N, DEFAULT_TOP_N))
    hide_discontinued = entry.options.get(CONF_HIDE_DISCONTINUED, DEFAULT_HIDE_DISCONTINUED)
    site = entry.data.get(CONF_SITE)

    # Load the shop's timezone off the event loop (reading tzdata is file I/O);
    # the coordinator then picks it up from the cache.
    await dt_util.async_get_time_zone(get_site(site).timezone)

    rohlik_hub = RohlikAccount(
        hass,
        entry.data.get(CONF_EMAIL, ""),
        entry.data.get(CONF_PASSWORD, ""),
        session_cookie=entry.data.get(CONF_SESSION_COOKIE),
        analytics=analytics,
        top_n=top_n,
        hide_discontinued=hide_discontinued,
        entry=entry,
        site=site,
        auto_refresh_eta=entry.options.get(CONF_AUTO_REFRESH_ETA, DEFAULT_AUTO_REFRESH_ETA),
        eta_refresh_interval=int(
            entry.options.get(CONF_ETA_REFRESH_INTERVAL, DEFAULT_ETA_REFRESH_INTERVAL)
        ),
        last_mile_lead=int(entry.options.get(CONF_LAST_MILE_LEAD, DEFAULT_LAST_MILE_LEAD)),
    )

    # Restore the remembered delivery ETA before the first refresh resolves it,
    # so the delivery-time entities never start from the booked slot alone.
    await rohlik_hub.eta.async_load()
    # Likewise the last message from the shop that was handled.
    await rohlik_hub.notifications.async_load()

    # Performs the first refresh; raises ConfigEntryNotReady on connection
    # failure (retried automatically) or ConfigEntryAuthFailed on bad
    # credentials, an ended session or a blocked login (triggers the reauth flow).
    await rohlik_hub.async_config_entry_first_refresh()

    entry.runtime_data = rohlik_hub

    # Register services once (shared across all config entries)
    if not hass.services.has_service(DOMAIN, SERVICE_ADD_TO_CART):
        register_services(hass)

    _LOGGER.info("Setting up platforms: %s", PLATFORMS)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _LOGGER.info("Platforms setup complete")

    # If analytics enabled, run initial backfill or resume interrupted enrichment
    if analytics and rohlik_hub.order_store:
        store = rohlik_hub.order_store
        needs_backfill = not store.backfill_complete
        needs_enrichment = (
            store.backfill_complete
            and (store.unenriched_order_ids or store.uncategorized_product_ids())
        )

        if needs_backfill:
            async def _fetch_history():
                try:
                    await rohlik_hub.fetch_full_order_history(hass=hass)
                except Exception as err:
                    _LOGGER.error("Background order history fetch failed: %s", err)

            entry.async_create_background_task(hass, _fetch_history(), "rohlik_fetch_history")
        elif needs_enrichment:
            async def _resume_enrichment():
                try:
                    await rohlik_hub.enrich_order_details(hass=hass)
                except Exception as err:
                    _LOGGER.error("Background enrichment resume failed: %s", err)

            entry.async_create_background_task(hass, _resume_enrichment(), "rohlik_resume_enrichment")

    # Reload when options change (user reconfigures analytics)
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))

    return True


async def _async_reload_entry(hass: HomeAssistant, entry: RohlikConfigEntry) -> None:
    """Reload the config entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: RohlikConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.async_close()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the entry's stored state when it is removed."""
    await Store(hass, ETA_STORE_VERSION, eta_storage_key(entry.entry_id)).async_remove()
    await Store(
        hass, NOTIFICATIONS_STORE_VERSION, notifications_storage_key(entry.entry_id)
    ).async_remove()
