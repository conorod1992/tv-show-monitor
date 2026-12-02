"""Coordinator with per-show failure isolation and persistent last-good state."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import cached_property
from zoneinfo import ZoneInfo

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_CORE_CONFIG_UPDATE, EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import (
    async_track_point_in_time,
    async_track_time_change,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .api import TVMazeClient, TVMazeError, TVMazeNotFoundError
from .const import (
    CONF_REMINDER_LEADS,
    DOMAIN,
    ENDED_RECHECK_DAYS,
    EVENT_EPISODE_AIRING,
    EVENT_EPISODE_REMINDER,
    EVENT_EPISODE_TODAY,
    EVENT_SCHEDULE_CHANGED,
    EVENT_STATUS_CHANGED,
    MAX_EVENT_KEYS,
    MISSING_SHOW_404_THRESHOLD,
    REMINDER_LEADS,
    STORAGE_KEY_PREFIX,
    STORAGE_VERSION,
    ConfiguredShow,
    EpisodeInfo,
    LastKnownState,
    ShowUpdateResult,
)
from .repairs import async_create_missing_show_issue, async_delete_missing_show_issue
from .schedule import (
    bounded_episodes,
    episode_list_error,
    episode_stamp,
    has_aired,
    has_upcoming_episodes,
    local_date,
    schedule_freshness,
    summarize,
)

_LOGGER = logging.getLogger(__name__)
MAX_CONCURRENT_REQUESTS = 5
AIRING_EVENT_CATCH_UP_WINDOW = timedelta(hours=6)
REMINDER_TIMER_GRACE = timedelta(minutes=2)
UTC_ZONE = ZoneInfo("UTC")


class TVShowMonitorCoordinator(DataUpdateCoordinator[dict[int, ShowUpdateResult]]):
    """Fetch all shows in one cycle while isolating individual failures."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: TVMazeClient,
        shows: tuple[ConfiguredShow, ...],
        poll_interval_hours: int,
        config_entry: ConfigEntry,
        *,
        skip_initial_unchanged: bool = False,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=timedelta(hours=poll_interval_hours),
            always_update=False,
        )
        self.client = client
        self.shows = shows
        self._entry_id = config_entry.entry_id
        self._skip_initial_unchanged = skip_initial_unchanged
        self._states: dict[int, LastKnownState] = {}
        self._store: Store[dict[str, object]] = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}.{config_entry.entry_id}"
        )
        self._storage_writes_enabled = True
        self._save_lock = asyncio.Lock()
        self._refresh_lock = asyncio.Lock()
        self._show_refresh_tasks: set[asyncio.Task[None]] = set()
        self._closed = False
        self.zone = ZoneInfo(hass.config.time_zone)
        selected_leads = config_entry.options.get(CONF_REMINDER_LEADS, [])
        self._reminder_leads = (
            tuple(int(lead) for lead in REMINDER_LEADS if lead in selected_leads)
            if isinstance(selected_leads, list)
            else ()
        )
        self._cancel_day_listener: Callable[[], None] | None = None
        self._cancel_config_listener: Callable[[], None] | None = None
        self._airing_listeners: dict[int, Callable[[], None]] = {}
        self._startup_events_ready = True
        self._cancel_started_listener: Callable[[], None] | None = None
        self._startup_events: dict[
            tuple[str, int, str], tuple[ConfiguredShow, LastKnownState, EpisodeInfo]
        ] = {}

    async def _async_setup(self) -> None:
        """Restore valid state and prune deliberately removed shows."""
        self._cancel_config_listener = self.hass.bus.async_listen(
            EVENT_CORE_CONFIG_UPDATE, self._handle_timezone_change
        )
        if not self.hass.is_running:
            # Automation triggers are attached on HOMEASSISTANT_STARTED. Do not
            # consume delivery markers while those listeners are still absent.
            self._startup_events_ready = False
            self._cancel_started_listener = self.hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_STARTED, self._handle_homeassistant_started
            )
        try:
            stored = await self._store.async_load() or {}
        except Exception as err:  # Storage backends can raise implementation errors.
            self._storage_writes_enabled = False
            _LOGGER.error(
                "Unable to load TV Show Monitor persistent state; persistent writes "
                "are disabled until the integration is reloaded: %s",
                err,
            )
            self._ensure_day_listener()
            return

        raw_states = stored.get("shows", {})
        if isinstance(raw_states, dict):
            for show in self.shows:
                raw = raw_states.get(str(show.tvmaze_id))
                if isinstance(raw, dict):
                    try:
                        state = LastKnownState.from_dict(raw)
                    except KeyError, TypeError, ValueError:
                        _LOGGER.warning(
                            "Ignoring invalid persisted state for TVmaze show ID %s",
                            show.tvmaze_id,
                        )
                    else:
                        self._states[show.tvmaze_id] = state
                        if state.consecutive_not_found >= MISSING_SHOW_404_THRESHOLD:
                            async_create_missing_show_issue(
                                self.hass, self._entry_id, show
                            )
        self._ensure_day_listener()
        for show in self.shows:
            self._fire_episode_today_if_due(show)
            self._catch_up_episode_airing_if_due(show)
            self._schedule_airing_event(show)
        await self._async_save()

    @callback
    def _handle_homeassistant_started(self, _event: object) -> None:
        """Deliver restored/startup episode notifications after automations attach."""
        if self._closed:
            return
        self._cancel_started_listener = None
        self._startup_events_ready = True
        changed = False
        for (event_type, _show_id, key), (
            show,
            state,
            episode,
        ) in self._startup_events.items():
            changed = (
                self._emit_episode_event(show, state, episode, key, event_type)
                or changed
            )
        self._startup_events.clear()
        for show in self.shows:
            changed = self._fire_episode_today_if_due(show) or changed
            changed = self._catch_up_episode_airing_if_due(show) or changed
            self._schedule_airing_event(show)
        if changed:
            self.hass.async_create_task(self._async_save())

    async def _async_update_data(self) -> dict[int, ShowUpdateResult]:
        """Refresh due shows, preserving last-good state on errors."""
        async with self._refresh_lock:
            if not self._closed:
                await self._async_refresh_due_shows()
                await self._async_save()
        return {
            show.tvmaze_id: ShowUpdateResult(
                show, self._states.get(show.tvmaze_id, LastKnownState())
            )
            for show in self.shows
        }

    async def _async_refresh_due_shows(self) -> None:
        """Track the per-show request tasks so unload can cancel the cycle."""
        semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
        now = datetime.now(UTC)
        skip_cached = self._skip_initial_unchanged
        self._skip_initial_unchanged = False
        try:
            async with asyncio.TaskGroup() as group:
                for show in self.shows:
                    state = self._states.get(show.tvmaze_id, LastKnownState())
                    if _should_skip_ended_refresh(state, now, self.zone) or (
                        skip_cached and state.has_successful_value
                    ):
                        continue
                    task = group.create_task(
                        self._async_refresh_show(show, semaphore, now)
                    )
                    self._show_refresh_tasks.add(task)
        finally:
            self._show_refresh_tasks.clear()

    @cached_property
    def aggregate_values(self) -> dict[str, datetime | str | int | None]:
        """Share one calculation across all aggregate entities."""
        return summarize(
            self.data.values(),
            datetime.now(UTC),
            self.zone,
            self.update_interval or timedelta(hours=24),
        )

    @property
    def active(self) -> bool:
        """Return whether this cache belongs to the current loaded coordinator."""
        return not self._closed and self.data is not None

    @callback
    def async_update_listeners(self) -> None:
        """Invalidate derived counts at refresh, midnight and exact airings."""
        self.__dict__.pop("aggregate_values", None)
        super().async_update_listeners()

    async def _async_refresh_show(
        self,
        show: ConfiguredShow,
        semaphore: asyncio.Semaphore,
        now: datetime,
    ) -> None:
        """Refresh one show while respecting the per-cycle concurrency limit."""
        async with semaphore:
            attempt = now.isoformat()
            previous = self._states.get(show.tvmaze_id, LastKnownState())
            try:
                schedule = await self.client.async_get_show_schedule(show.tvmaze_id)
            except TVMazeNotFoundError as err:
                error = _safe_error(err)
                not_found_count = previous.consecutive_not_found + 1
                _LOGGER.warning(
                    "TVmaze show ID %s was not found (%s/%s)",
                    show.tvmaze_id,
                    not_found_count,
                    MISSING_SHOW_404_THRESHOLD,
                )
                self._states[show.tvmaze_id] = replace(
                    self._states.get(show.tvmaze_id, previous),
                    last_update_attempt=attempt,
                    last_attempt_successful=False,
                    last_error=error,
                    consecutive_not_found=not_found_count,
                )
                if not_found_count >= MISSING_SHOW_404_THRESHOLD:
                    async_create_missing_show_issue(self.hass, self._entry_id, show)
            except TVMazeError as err:
                error = _safe_error(err)
                _LOGGER.warning(
                    "Refresh failed for TVmaze show ID %s: %s", show.tvmaze_id, error
                )
                self._states[show.tvmaze_id] = replace(
                    self._states.get(show.tvmaze_id, previous),
                    last_update_attempt=attempt,
                    last_attempt_successful=False,
                    last_error=error,
                )
            except (KeyError, TypeError, ValueError) as err:
                error = _safe_error(err)
                _LOGGER.warning(
                    "Unable to parse refresh for TVmaze show ID %s: %s",
                    show.tvmaze_id,
                    error,
                )
                self._states[show.tvmaze_id] = replace(
                    self._states.get(show.tvmaze_id, previous),
                    last_update_attempt=attempt,
                    last_attempt_successful=False,
                    last_error=error,
                )
            except Exception:  # Keep one unexpected client failure isolated per show.
                _LOGGER.exception(
                    "Unexpected refresh failure for TVmaze show ID %s",
                    show.tvmaze_id,
                )
                self._states[show.tvmaze_id] = replace(
                    self._states.get(show.tvmaze_id, previous),
                    last_update_attempt=attempt,
                    last_attempt_successful=False,
                    last_error="Unexpected refresh error",
                )
            else:
                async_delete_missing_show_issue(
                    self.hass, self._entry_id, show.tvmaze_id
                )
                if previous.has_successful_value:
                    change_type = _schedule_change_type(
                        previous.episode, schedule.next_episode, now, self.zone
                    )
                    if change_type is not None:
                        self.hass.bus.async_fire(
                            EVENT_SCHEDULE_CHANGED,
                            _schedule_event_data(
                                show,
                                change_type,
                                previous.episode,
                                schedule.next_episode,
                            ),
                        )
                    if (
                        previous.show_status is not None
                        and schedule.show_status is not None
                        and previous.show_status != schedule.show_status
                    ):
                        self.hass.bus.async_fire(
                            EVENT_STATUS_CHANGED,
                            {
                                "tvmaze_show_id": show.tvmaze_id,
                                "show_name": show.canonical_name,
                                "old_status": previous.show_status,
                                "new_status": schedule.show_status,
                            },
                        )

                # An airing or midnight callback may have fired while the request
                # was in flight. Preserve its marker from the latest state.
                latest = self._states.get(show.tvmaze_id, previous)
                today_key = _episode_today_key(
                    schedule.next_episode, self.hass.config.time_zone
                )
                airing_key = _episode_airing_key(schedule.next_episode)
                list_error = episode_list_error(schedule)
                verified = schedule.episode_list is not None and list_error is None
                episodes = latest.episodes
                if verified and schedule.episode_list is not None:
                    episodes = schedule.episode_list
                elif schedule.next_episode is not None:
                    # Keep secondary episodes and accept an embedded correction.
                    by_id = {episode.episode_id: episode for episode in episodes}
                    by_id[schedule.next_episode.episode_id] = schedule.next_episode
                    episodes = tuple(by_id.values())
                episodes, truncated = bounded_episodes(
                    episodes, datetime.now(UTC), self.zone
                )
                delivered = dict.fromkeys(latest.delivered_events)
                if latest.episode_today_fired_key:
                    delivered[
                        f"{EVENT_EPISODE_TODAY}:{latest.episode_today_fired_key}"
                    ] = None
                if latest.episode_airing_fired_key:
                    delivered[
                        f"{EVENT_EPISODE_AIRING}:{latest.episode_airing_fired_key}"
                    ] = None
                self._states[show.tvmaze_id] = LastKnownState(
                    has_successful_value=True,
                    episode=schedule.next_episode,
                    last_successful_update=attempt,
                    last_update_attempt=attempt,
                    last_attempt_successful=True,
                    show_status=schedule.show_status,
                    previous_episode=schedule.previous_episode,
                    show_image_url=schedule.show_image_url,
                    consecutive_not_found=0,
                    ended_date=schedule.ended_date,
                    network_name=schedule.network_name,
                    web_channel_name=schedule.web_channel_name,
                    schedule_days=schedule.schedule_days,
                    schedule_time=schedule.schedule_time,
                    summary=schedule.summary,
                    episodes=episodes,
                    episodes_verified_at=datetime.now(UTC).isoformat()
                    if verified
                    else latest.episodes_verified_at,
                    episodes_error=list_error,
                    episodes_truncated=truncated
                    or (not verified and latest.episodes_truncated),
                    delivered_events=tuple(delivered)[-MAX_EVENT_KEYS:],
                    episode_today_fired_key=(
                        latest.episode_today_fired_key
                        if latest.episode_today_fired_key == today_key
                        else None
                    ),
                    episode_airing_fired_key=(
                        latest.episode_airing_fired_key
                        if latest.episode_airing_fired_key == airing_key
                        else None
                    ),
                )
                self._fire_episode_today_if_due(show)
                # Newly discovered broadcasts can already be airing by the time
                # the request finishes. Apply the same bounded catch-up used
                # after an integration restart.
                self._catch_up_episode_airing_if_due(show)
                self._schedule_airing_event(show)

    def _ensure_day_listener(self) -> None:
        """Check for episode-day transitions at local midnight."""
        if self._cancel_day_listener is not None:
            return
        self._cancel_day_listener = async_track_time_change(
            self.hass,
            self._handle_local_midnight,
            hour=0,
            minute=0,
            second=0,
        )

    @callback
    def _handle_timezone_change(self, _event: object) -> None:
        """Realign local-day processing when Home Assistant changes timezone."""
        if self._closed or self.zone.key == self.hass.config.time_zone:
            return
        self.zone = ZoneInfo(self.hass.config.time_zone)
        if self._cancel_day_listener is not None:
            self._cancel_day_listener()
            self._cancel_day_listener = None
        self._ensure_day_listener()
        self._handle_local_midnight(dt_util.now())

    @callback
    def _handle_local_midnight(self, _now: datetime) -> None:
        """Fire today's episode events once the local date changes."""
        if self._closed:
            return
        changed = False
        for show in self.shows:
            changed = self._fire_episode_today_if_due(show) or changed
        # days_until is derived from the local date even without an API refresh.
        self.async_update_listeners()
        if changed:
            self.hass.async_create_task(self._async_save())

    def _fire_episode_today_if_due(self, show: ConfiguredShow) -> bool:
        """Fire for each scheduled episode on the current HA-local date."""
        state = self._states.get(show.tvmaze_id)
        if state is None:
            return False
        today = dt_util.now().astimezone(self.zone).date()
        changed = False
        for episode in _event_episodes(state):
            key = _episode_today_key(episode, self.hass.config.time_zone)
            if key is not None and local_date(episode, self.zone) == today:
                changed |= self._emit_episode_event(
                    show, state, episode, key, EVENT_EPISODE_TODAY
                )
        return changed

    def _catch_up_episode_airing_if_due(
        self, show: ConfiguredShow, now: datetime | None = None
    ) -> bool:
        """Deliver all exact airings within the existing catch-up window."""
        state = self._states.get(show.tvmaze_id)
        if state is None:
            return False
        now = now or datetime.now(UTC)
        changed = False
        for episode in _event_episodes(state):
            airing = episode_stamp(episode)
            if (
                airing is not None
                and now - AIRING_EVENT_CATCH_UP_WINDOW <= airing <= now
            ):
                key = _episode_airing_key(episode)
                if key is not None:
                    changed |= self._emit_episode_event(
                        show, state, episode, key, EVENT_EPISODE_AIRING
                    )
        return changed

    def _schedule_airing_event(
        self, show: ConfiguredShow, now: datetime | None = None
    ) -> None:
        """Track the next exact boundary, with one listener per show."""
        if cancel := self._airing_listeners.pop(show.tvmaze_id, None):
            cancel()
        state = self._states.get(show.tvmaze_id)
        if state is None:
            return
        now = now or datetime.now(UTC)
        airing = min(
            (
                stamp
                for episode in _event_episodes(state)
                if (stamp := episode_stamp(episode)) is not None and stamp > now
            ),
            default=None,
        )
        deadline = min(
            (due for due, _, _, _ in self._reminder_deadlines(state, now) if due > now),
            default=airing,
        )
        if airing is not None and deadline is not None:
            deadline = min(airing, deadline)
        if deadline is None:
            return

        @callback
        def _handle_airing(fired_at: datetime) -> None:
            if self._closed:
                return
            fired_at = fired_at.astimezone(UTC)
            self._airing_listeners.pop(show.tvmaze_id, None)
            changed = self._fire_due_reminders(show, deadline, fired_at)
            if airing is not None and airing <= fired_at:
                changed |= self._catch_up_episode_airing_if_due(show, fired_at)
                self.async_update_listeners()
            self._schedule_airing_event(show, fired_at)
            if changed:
                self.hass.async_create_task(self._async_save())

        self._airing_listeners[show.tvmaze_id] = async_track_point_in_time(
            self.hass, _handle_airing, deadline
        )

    def _reminder_deadlines(
        self, state: LastKnownState, now: datetime
    ) -> Iterator[tuple[datetime, EpisodeInfo, int, str]]:
        """Yield reminders based on verified absolute timestamps only."""
        if (
            not self._reminder_leads
            or not self._startup_events_ready
            or self.update_interval is None
            or schedule_freshness(state, now, self.update_interval, self.zone)
            != "fresh"
        ):
            return
        delivered = set(state.delivered_events)
        for episode in _event_episodes(state):
            stamp = episode_stamp(episode)
            if stamp is None or stamp <= now:
                continue
            for lead in self._reminder_leads:
                key = f"{EVENT_EPISODE_REMINDER}:{episode.episode_id}:{stamp.isoformat()}:{lead}"
                if key not in delivered:
                    yield stamp - timedelta(minutes=lead), episode, lead, key

    def _fire_due_reminders(
        self, show: ConfiguredShow, deadline: datetime, now: datetime
    ) -> bool:
        """Allow small timer delays while running, with no startup catch-up."""
        state = self._states[show.tvmaze_id]
        changed = False
        for due, episode, lead, key in self._reminder_deadlines(state, now):
            if max(deadline, now - REMINDER_TIMER_GRACE) <= due <= now:
                self.hass.bus.async_fire(
                    EVENT_EPISODE_REMINDER,
                    {**_episode_event_data(show, state, episode), "lead_minutes": lead},
                )
                state = _with_delivered_event(state, key)
                changed = True
        self._states[show.tvmaze_id] = state
        return changed

    def _emit_episode_event(
        self,
        show: ConfiguredShow,
        state: LastKnownState,
        episode: EpisodeInfo,
        key: str,
        event_type: str,
    ) -> bool:
        """Retain due events across startup and deduplicate by episode and time."""
        current = self._states[show.tvmaze_id]
        today = event_type == EVENT_EPISODE_TODAY
        legacy_key = (
            current.episode_today_fired_key
            if today
            else current.episode_airing_fired_key
        )
        delivery_key = f"{event_type}:{key}"
        if legacy_key == key or delivery_key in current.delivered_events:
            return False
        if not self._startup_events_ready:
            self._startup_events[event_type, show.tvmaze_id, key] = (
                show,
                state,
                episode,
            )
            return False

        self.hass.bus.async_fire(event_type, _episode_event_data(show, state, episode))
        current = _with_delivered_event(current, delivery_key)
        if (
            current.episode is not None
            and current.episode.episode_id == episode.episode_id
        ):
            current = (
                replace(current, episode_today_fired_key=key)
                if today
                else replace(current, episode_airing_fired_key=key)
            )
        self._states[show.tvmaze_id] = current
        return True

    async def _async_fire_episode_airing(self, show: ConfiguredShow, key: str) -> None:
        """Deliver an exact airing for an episode still in the schedule."""
        state = self._states.get(show.tvmaze_id)
        if state is None:
            return
        for episode in _event_episodes(state):
            if _episode_airing_key(episode) == key and self._emit_episode_event(
                show, state, episode, key, EVENT_EPISODE_AIRING
            ):
                await self._async_save()
                break

    async def async_shutdown(self) -> None:
        """Cancel integration-owned time listeners."""
        if self._closed:
            return
        self._closed = True
        await super().async_shutdown()
        for task in self._show_refresh_tasks:
            task.cancel()
        self._startup_events.clear()
        if self._cancel_started_listener is not None:
            self._cancel_started_listener()
            self._cancel_started_listener = None
        if self._cancel_day_listener is not None:
            self._cancel_day_listener()
            self._cancel_day_listener = None
        if self._cancel_config_listener is not None:
            self._cancel_config_listener()
            self._cancel_config_listener = None
        for cancel in self._airing_listeners.values():
            cancel()
        self._airing_listeners.clear()
        async with self._refresh_lock:
            if self._states:
                await self._async_save(flush=True)

    async def _async_save(self, *, flush: bool = False) -> None:
        """Atomically save current states when the persistent cache is trusted."""
        if not self._storage_writes_enabled:
            return
        try:
            async with self._save_lock:
                if self._closed and not flush:
                    return
                await self._store.async_save(
                    {
                        "shows": {
                            str(key): value.as_dict()
                            for key, value in self._states.items()
                        }
                    }
                )
        except Exception as err:  # Storage backends can raise implementation errors.
            _LOGGER.error("Unable to persist TV Show Monitor state: %s", err)


