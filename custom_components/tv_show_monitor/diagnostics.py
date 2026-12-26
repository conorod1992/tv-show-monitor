"""Sanitised diagnostics for TV Show Monitor."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from . import TVShowMonitorConfigEntry
from .const import (
    CONF_POLL_INTERVAL,
    DEFAULT_POLL_INTERVAL_HOURS,
    MISSING_SHOW_404_THRESHOLD,
    VERSION,
)


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: TVShowMonitorConfigEntry
) -> dict[str, Any]:
    """Return safe config-entry diagnostics without raw payloads."""
    coordinator = entry.runtime_data.coordinator
    return {
        "integration_version": VERSION,
        "poll_interval_hours": entry.options.get(
            CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL_HOURS
        ),
        "storage": coordinator.persistence_diagnostics(),
        "shows": [
            {
                "canonical_name": result.show.canonical_name,
                "tvmaze_id": result.show.tvmaze_id,
                "show_status": result.state.show_status,
                "ended_date": result.state.ended_date,
                "network": result.state.network_name,
                "web_channel": result.state.web_channel_name,
                "schedule_days": list(result.state.schedule_days),
                "schedule_time": result.state.schedule_time,
                "next_episode_id": result.state.episode.episode_id
                if result.state.episode
                else None,
                "previous_episode_id": result.state.previous_episode.episode_id
                if result.state.previous_episode
                else None,
                "has_successful_value": result.state.has_successful_value,
                "has_persisted_successful_value": bool(
                    (saved := coordinator.persisted_state(result.show.tvmaze_id))
                    and saved.has_successful_value
                ),
                "persisted_successful_update": saved.last_successful_update
                if saved
                else None,
                "consecutive_not_found": result.state.consecutive_not_found,
                "missing_from_tvmaze": (
                    result.state.consecutive_not_found >= MISSING_SHOW_404_THRESHOLD
                ),
                "last_successful_update": result.state.last_successful_update,
                "last_update_attempt": result.state.last_update_attempt,
                "last_attempt_successful": result.state.last_attempt_successful,
                "last_error": result.state.last_error,
                "episode_list_verified_at": result.state.episodes_verified_at,
                "episode_list_error": result.state.episodes_error,
                "episode_list_truncated": result.state.episodes_truncated,
                "cached_episode_count": len(result.state.episodes),
            }
            for result in coordinator.data.values()
        ],
    }
