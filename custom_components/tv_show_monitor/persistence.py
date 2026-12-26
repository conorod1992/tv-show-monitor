"""Validate and verify the schedule cache using Home Assistant's storage API."""

from __future__ import annotations

from typing import Any

from homeassistant.core import CoreState
from homeassistant.helpers.storage import Store

from .const import LastKnownState
from .schedule import parse_stamp, validate_airing


class ScheduleStore(Store[dict[str, object]]):
    """Check that Core accepted our snapshot, including on read-only storage."""

    async def async_save(self, data: dict[str, object]) -> None:
        """Core may log a write error without propagating it to the caller."""
        await super().async_save(data)
        # Core queues a final write while stopping. In that case async_load
        # can only return the pending data, so it cannot verify the result.
        if (
            self.hass.state is not CoreState.stopping
            and await self.async_load() != data
        ):
            raise OSError("Schedule cache did not match the saved snapshot")


def restore_state(raw: dict[str, Any]) -> LastKnownState:
    """Reject shapes that would silently discard data during normalisation."""
    state = LastKnownState.from_dict(raw)
    normalized = state.as_dict()
    if not raw.keys() & normalized.keys():
        raise ValueError("Unrecognised show record")
    for field in ("episode", "previous_episode"):
        if raw.get(field) is not None and not isinstance(raw[field], dict):
            raise ValueError("Invalid cached episode")
    for field in (
        "schedule_days",
        "episodes",
        "delivered_events",
        "scheduled_episode_ids",
        "unconfirmed_episode_ids",
    ):
        if field in raw and raw[field] is not None:
            value = raw[field]
            if (
                not isinstance(value, list)
                or normalized[field] is None
                or len(value) != len(normalized[field])
            ):
                raise ValueError("Invalid cached collection")
    for field in (
        "has_successful_value",
        "last_attempt_successful",
        "episodes_truncated",
    ):
        if raw.get(field) is not None and not isinstance(raw[field], bool):
            raise ValueError("Invalid cached flag")
    for field in (
        "last_successful_update",
        "last_update_attempt",
        "episodes_verified_at",
        "airings_tracked_from",
    ):
        if raw.get(field) is not None and parse_stamp(getattr(state, field)) is None:
            raise ValueError("Unsupported cached timestamp")
    for item in [
        *(raw.get("episodes") or []),
        raw.get("episode"),
        raw.get("previous_episode"),
    ]:
        if item is not None and type(item.get("episode_id")) is not int:
            raise ValueError("Invalid cached episode ID")
    if len({episode.episode_id for episode in state.episodes}) != len(state.episodes):
        raise ValueError("Repeated cached episode ID")
    for episode in (*state.episodes, state.episode, state.previous_episode):
        if episode is None:
            continue
        if episode.episode_id <= 0:
            raise ValueError("Invalid cached episode ID")
        validate_airing(episode.air_date, episode.air_time, episode.air_stamp)
    return state
