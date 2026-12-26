"""Expose the latest TV Show Monitor automation occurrence."""

from __future__ import annotations

from asyncio import TimerHandle
from collections import deque

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import TVShowMonitorConfigEntry
from .const import (
    AGGREGATE_ID_PREFIX,
    DOMAIN,
    NAME,
    OCCURRENCE_TYPES,
    SIGNAL_OCCURRENCE,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TVShowMonitorConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create one event entity on the existing integration device."""
    async_add_entities([TVShowMonitorEvents(entry.entry_id)])


class TVShowMonitorEvents(EventEntity):
    """Expose occurrences through Home Assistant's Event received trigger."""

    # Keep the grouped data for live automations, but avoid Recorder's 16 KiB
    # state attribute limit. The count and show remain available in history.
    _unrecorded_attributes = frozenset({"episodes"})
    _attr_has_entity_name = True
    _attr_translation_key = "events"

    def __init__(self, entry_id: str) -> None:
        self._entry_id = entry_id
        self._attr_unique_id = f"{AGGREGATE_ID_PREFIX}{entry_id}_events"
        self._attr_event_types = list(OCCURRENCE_TYPES)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"schedule:{entry_id}")},
            name=NAME,
            manufacturer="TVmaze",
            entry_type=DeviceEntryType.SERVICE,
        )
        self._pending: deque[tuple[str, dict[str, object]]] = deque()
        self._delivery: TimerHandle | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_OCCURRENCE, self._receive)
        )

    async def async_will_remove_from_hass(self) -> None:
        if self._delivery is not None:
            self._delivery.cancel()
            self._delivery = None
        self._pending.clear()
        await super().async_will_remove_from_hass()

    @callback
    def _receive(self, entry_id: str, kind: str, data: dict[str, object]) -> None:
        if entry_id == self._entry_id:
            self._pending.append((kind, data))
            if self._delivery is None:
                self._deliver()

    @callback
    def _deliver(self) -> None:
        self._delivery = None
        while self._pending:
            # Core's Event received trigger requires a change in the event
            # entity's millisecond timestamp, even for simultaneous episodes.
            if self.state == dt_util.utcnow().isoformat(timespec="milliseconds"):
                self._delivery = self.hass.loop.call_later(0.001, self._deliver)
                return
            kind, data = self._pending.popleft()
            self._trigger_event(kind, data)
            self.async_write_ha_state()
