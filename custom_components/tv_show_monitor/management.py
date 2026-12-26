"""Shared reload policy for viewer and native options edits."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .frontend import async_unregister_frontend

_LOGGER = logging.getLogger(__name__)


def management_reload_key(entry: ConfigEntry) -> str:
    """Scope the reload to this entry and this Home Assistant instance."""
    return f"{DOMAIN}_management_reload_{entry.entry_id}"


async def async_reload_options(
    hass: HomeAssistant, entry: ConfigEntry, options: dict[str, Any] | None = None
) -> bool:
    """Keep frontend registrations and existing poll deadlines across an edit."""
    key = management_reload_key(entry)
    hass.data[key] = True
    try:
        # The options flow has already written its options. For viewer edits,
        # mark the operation before update listeners can request a second reload.
        if options is not None:
            hass.config_entries.async_update_entry(entry, options=options)
        try:
            return await hass.config_entries.async_reload(entry.entry_id)
        except Exception:
            _LOGGER.exception("Unable to reload TV Show Monitor after saving changes")
            return False
    finally:
        hass.data.pop(key, None)
        if entry.state is not ConfigEntryState.LOADED:
            async_unregister_frontend(hass)
