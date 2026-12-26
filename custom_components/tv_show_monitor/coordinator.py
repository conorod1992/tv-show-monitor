"""Coordinator with per-show failure isolation and persistent last-good state."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import cached_property
from zoneinfo import ZoneInfo

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import EVENT_CORE_CONFIG_UPDATE, EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_track_point_in_time,
    async_track_time_change,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .api import TVMazeClient, TVMazeError, TVMazeNotFoundError
from .const import (
    CONF_REMINDER_LEADS,
    DOMAIN,
    ENDED_RECHECK_DAYS,
    EPISODE_STARTS_AIRING,
    EVENT_EPISODE_AIRING,
    EVENT_EPISODE_REMINDER,
    EVENT_EPISODE_TODAY,
    EVENT_SCHEDULE_CHANGED,
    EVENT_STATUS_CHANGED,
    MAX_EVENT_KEYS,
    MAX_RECENT_EPISODES,
    MAX_UPCOMING_EPISODES,
    MISSING_SHOW_404_THRESHOLD,
    NEW_EPISODES_SCHEDULED,
    REMINDER_LEADS,
    SHOW_STATUS_CHANGED,
    SHOW_STATUSES,
    SIGNAL_OCCURRENCE,
    STORAGE_KEY_PREFIX,
    STORAGE_VERSION,
    ConfiguredShow,
    EpisodeInfo,
    LastKnownState,
    ShowUpdateResult,
    utc_now_iso,
)
from .persistence import ScheduleStore, restore_state
from .repairs import (
    async_create_missing_show_issue,
    async_delete_missing_show_issue,
    async_storage_issue,
)
from .schedule import (
    actionable_episodes,
    confirmed_date_only_progression,
    episode_list_error,
    episode_stamp,
    freshness_expires,
    has_aired,
    has_upcoming_episodes,
    local_date,
    parse_stamp,
    reconcile_episode_cache,
    refresh_period,
    schedule_freshness,
    summarize,
)

_LOGGER = logging.getLogger(__name__)
MAX_CONCURRENT_REQUESTS = 5
AIRING_EVENT_CATCH_UP_WINDOW = timedelta(hours=6)
AIRING_TRIGGER_GRACE = timedelta(minutes=2)
REMINDER_TIMER_GRACE = timedelta(minutes=2)
# Each cached episode and the separate next pointer can be checked again
# for both today's announcement and an airing missed during downtime.
_CATCH_UP_RESERVE = 2 * (MAX_RECENT_EPISODES + MAX_UPCOMING_EPISODES + 1)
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
            # One deadline per library, derived from persisted per-show attempts.
            # A new coordinator must not restart the clock for unchanged shows.
            update_interval=None,
            always_update=False,
        )
        self.poll_interval = timedelta(hours=poll_interval_hours)
        self._cancel_poll: Callable[[], None] | None = None
        self._cancel_freshness: Callable[[], None] | None = None
        self.client = client
        self.shows = shows
        self._entry_id = config_entry.entry_id
        self._entry = config_entry
        self._skip_initial_unchanged = skip_initial_unchanged
        self._states: dict[int, LastKnownState] = {}
        self._store = ScheduleStore(
            hass,
            STORAGE_VERSION,
            f"{STORAGE_KEY_PREFIX}.{config_entry.entry_id}",
            atomic_writes=True,
        )
        self._storage_writes_enabled = True
        self._persisted: dict[int, LastKnownState] = {}
        self._storage_status = "not_loaded"
        self._last_load: str | None = None
        self._last_save: str | None = None
        self._save_requested = False
        self._saving = False
        self._update_queued = False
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
        self._initial_schedule_ready = False
        self._startup_events_ready = True
        self._cancel_started_listener: Callable[[], None] | None = None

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
            stored = await self._store.async_load()
        except Exception as err:
            self._block_writes("read_failed")
            _LOGGER.error("Unable to load TV Show Monitor cache: %s", err)
            self._ensure_day_listener()
            return

        if stored is None or stored == {}:
            stored = {"shows": {}}
        raw_states = stored.get("shows") if isinstance(stored, dict) else None
        if not isinstance(raw_states, dict):
            self._block_writes("invalid_cache")
            self._ensure_day_listener()
            return
        configured = {show.tvmaze_id: show for show in self.shows}
        for key, raw in raw_states.items():
            try:
                if (
                    not isinstance(key, str)
                    or not key.isdecimal()
                    or not isinstance(raw, dict)
                ):
                    raise ValueError("Invalid show record")
                show_id = int(key)
                if show_id <= 0 or str(show_id) != key:
                    raise ValueError("Invalid show key")
                state = restore_state(raw)
            except KeyError, TypeError, ValueError, OverflowError:
                self._block_writes("invalid_cache")
                continue
            if (show := configured.get(show_id)) is None:
                continue
            self._persisted[show_id] = state
            self._states[show_id] = _normalize_delivery_markers(state)
            if state.consecutive_not_found >= MISSING_SHOW_404_THRESHOLD:
                async_create_missing_show_issue(self.hass, self._entry_id, show)
        self._ensure_day_listener()
        if self._storage_writes_enabled:
            self._last_load = utc_now_iso()
            self._storage_status = "loaded"
            if len(raw_states) != len(self._states) or self._states != self._persisted:
                await self._async_save()

    def _block_writes(self, reason: str) -> None:
        if self._storage_writes_enabled:
            _LOGGER.error(
                "Protecting the TV Show Monitor cache until reload (%s)", reason
            )
            self._storage_writes_enabled = False
            self._storage_status = reason
            async_storage_issue(self.hass, self._entry_id, failed=True)

    def persistence_diagnostics(self) -> dict[str, object]:
        """Describe only verified persistence, without raw errors or file paths."""
        return {
            "status": self._storage_status,
            "writes_enabled": self._storage_writes_enabled,
            "last_successful_load": self._last_load,
            "last_successful_save": self._last_save,
            "current_snapshot_saved": self._storage_status in {"loaded", "saved"}
            and self._states == self._persisted,
        }

    def persisted_state(self, show_id: int) -> LastKnownState | None:
        """Return the last state read or written successfully."""
        return self._persisted.get(show_id)

    @callback
    def _handle_homeassistant_started(self, _event: object) -> None:
        """Check the reconciled schedule after automations attach."""
        if self._closed:
            return
        self._cancel_started_listener = None
        self._startup_events_ready = True
        if not self._initial_schedule_ready:
            return
        changed = False
        for show in self.shows:
            changed |= self._check_episode_events(show)
        if changed:
            self._queue_save()
        self._queue_update()

    async def _async_update_data(self) -> dict[int, ShowUpdateResult]:
        """Run an initial or explicit refresh through Core's usual coordinator."""
        async with self._refresh_lock:
            return await self._refresh(scheduled=False)

    async def _refresh(self, *, scheduled: bool) -> dict[int, ShowUpdateResult]:
        """Serialize manual refresh, polling and shutdown around the same cache."""
        if not self._closed:
            try:
                await self._async_refresh_due_shows(scheduled=scheduled)
                if not self._initial_schedule_ready and not self._closed:
                    self._initial_schedule_ready = True
                    for show in self.shows:
                        self._check_episode_events(show)
                await self._async_save()
            finally:
                self._schedule_maintenance()
        return {
            show.tvmaze_id: ShowUpdateResult(
                show, self._states.get(show.tvmaze_id, LastKnownState())
            )
            for show in self.shows
        }

    def _next_poll(self, state: LastKnownState, now: datetime) -> datetime | None:
        attempt = parse_stamp(state.last_update_attempt) or parse_stamp(
            state.last_successful_update
        )
        if attempt is None:
            return None
        return attempt + refresh_period(state, now, self.poll_interval, self.zone)

    @callback
    def _schedule_maintenance(self) -> None:
        """Wake at the first due show and independently at the next freshness boundary."""
        if self._cancel_poll:
            self._cancel_poll()
            self._cancel_poll = None
        if self._cancel_freshness:
            self._cancel_freshness()
            self._cancel_freshness = None
        if self._closed or not self._states:
            return
        now = datetime.now(UTC)
        if self._entry.pref_disable_polling is not True:
            due = min(
                self._next_poll(state, now) or now for state in self._states.values()
            )
            # The floor protects against an overdue deadline after a long refresh.
            self._cancel_poll = async_track_point_in_time(
                self.hass, self._handle_poll, max(due, now + timedelta(seconds=1))
            )
        expires = min(
            (
                when
                for state in self._states.values()
                if (
                    when := freshness_expires(state, now, self.poll_interval, self.zone)
                )
                is not None
                and when > now
            ),
            default=None,
        )
        if expires is not None:
            self._cancel_freshness = async_track_point_in_time(
                self.hass, self._handle_freshness, expires
            )

    async def _handle_poll(self, _scheduled_at: datetime) -> None:
        self._cancel_poll = None
        async with self._refresh_lock:
            if self._closed or self._entry.pref_disable_polling is True:
                return
            data = await self._refresh(scheduled=True)
            if not self._closed:
                self.async_set_updated_data(data)

    @callback
    def _handle_freshness(self, _scheduled_at: datetime) -> None:
        self._cancel_freshness = None
        if self._closed:
            return
        self.async_update_listeners()
        self._schedule_maintenance()

    async def _async_refresh_due_shows(self, *, scheduled: bool) -> None:
        """Track the per-show request tasks so unload can cancel the cycle."""
        semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
        now = datetime.now(UTC)
        skip_cached = self._skip_initial_unchanged
        self._skip_initial_unchanged = False
        try:
            async with asyncio.TaskGroup() as group:
                for show in self.shows:
                    state = self._states.get(show.tvmaze_id, LastKnownState())
                    due = self._next_poll(state, now)
                    if scheduled:
                        if due is not None and due > now:
                            continue
                    elif not self._initial_schedule_ready and (
                        _should_skip_ended_refresh(state, now, self.zone)
                        or (
                            skip_cached
                            and state.has_successful_value
                            and state.last_attempt_successful is not False
                            and not state.episodes_error
                            and (due is None or due > now)
                        )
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
            self.poll_interval,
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
                refreshed_at = datetime.now(UTC)
                async_delete_missing_show_issue(
                    self.hass, self._entry_id, show.tvmaze_id
                )
                list_error = episode_list_error(schedule)
                verified = schedule.episode_list is not None and list_error is None
                if previous.has_successful_value and not (
                    verified
                    and confirmed_date_only_progression(
                        previous.episode, schedule, refreshed_at, self.zone
                    )
                ):
                    change_type = _schedule_change_type(
                        previous.episode, schedule.next_episode, refreshed_at, self.zone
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

                # An airing or midnight callback may have fired while the request
                # was in flight. Preserve its marker from the latest state.
                latest = self._states.get(show.tvmaze_id, previous)
                today_key = _episode_today_key(
                    schedule.next_episode, self.hass.config.time_zone
                )
                airing_key = _episode_airing_key(schedule.next_episode)
                episodes, truncated, unconfirmed = reconcile_episode_cache(
                    latest, schedule, refreshed_at, self.zone, verified=verified
                )
                old_status = latest.last_known_status or latest.show_status
                if old_status not in SHOW_STATUSES:
                    old_status = None
                new_status = (
                    schedule.show_status
                    if schedule.show_status in SHOW_STATUSES
                    else None
                )
                scheduled_ids = latest.scheduled_episode_ids
                if verified:
                    scheduled_ids = (
                        None
                        if truncated or unconfirmed
                        else tuple(episode.episode_id for episode in episodes)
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
                    last_known_status=new_status or old_status,
                    scheduled_episode_ids=scheduled_ids,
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
                    episodes_verified_at=refreshed_at.isoformat()
                    if verified
                    else latest.episodes_verified_at,
                    episodes_error=list_error,
                    episodes_truncated=truncated,
                    unconfirmed_episode_ids=unconfirmed,
                    airings_tracked_from=(
                        latest.airings_tracked_from
                        if latest.has_successful_value
                        else refreshed_at.isoformat()
                    ),
                    delivered_events=_limit_delivery_history(tuple(delivered)),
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
                current = self._states[show.tvmaze_id]
                if (
                    old_status is not None
                    and new_status is not None
                    and old_status != new_status
                ):
                    data = {
                        "tvmaze_show_id": show.tvmaze_id,
                        "show_name": show.canonical_name,
                        "old_status": old_status,
                        "new_status": new_status,
                    }
                    self.hass.bus.async_fire(EVENT_STATUS_CHANGED, data)
                    self._publish_occurrence(SHOW_STATUS_CHANGED, data, refreshed_at)
                if (
                    verified
                    and scheduled_ids is not None
                    and latest.scheduled_episode_ids is not None
                ):
                    known_ids = set(latest.scheduled_episode_ids)
                    additions = [
                        _episode_event_data(show, current, episode)
                        for episode in actionable_episodes(current)
                        if episode.episode_id not in known_ids
                        and not has_aired(episode, refreshed_at, self.zone)
                    ]
                    if additions:
                        self._publish_occurrence(
                            NEW_EPISODES_SCHEDULED,
                            {
                                "tvmaze_show_id": show.tvmaze_id,
                                "show_name": show.canonical_name,
                                "episode_count": len(additions),
                                "episode_preview": [
                                    {
                                        "episode_id": episode["episode_id"],
                                        "episode_code": episode["episode_code"],
                                        "air_date": episode["air_date"],
                                    }
                                    for episode in additions[:3]
                                ],
                                "episodes": additions,
                            },
                            refreshed_at,
                        )
            if self._initial_schedule_ready:
                self._check_episode_events(show)

    def _check_episode_events(self, show: ConfiguredShow) -> bool:
        """Apply the latest evidence to delivery and the outstanding timer."""
        changed = self._fire_episode_today_if_due(show)
        changed |= self._catch_up_episode_airing_if_due(show)
        self._schedule_airing_event(show)
        return changed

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
        if self._initial_schedule_ready:
            for show in self.shows:
                changed |= self._fire_episode_today_if_due(show)
        # days_until is derived from the local date even without an API refresh.
        self.async_update_listeners()
        if changed:
            self._queue_save()

    def _fire_episode_today_if_due(self, show: ConfiguredShow) -> bool:
        """Fire for each scheduled episode on the current HA-local date."""
        state = self._states.get(show.tvmaze_id)
        if state is None:
            return False
        today = dt_util.now().astimezone(self.zone).date()
        changed = False
        for episode in actionable_episodes(state):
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
        tracked_from = parse_stamp(state.airings_tracked_from)
        changed = False
        for episode in actionable_episodes(state):
            airing = episode_stamp(episode)
            if (
                airing is not None
                and now - AIRING_EVENT_CATCH_UP_WINDOW <= airing <= now
                and (tracked_from is None or airing > tracked_from)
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
                for episode in actionable_episodes(state)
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
        def _handle_airing(_scheduled_at: datetime) -> None:
            if self._closed:
                return
            # Core may supply the scheduled instant even when dispatch was delayed.
            fired_at = datetime.now(UTC)
            self._airing_listeners.pop(show.tvmaze_id, None)
            changed = self._fire_due_reminders(show, deadline, fired_at)
            if airing is not None and airing <= fired_at:
                changed |= self._catch_up_episode_airing_if_due(show, fired_at)
            self._queue_update()
            self._schedule_airing_event(show, fired_at)
            if changed:
                self._queue_save()

        self._airing_listeners[show.tvmaze_id] = async_track_point_in_time(
            self.hass, _handle_airing, deadline
        )

    def next_reminder(self, show_id: int, now: datetime) -> dict[str, str | int | bool]:
        """Explain the next automation event using the live timer's eligibility rules."""
        state = self._states.get(show_id)
        if not self._reminder_leads:
            return {"status": "disabled"}
        if state is None or not self._startup_events_ready:
            return {"status": "unavailable"}
        if state.unconfirmed_episode_ids:
            return {"status": "unconfirmed"}
        freshness = schedule_freshness(state, now, self.poll_interval, self.zone)
        if freshness != "fresh":
            return {"status": freshness}
        deadline = min(
            (item for item in self._reminder_deadlines(state, now) if item[0] > now),
            key=lambda item: (item[0], item[1].episode_id),
            default=None,
        )
        if deadline:
            due, episode, lead, _ = deadline
            expires = freshness_expires(state, now, self.poll_interval, self.zone)
            return {
                "status": "scheduled",
                "at": due.isoformat(),
                "episode_id": episode.episode_id,
                "lead_minutes": lead,
                "requires_refresh": expires is not None and due >= expires,
            }
        future = [
            episode
            for episode in actionable_episodes(state)
            if local_date(episode, self.zone) and not has_aired(episode, now, self.zone)
        ]
        if not future:
            return {"status": "not_scheduled"}
        if not any(episode_stamp(episode) for episode in future):
            return {"status": "date_only"}
        return {"status": "leads_passed"}

    def _reminder_deadlines(
        self, state: LastKnownState, now: datetime
    ) -> Iterator[tuple[datetime, EpisodeInfo, int, str]]:
        """Yield reminders based on verified absolute timestamps only."""
        if (
            not self._reminder_leads
            or not self._startup_events_ready
            or schedule_freshness(state, now, self.poll_interval, self.zone) != "fresh"
        ):
            return
        delivered = set(state.delivered_events)
        for episode in actionable_episodes(state):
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
        sent = []
        for due, episode, lead, key in self._reminder_deadlines(state, now):
            if max(deadline, now - REMINDER_TIMER_GRACE) <= due <= now:
                self.hass.bus.async_fire(
                    EVENT_EPISODE_REMINDER,
                    {**_episode_event_data(show, state, episode), "lead_minutes": lead},
                )
                sent.append(key)
        if not sent:
            return False
        self._states[show.tvmaze_id] = replace(
            state,
            delivered_events=_limit_delivery_history((*state.delivered_events, *sent)),
        )
        return True

    def _emit_episode_event(
        self,
        show: ConfiguredShow,
        state: LastKnownState,
        episode: EpisodeInfo,
        key: str,
        event_type: str,
    ) -> bool:
        """Deduplicate by episode and time once automations have attached."""
        if not self._startup_events_ready:
            return False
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
        data = _episode_event_data(show, state, episode)
        self.hass.bus.async_fire(event_type, data)
        if event_type == EVENT_EPISODE_AIRING:
            # Keep the older bus event's catch-up policy. The native trigger
            # represents the start itself and tolerates a short dispatch delay.
            now = datetime.now(UTC)
            stamp = episode_stamp(episode)
            prefix = f"{EVENT_EPISODE_AIRING}:{episode.episode_id}:"
            if (
                stamp is not None
                and stamp <= now <= stamp + AIRING_TRIGGER_GRACE
                and not any(
                    delivered.startswith(prefix)
                    for delivered in current.delivered_events
                )
            ):
                self._publish_occurrence(EPISODE_STARTS_AIRING, data, stamp)
        current = replace(
            current,
            delivered_events=_limit_delivery_history(
                (*current.delivered_events, delivery_key)
            ),
        )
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

    @callback
    def _publish_occurrence(
        self, kind: str, data: dict[str, object], occurred_at: datetime
    ) -> None:
        """Publish one occurrence to the native trigger and shared event entity."""
        if (
            self._closed
            or not self._startup_events_ready
            or self._entry.state is not ConfigEntryState.LOADED
        ):
            return
        async_dispatcher_send(
            self.hass,
            SIGNAL_OCCURRENCE,
            self._entry_id,
            kind,
            {**data, "occurred_at": occurred_at.isoformat()},
        )

    async def _async_fire_episode_airing(self, show: ConfiguredShow, key: str) -> None:
        """Deliver an exact airing for an episode still in the schedule."""
        state = self._states.get(show.tvmaze_id)
        if state is None:
            return
        for episode in actionable_episodes(state):
            if _episode_airing_key(episode) == key and self._emit_episode_event(
                show, state, episode, key, EVENT_EPISODE_AIRING
            ):
                await self._async_save()
                break

    @callback
    def _queue_update(self) -> None:
        """Batch UI invalidation while delivering every individual event."""
        if not self._update_queued:
            self._update_queued = True
            self.hass.loop.call_soon(self._publish_boundaries)

    @callback
    def _publish_boundaries(self) -> None:
        self._update_queued = False
        if not self._closed:
            self.async_update_listeners()

    @callback
    def _queue_save(self) -> None:
        """Combine same-turn changes and retain edits made during a write."""
        if self._closed or not self._storage_writes_enabled:
            return
        self._save_requested = True
        if not self._saving:
            self._saving = True
            self.hass.async_create_task(self._drain_saves())

    async def _drain_saves(self) -> None:
        try:
            await asyncio.sleep(0)
            while self._save_requested and not self._closed:
                self._save_requested = False
                await self._async_save()
        finally:
            self._saving = False

    async def async_shutdown(self) -> None:
        """Cancel integration-owned time listeners."""
        if self._closed:
            return
        self._closed = True
        self._schedule_maintenance()
        await super().async_shutdown()
        for task in self._show_refresh_tasks:
            task.cancel()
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
        async with self._save_lock:
            if self._closed and not flush:
                return
            # States are immutable. Compare this exact snapshot with later
            # in-memory values even if a reminder fires during storage I/O.
            snapshot = self._states.copy()
            if (
                not flush
                and self._storage_status == "saved"
                and snapshot == self._persisted
            ):
                return
            try:
                await self._store.async_save(
                    {
                        "shows": {
                            str(key): value.as_dict() for key, value in snapshot.items()
                        }
                    }
                )
            except Exception as err:
                self._storage_status = "write_failed"
                async_storage_issue(self.hass, self._entry_id, failed=True)
                _LOGGER.error("Unable to persist TV Show Monitor state: %s", err)
            else:
                self._persisted = snapshot
                self._last_save = utc_now_iso()
                self._storage_status = "saved"
                async_storage_issue(self.hass, self._entry_id, failed=False)


def _should_skip_ended_refresh(
    state: LastKnownState, now: datetime, zone: ZoneInfo = UTC_ZONE
) -> bool:
    """Poll ended shows without upcoming episodes only once every 30 days."""
    if (
        state.show_status != "Ended"
        or state.episode is not None
        or state.episodes_error
        or state.last_attempt_successful is False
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
    if old.air_date != new.air_date or episode_stamp(old) != episode_stamp(new):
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

    old_stamp, new_stamp = episode_stamp(old), episode_stamp(new)
    if old_stamp is not None and new_stamp is not None:
        return new_stamp > old_stamp
    return new.air_date > old.air_date


def _episode_today_key(episode: EpisodeInfo | None, local_time_zone: str) -> str | None:
    if episode is None:
        return None
    return f"{episode.episode_id}:{_episode_local_air_date(episode, local_time_zone)}"


def _episode_local_air_date(episode: EpisodeInfo, local_time_zone: str) -> str:
    day = local_date(episode, ZoneInfo(local_time_zone))
    return day.isoformat() if day is not None else episode.air_date


def _episode_airing_key(episode: EpisodeInfo | None) -> str | None:
    if episode is None or (stamp := episode_stamp(episode)) is None:
        return None
    return f"{episode.episode_id}:{stamp.isoformat()}"


def _normalize_delivery_markers(state: LastKnownState) -> LastKnownState:
    """Recognize pre-upgrade Z and offset markers during catch-up and retries."""

    def normalize(key: str) -> str:
        episode_id, _, raw = key.partition(":")
        stamp = parse_stamp(raw)
        return f"{episode_id}:{stamp.isoformat()}" if stamp is not None else key

    prefix = f"{EVENT_EPISODE_AIRING}:"
    delivered = tuple(
        prefix + normalize(key.removeprefix(prefix)) if key.startswith(prefix) else key
        for key in state.delivered_events
    )
    legacy = state.episode_airing_fired_key
    return replace(
        state,
        delivered_events=delivered,
        episode_airing_fired_key=normalize(legacy) if legacy else None,
    )


def _limit_delivery_history(keys: tuple[str, ...]) -> tuple[str, ...]:
    """Keep replay protection when a season has many reminder timings."""
    if len(keys) <= MAX_EVENT_KEYS:
        return keys
    # Missed reminder deadlines are never replayed on startup. Reclaim old
    # reminder slots before evicting events that Core may still catch up.
    prefix = f"{EVENT_EPISODE_REMINDER}:"
    reminders = [key for key in keys if key.startswith(prefix)]
    limit = MAX_EVENT_KEYS - _CATCH_UP_RESERVE
    if len(reminders) > limit:
        expired = set(reminders[: len(reminders) - limit])
        keys = tuple(key for key in keys if key not in expired)
    return keys[-MAX_EVENT_KEYS:]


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
