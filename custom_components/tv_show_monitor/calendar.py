"""Opt-in per-show calendars backed entirely by the shared schedule."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import TVShowMonitorConfigEntry
from .const import DOMAIN, ConfiguredShow, EpisodeInfo, calendar_ids
from .coordinator import TVShowMonitorCoordinator
from .entity import TVShowMonitorEntity
from .schedule import actionable_episodes, episode_stamp, local_date, schedule_freshness

DEFAULT_DURATION_MINUTES = 60


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TVShowMonitorConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Only create calendars that the administrator explicitly selected."""
    coordinator = entry.runtime_data.coordinator
    selected = calendar_ids(entry.options)
    async_add_entities(
        ShowCalendar(coordinator, show)
        for show in coordinator.shows
        if show.tvmaze_id in selected
    )


class ShowCalendar(TVShowMonitorEntity, CalendarEntity):
    """Expose one series under its own independently permissioned calendar ID."""

    _attr_translation_key = "episodes"

    def __init__(
        self, coordinator: TVShowMonitorCoordinator, show: ConfiguredShow
    ) -> None:
        super().__init__(coordinator, show)
        self._attr_unique_id = f"{DOMAIN}_{show.tvmaze_id}_calendar"

    @property
    def available(self) -> bool:
        state = self.result.state
        return (
            super().available
            and schedule_freshness(
                state,
                datetime.now(UTC),
                self.coordinator.poll_interval,
                self.coordinator.zone,
            )
            != "unavailable"
            and state.has_successful_value
        )

    async def async_update(self) -> None:
        """Core's calendar boundary updates only need the cached snapshot."""

    @property
    def event(self) -> CalendarEvent | None:
        """Choose the earliest active or upcoming event, including overlapping ones."""
        now = dt_util.now().astimezone(UTC)
        return next(
            (
                event
                for event in self._events()
                if event.end_datetime_local.astimezone(UTC) > now
            ),
            None,
        )

    async def async_get_events(
        self,
        hass: HomeAssistant,
        start_date: datetime,
        end_date: datetime,
    ) -> list[CalendarEvent]:
        """Include every overlap, using an exclusive end and actual DST boundaries."""
        start, end = start_date.astimezone(UTC), end_date.astimezone(UTC)
        return [
            event
            for event in self._events()
            if event.start_datetime_local.astimezone(UTC) < end
            and event.end_datetime_local.astimezone(UTC) > start
        ]

    def _events(self) -> list[CalendarEvent]:
        state = self.result.state
        freshness = schedule_freshness(
            state,
            datetime.now(UTC),
            self.coordinator.poll_interval,
            self.coordinator.zone,
        )
        source = f"TVmaze #{self.show.tvmaze_id} · {freshness}"
        if state.episodes_verified_at:
            source += f" · {state.episodes_verified_at}"
        if state.episodes_truncated:
            source += " · partial schedule"
        events = [
            event
            for episode in actionable_episodes(state)
            if (event := self._event_for(episode, source)) is not None
        ]
        return sorted(
            events,
            key=lambda event: (
                event.start_datetime_local.astimezone(UTC),
                event.uid or "",
            ),
        )

    def _event_for(self, episode: EpisodeInfo, source: str) -> CalendarEvent | None:
        start: date | datetime
        end: date | datetime
        if stamp := episode_stamp(episode):
            start = stamp
            minutes = (
                episode.runtime
                if episode.runtime and 0 < episode.runtime <= 1440
                else DEFAULT_DURATION_MINUTES
            )
            end = stamp + timedelta(minutes=minutes)
        elif day := local_date(episode, self.coordinator.zone):
            start = day
            end = day + timedelta(days=1)
        else:
            return None
        number = (
            f"S{episode.season:02}E{episode.number:02} "
            if episode.season is not None and episode.number is not None
            else ""
        )
        return CalendarEvent(
            start=start,
            end=end,
            summary=f"{self.show.canonical_name} — {number}{episode.name}",
            description=source,
            uid=f"{DOMAIN}-{self.show.tvmaze_id}-{episode.episode_id}",
        )
