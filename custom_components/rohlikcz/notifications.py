"""New messages from the shop, for the Shop Notification event entity.

The shop only offers a list of its latest messages, whose date has neither a
year nor a time. Newer messages have higher IDs, so the highest ID handled so
far tells which ones are new. It is stored, so a restart neither repeats a
message nor loses one that arrived meanwhile.
"""
from __future__ import annotations

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from rohlik_api import Notification

#: Storage schema version for the last handled message.
NOTIFICATIONS_STORE_VERSION = 1

#: Delay before writing to disk (coalesces several messages at once).
_SAVE_DELAY = 5


def notifications_storage_key(entry_id: str) -> str:
    """Return the storage key of a config entry's last handled message."""
    return f"rohlikcz_notifications_{entry_id}"


class NotificationTracker:
    """Keep the messages that have not been handled yet, oldest first."""

    def __init__(self, hass: HomeAssistant, storage_key: str | None) -> None:
        self._store: Store[dict] | None = (
            Store(hass, NOTIFICATIONS_STORE_VERSION, storage_key) if storage_key else None
        )
        self._last_id: int | None = None
        self._pending: list[Notification] = []

    async def async_load(self) -> None:
        """Load the last handled message from storage."""
        if self._store is not None and (data := await self._store.async_load()):
            last_id = data.get("last_id")
            self._last_id = last_id if isinstance(last_id, int) else None

    @callback
    def update(self, notifications: list[Notification]) -> None:
        """Take over the shop's current list.

        The messages of the very first list are old news: they only set the
        starting point.
        """
        if self._last_id is None:
            # 0 without messages, so the very first one counts as new. The shop
            # answers 401 without a login, so an empty list is really empty.
            self._set_last_id(max((n.id for n in notifications), default=0))
            return
        last_id = self._last_id
        new = {n.id: n for n in notifications if n.id > last_id}
        self._pending = [new[key] for key in sorted(new)]

    @callback
    def pop(self) -> Notification | None:
        """Return the oldest unhandled message and mark it as handled."""
        if not self._pending:
            return None
        notification = self._pending.pop(0)
        self._set_last_id(notification.id)
        return notification

    @property
    def has_pending(self) -> bool:
        """Whether there are unhandled messages."""
        return bool(self._pending)

    @callback
    def reset(self) -> None:
        """Forget the starting point while nobody listens.

        Otherwise enabling the entity again would report old messages.
        """
        self._pending = []
        if self._last_id is not None:
            self._set_last_id(None)

    def _set_last_id(self, last_id: int | None) -> None:
        self._last_id = last_id
        if self._store is not None:
            self._store.async_delay_save(self._data_to_save, _SAVE_DELAY)

    def _data_to_save(self) -> dict:
        return {"last_id": self._last_id}

    async def async_close(self) -> None:
        """Write the state now and stop saving, so that the reloaded entry
        starts from it and a late update cannot overwrite its file."""
        if self._store is not None:
            store, self._store = self._store, None
            if self._last_id is not None:
                await store.async_save(self._data_to_save())