def _should_skip_ended_refresh(
    state: LastKnownState, now: datetime, zone: ZoneInfo = UTC_ZONE
) -> bool:
    """Poll ended shows without upcoming episodes only once every 30 days."""
    if (
        state.show_status != "Ended"
        or state.episode is not None
        or state.episodes_error
        or has_upcoming_episodes(state, now, zone)
    ):
        return False
    if state.last_successful_update is None:
        return False
    try:
        last_success = datetime.fromisoformat(state.last_successful_update)
    except ValueError:
        return False
    if last_success.tzinfo is None:
        last_success = last_success.replace(tzinfo=UTC)
    return now - last_success < timedelta(days=ENDED_RECHECK_DAYS)


def _schedule_change_type(
    old: EpisodeInfo | None,
    new: EpisodeInfo | None,
    now: datetime,
    zone: ZoneInfo = UTC_ZONE,
) -> str | None:
    if old is None and new is None:
        return None
    if old is None:
        return "scheduled"
    if new is None:
        if has_aired(old, now, zone):
            return None
        return "schedule_cleared"
    if old.episode_id != new.episode_id:
        if _is_routine_episode_progression(old, new, now, zone):
            return None
        return "next_episode_changed"
    if old.air_date != new.air_date or old.air_stamp != new.air_stamp:
        return "rescheduled"
    return None


