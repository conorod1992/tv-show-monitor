"""Shared reload policy for viewer and native options edits."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.components import automation
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
from .frontend import async_unregister_frontend
from .query import show_entity_id

_LOGGER = logging.getLogger(__name__)


def management_reload_key(entry: ConfigEntry) -> str:
    """Scope the reload to this entry and this Home Assistant instance."""
    return f"{DOMAIN}_management_reload_{entry.entry_id}"


async def async_reload_options(
    hass: HomeAssistant, entry: ConfigEntry, options: dict[str, Any] | None = None
) -> bool:
    """Keep frontend registrations and existing poll deadlines across an edit."""
    key = management_reload_key(entry)
    task: asyncio.Task[bool] | None = hass.data.get(key)
    if task is None:
        # Mark the reload before publishing options or notifying listeners.
        task = hass.async_create_task(
            _async_apply_options(hass, entry, key), eager_start=False
        )
        hass.data[key] = task
    if options is not None:
        hass.config_entries.async_update_entry(entry, options=options)
    # A browser disconnect must not interrupt a shared reload.
    return await asyncio.shield(task)


async def _async_apply_options(
    hass: HomeAssistant, entry: ConfigEntry, key: str
) -> bool:
    """Keep the panel registered until even an edit made during setup is loaded."""
    try:
        while True:
            requested = entry.options
            if not await hass.config_entries.async_reload(entry.entry_id):
                return False
            if requested == entry.options:
                return True
    except Exception:
        _LOGGER.exception("Unable to reload TV Show Monitor after saving changes")
        return False
    finally:
        hass.data.pop(key, None)
        if entry.state is not ConfigEntryState.LOADED:
            async_unregister_frontend(hass)


def affected_references(hass: HomeAssistant, show_id: int) -> list[str]:
    """Report known sensor and automation references to administrators only.

    Core cannot discover every reference in a template, card or trigger field.
    """
    registry = er.async_get(hass)
    if not (entity_id := show_entity_id(registry, show_id)):
        return []
    references = [entity_id]
    if "automation" in hass.config.components:
        related = set(automation.automations_with_entity(hass, entity_id))
        if (entity := registry.async_get(entity_id)) and entity.device_id:
            related.update(automation.automations_with_device(hass, entity.device_id))
        references.extend(sorted(related))
    return references
