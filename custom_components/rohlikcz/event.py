"""Platform for events from the shop."""
from __future__ import annotations

from datetime import datetime

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, CoreState, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.start import async_at_started

from .const import EVENT_TYPE_RECEIVED, ICON_NOTIFICATION
from .entity import BaseEntity
from .hub import RohlikAccount

#: Pause between several new messages, in seconds. The state is the time of the
#: event, so two at once could look like one to an automation.
EVENT_SPACING = 1

#: Pause before the first message after Home Assistant has started, in seconds.
#: Automations only begin to attach their triggers at that moment.
STARTUP_DELAY = 10


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the event entities for the passed config entry."""
    rohlik_hub: RohlikAccount = config_entry.runtime_data
    async_add_entities([ShopNotificationEvent(rohlik_hub)])


class ShopNotificationEvent(BaseEntity, EventEntity):
    """Fires once for each new message from the shop (the app's bell icon).

    Disabled by default: it costs an extra request, made hourly and only while
    enabled, and most messages are advertising.
    """

    _attr_translation_key = "shop_notification"
    _attr_should_poll = False
    _attr_icon = ICON_NOTIFICATION
    _attr_entity_registry_enabled_default = False
    _attr_event_types = [EVENT_TYPE_RECEIVED]

    _unsub_next: CALLBACK_TYPE | None = None
    #: Whether events may fire: before Home Assistant has started, no automation
    #: is listening and the message would be lost.
    _ready = False

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._cancel_next)
        # The first refresh ran before this entity existed. Its messages follow
        # once the restored state has been written and automations can hear them.
        delay = EVENT_SPACING if self.hass.state is CoreState.running else STARTUP_DELAY

        @callback
        def _started(_hass: HomeAssistant) -> None:
            self._ready = True
            self._schedule_next(delay)

        self.async_on_remove(async_at_started(self.hass, _started))

    @callback
    def _handle_coordinator_update(self) -> None:
        super()._handle_coordinator_update()
        if self._ready and self._unsub_next is None:
            self._fire_next()

    @callback
    def _fire_next(self, _now: datetime | None = None) -> None:
        """Fire the oldest new message and schedule the one after it."""
        self._unsub_next = None
        if not self.available:
            return  # Kept for the next successful refresh.
        if (notification := self._rohlik_account.notifications.pop()) is None:
            return
        self._trigger_event(
            EVENT_TYPE_RECEIVED,
            {
                "id": notification.id,
                "title": notification.title,
                "text": notification.text,
                "link": notification.link,
                "date": notification.date,
            },
        )
        self.async_write_ha_state()
        self._schedule_next()

    @callback
    def _schedule_next(self, delay: float = EVENT_SPACING) -> None:
        if self._rohlik_account.notifications.has_pending:
            self._unsub_next = async_call_later(self.hass, delay, self._fire_next)

    @callback
    def _cancel_next(self) -> None:
        if self._unsub_next is not None:
            self._unsub_next()
            self._unsub_next = None
