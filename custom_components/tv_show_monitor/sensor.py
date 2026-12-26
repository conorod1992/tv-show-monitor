"""Next-episode sensors for TV Show Monitor."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import TVShowMonitorConfigEntry
from .const import (
    AGGREGATE_ID_PREFIX,
    DOMAIN,
    MISSING_SHOW_404_THRESHOLD,
    NAME,
    NO_NEXT_EPISODE,
    EpisodeInfo,
)
from .coordinator import TVShowMonitorCoordinator
from .entity import TVShowMonitorEntity
from .schedule import episode_stamp


async def async_setup_entry(
    hass: Any,
    entry: TVShowMonitorConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create the per-show sensors and the integration schedule device."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        TVShowNextEpisodeSensor(coordinator, show) for show in coordinator.shows
    )
    async_add_entities(
        TVShowScheduleSensor(coordinator, entry.entry_id, description)
        for description in SCHEDULE_SENSORS
    )


SCHEDULE_SENSORS = (
    SensorEntityDescription(
        key="next_airing",
        translation_key="next_airing",
        device_class=SensorDeviceClass.TIMESTAMP,
    ),
    SensorEntityDescription(
        key="next_show",
        translation_key="next_show",
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(key="episodes_today", translation_key="episodes_today"),
    SensorEntityDescription(key="episodes_week", translation_key="episodes_week"),
    SensorEntityDescription(
        key="episodes_recent",
        translation_key="episodes_recent",
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(key="shows_followed", translation_key="shows_followed"),
    SensorEntityDescription(
        key="shows_awaiting",
        translation_key="shows_awaiting",
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(key="shows_stale", translation_key="shows_stale"),
)


class TVShowScheduleSensor(CoordinatorEntity[TVShowMonitorCoordinator], SensorEntity):
    """A scalar sensor backed by the integration-wide cached schedule."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: TVShowMonitorCoordinator,
        entry_id: str,
        description: SensorEntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{AGGREGATE_ID_PREFIX}{entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"schedule:{entry_id}")},
            name=NAME,
            manufacturer="TVmaze",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def native_value(self) -> datetime | str | int | None:
        """Return the scalar value; a missing timestamp is unknown."""
        return self.coordinator.aggregate_values[self.entity_description.key]


class TVShowNextEpisodeSensor(TVShowMonitorEntity, SensorEntity):
    """The next scheduled episode date for one show."""

    _attr_translation_key = "next_episode"

    @property
    def available(self) -> bool:
        """Retain transient failures but hide persistently missing TVmaze shows."""
        state = self.result.state
        return (
            state.has_successful_value
            and state.consecutive_not_found < MISSING_SHOW_404_THRESHOLD
        )

    @property
    def native_value(self) -> str | None:
        """Return the next air date or a lifecycle-aware no-episode state."""
        state = self.result.state
        if not state.has_successful_value:
            return None
        if state.episode is not None:
            return state.episode.air_date
        return _no_episode_state(state.show_status)

    @property
    def entity_picture(self) -> str | None:
        """Use TVmaze's show artwork when available."""
        return self.result.state.show_image_url

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose show, episode, lifecycle and safe refresh diagnostics."""
        result = self.result
        state = result.state
        attributes: dict[str, Any] = {
            "tv_show_monitor_entity": True,
            "tvmaze_show_id": result.show.tvmaze_id,
            "show_name": result.show.canonical_name,
            "show_url": result.show.show_url,
            "show_status": state.show_status,
            "ended_date": state.ended_date,
            "network": state.network_name,
            "web_channel": state.web_channel_name,
            "schedule_days": list(state.schedule_days),
            "schedule_time": state.schedule_time,
            "poll_interval_hours": (
                self.coordinator.update_interval.total_seconds() / 3600
                if self.coordinator.update_interval is not None
                else None
            ),
            "last_successful_update": state.last_successful_update,
            "last_update_attempt": state.last_update_attempt,
            "last_attempt_successful": state.last_attempt_successful,
            "consecutive_not_found": state.consecutive_not_found,
            "missing_from_tvmaze": (
                state.consecutive_not_found >= MISSING_SHOW_404_THRESHOLD
            ),
        }
        episode = state.episode
        if state.has_successful_value and episode is None:
            attributes["next_episode_found"] = False
        elif episode is not None:
            attributes.update(
                {
                    "next_episode_found": True,
                    "episode_id": episode.episode_id,
                    "episode_name": episode.name,
                    "season": episode.season,
                    "episode_number": episode.number,
                    "episode_type": episode.episode_type,
                    "air_date": episode.air_date,
                    "air_time": episode.air_time,
                    "air_stamp": episode.air_stamp,
                    "next_airing": episode.air_stamp,
                    "airtime_confirmed": episode_stamp(episode) is not None,
                    "runtime": episode.runtime,
                    "episode_url": episode.url,
                }
            )
            days_until = _days_until(episode.air_date)
            if days_until is not None:
                attributes["days_until"] = days_until
            code = _episode_code(episode)
            if code is not None:
                attributes["episode_code"] = code

        previous = state.previous_episode
        if previous is not None:
            attributes.update(
                {
                    "previous_episode_id": previous.episode_id,
                    "previous_episode_name": previous.name,
                    "previous_season": previous.season,
                    "previous_episode_number": previous.number,
                    "previous_air_date": previous.air_date,
                    "previous_air_time": previous.air_time,
                    "previous_air_stamp": previous.air_stamp,
                    "previous_episode_url": previous.url,
                }
            )
            code = _episode_code(previous)
            if code is not None:
                attributes["previous_episode_code"] = code

            if state.show_status == "Ended" and state.episode is None:
                attributes.update(
                    {
                        "final_episode_id": previous.episode_id,
                        "final_episode_name": previous.name,
                        "final_episode_air_date": previous.air_date,
                    }
                )
                if code is not None:
                    attributes["final_episode_code"] = code

        if state.last_attempt_successful is False:
            attributes["last_error"] = state.last_error
        return attributes


def _no_episode_state(show_status: str | None) -> str:
    if show_status == "Ended":
        return "Ended"
    if show_status == "Running":
        return "No next episode scheduled"
    if show_status == "In Development":
        return "In Development"
    if show_status == "To Be Determined":
        return "To Be Determined"
    return NO_NEXT_EPISODE


def _days_until(air_date: str) -> int | None:
    try:
        scheduled = date.fromisoformat(air_date)
    except ValueError:
        return None
    return (scheduled - dt_util.now().date()).days


def _episode_code(episode: EpisodeInfo) -> str | None:
    if episode.season is None or episode.number is None:
        return None
    return f"S{episode.season:02d}E{episode.number:02d}"