def _is_routine_episode_progression(
    old: EpisodeInfo, new: EpisodeInfo, now: datetime, zone: ZoneInfo
) -> bool:
    """Return true when the old next episode has aired and the schedule advanced."""
    if not has_aired(old, now, zone):
        return False

    if old.season is not None and old.number is not None:
        if new.season is None or new.number is None:
            return False
        return (new.season, new.number) > (old.season, old.number)

    old_sort = old.air_stamp or old.air_date
    new_sort = new.air_stamp or new.air_date
    return new_sort > old_sort


def _episode_today_key(episode: EpisodeInfo | None, local_time_zone: str) -> str | None:
    if episode is None:
        return None
    return f"{episode.episode_id}:{_episode_local_air_date(episode, local_time_zone)}"


def _episode_local_air_date(episode: EpisodeInfo, local_time_zone: str) -> str:
    day = local_date(episode, ZoneInfo(local_time_zone))
    return day.isoformat() if day is not None else episode.air_date


def _episode_airing_key(episode: EpisodeInfo | None) -> str | None:
    if episode is None or episode_stamp(episode) is None:
        return None
    return f"{episode.episode_id}:{episode.air_stamp}"


def _event_episodes(state: LastKnownState) -> tuple[EpisodeInfo, ...]:
    episodes = {episode.episode_id: episode for episode in state.episodes}
    if state.episode is not None:
        episodes.setdefault(state.episode.episode_id, state.episode)
    return tuple(episodes.values())


