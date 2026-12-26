"""TV Show Monitor integration setup."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import llm
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from .assist import ScheduleAPI
from .const import (
    CONF_POLL_INTERVAL,
    CONF_SHOWS,
    DEFAULT_POLL_INTERVAL_HOURS,
    DOMAIN,
    PLATFORMS,
    STORAGE_KEY_PREFIX,
    STORAGE_VERSION,
    ConfiguredShow,
    calendar_ids,
)
from .coordinator import TVShowMonitorCoordinator
from .frontend import async_register_frontend, async_unregister_frontend
from .management import async_reload_options, management_reload_key
from .pacing import request_pacer
from .query import SERVICE_QUERY, async_register_query_action
from .rate_limited_api import RateLimitedTVMazeClient
from .repairs import async_delete_missing_show_issue, async_storage_issue
from .schedule_websocket import async_schedule_changed
from .websocket_api import async_register_websocket_api

_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class TVShowMonitorRuntimeData:
    """Runtime objects for a loaded config entry."""

    coordinator: TVShowMonitorCoordinator


type TVShowMonitorConfigEntry = ConfigEntry[TVShowMonitorRuntimeData]


async def async_setup_entry(
    hass: HomeAssistant, entry: TVShowMonitorConfigEntry
) -> bool:
    """Set up TV Show Monitor from a config entry."""
    async_register_websocket_api(hass)
    await async_register_frontend(hass)
    reload_key = management_reload_key(entry)
    initial_options = entry.options

    @callback
    def remove_frontend() -> None:
        if hass.data.get(reload_key) is not True:
            async_unregister_frontend(hass)

    entry.async_on_unload(remove_frontend)

    raw_shows = entry.options.get(CONF_SHOWS, entry.data[CONF_SHOWS])
    shows = tuple(ConfiguredShow.from_dict(item) for item in raw_shows)
    await _async_remove_obsolete_registry_entries(hass, entry, shows)
    coordinator = TVShowMonitorCoordinator(
        hass,
        RateLimitedTVMazeClient(async_get_clientsession(hass), request_pacer(hass)),
        shows,
        int(entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL_HOURS)),
        entry,
        skip_initial_unchanged=hass.data.get(reload_key) is True,
    )
    entry.async_on_unload(coordinator.async_shutdown)
    entry.runtime_data = TVShowMonitorRuntimeData(coordinator)
    await coordinator.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(
        llm.async_register_api(hass, ScheduleAPI(hass, DOMAIN, coordinator))
    )
    async_register_query_action(hass, coordinator)
    entry.async_on_unload(lambda: hass.services.async_remove(DOMAIN, SERVICE_QUERY))

    @callback
    def publish_schedule() -> None:
        async_schedule_changed(hass)

    @callback
    def entity_updated(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        """A renamed sensor changes both its action target and its read policy."""
        data = event.data
        if data["action"] != "update" or "old_entity_id" not in data:
            return
        entity = er.async_get(hass).async_get(data["entity_id"])
        if (
            entity
            and entity.platform == DOMAIN
            and entity.config_entry_id == entry.entry_id
        ):
            publish_schedule()

    async def options_updated(hass: HomeAssistant, updated: ConfigEntry) -> None:
        if (
            coordinator.active
            and updated.options != initial_options
            and not hass.data.get(reload_key)
        ):
            await async_reload_options(hass, updated)

    entry.async_on_unload(entry.add_update_listener(options_updated))
    entry.async_on_unload(
        hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, entity_updated)
    )
    entry.async_on_unload(coordinator.async_add_listener(publish_schedule))
    entry.async_on_unload(entry.async_on_state_change(publish_schedule))
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: TVShowMonitorConfigEntry
) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        async_schedule_changed(hass)
    return unloaded


async def async_remove_entry(
    hass: HomeAssistant, entry: TVShowMonitorConfigEntry
) -> None:
    """Remove persistent state and repair issues owned by a deleted entry."""
    async_unregister_frontend(hass)
    async_storage_issue(hass, entry.entry_id, failed=False)

    store: Store[dict[str, object]] = Store(
        hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}.{entry.entry_id}"
    )
    try:
        await store.async_remove()
    except Exception as err:  # Storage backends can raise implementation errors.
        _LOGGER.warning(
            "Unable to remove TV Show Monitor persistent state for entry %s: %s",
            entry.entry_id,
            err,
        )

    raw_shows = entry.options.get(CONF_SHOWS, entry.data.get(CONF_SHOWS, []))
    if not isinstance(raw_shows, list):
        return
    for item in raw_shows:
        if not isinstance(item, dict):
            continue
        try:
            tvmaze_id = int(item["tvmaze_id"])
        except KeyError, TypeError, ValueError:
            continue
        async_delete_missing_show_issue(hass, entry.entry_id, tvmaze_id)


async def _async_remove_obsolete_registry_entries(
    hass: HomeAssistant,
    entry: TVShowMonitorConfigEntry,
    shows: tuple[ConfiguredShow, ...],
) -> None:
    """Remove entities/devices and repair issues for deliberately deleted shows."""
    active_ids = {str(show.tvmaze_id) for show in shows}
    entity_registry = er.async_get(hass)
    device_registry = dr.async_get(hass)
    calendars = {
        f"{DOMAIN}_{show.tvmaze_id}_calendar"
        for show in shows
        if show.tvmaze_id in calendar_ids(entry.options)
    }
    # Drop opted-out calendars first so they cannot keep removed devices alive.
    for calendar in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
        if (
            calendar.platform == DOMAIN
            and calendar.domain == "calendar"
            and calendar.unique_id not in calendars
        ):
            entity_registry.async_remove(calendar.entity_id)

    for entity_entry in er.async_entries_for_config_entry(
        entity_registry, entry.entry_id
    ):
        if entity_entry.platform != DOMAIN:
            continue
        unique_id = entity_entry.unique_id
        if not (
            unique_id.startswith(f"{DOMAIN}_") and unique_id.endswith("_next_episode")
        ):
            continue
        tvmaze_id = unique_id[len(DOMAIN) + 1 : -len("_next_episode")]
        if not tvmaze_id.isdecimal():
            continue
        if tvmaze_id not in active_ids:
            device_id = entity_entry.device_id
            entity_registry.async_remove(entity_entry.entity_id)
            async_delete_missing_show_issue(hass, entry.entry_id, int(tvmaze_id))
            if device_id and not er.async_entries_for_device(
                entity_registry, device_id, include_disabled_entities=True
            ):
                device_registry.async_remove_device(device_id)