def _with_delivered_event(state: LastKnownState, key: str) -> LastKnownState:
    return replace(
        state, delivered_events=(*state.delivered_events, key)[-MAX_EVENT_KEYS:]
    )


def _episode_event_data(
    show: ConfiguredShow, state: LastKnownState, episode: EpisodeInfo
) -> dict[str, object]:
    return {
        "tvmaze_show_id": show.tvmaze_id,
        "show_name": show.canonical_name,
        "episode_id": episode.episode_id,
        "episode_name": episode.name,
        "season": episode.season,
        "episode_number": episode.number,
        "episode_code": _episode_code(episode),
        "air_date": episode.air_date,
        "air_time": episode.air_time,
        "air_stamp": episode.air_stamp,
        "runtime": episode.runtime,
        "network": state.network_name,
        "web_channel": state.web_channel_name,
    }


def _episode_code(episode: EpisodeInfo) -> str | None:
    if episode.season is None or episode.number is None:
        return None
    return f"S{episode.season:02d}E{episode.number:02d}"


def _schedule_event_data(
    show: ConfiguredShow,
    change_type: str,
    old: EpisodeInfo | None,
    new: EpisodeInfo | None,
) -> dict[str, object]:
    return {
        "tvmaze_show_id": show.tvmaze_id,
        "show_name": show.canonical_name,
        "change_type": change_type,
        "old_episode_id": old.episode_id if old else None,
        "new_episode_id": new.episode_id if new else None,
        "old_air_date": old.air_date if old else None,
        "new_air_date": new.air_date if new else None,
        "old_air_stamp": old.air_stamp if old else None,
        "new_air_stamp": new.air_stamp if new else None,
    }


def _safe_error(err: Exception) -> str:
    """Create a concise, user-safe diagnostic string."""
    message = str(err).strip() or type(err).__name__
    return message[:160]
