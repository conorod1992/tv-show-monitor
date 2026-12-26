"""Time and cache rules shared by schedule consumers."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .const import (
    ENDED_RECHECK_DAYS,
    MAX_RECENT_EPISODES,
    MAX_UPCOMING_EPISODES,
    MISSING_SHOW_404_THRESHOLD,
    RECENT_DAYS,
    EpisodeInfo,
    LastKnownState,
    ShowScheduleInfo,
    ShowUpdateResult,
)


def parse_stamp(value: str | None) -> datetime | None:
    """Parse an absolute time without guessing a timezone."""
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            return None
        utc = stamp.astimezone(UTC)
        # Leave room for local offsets, lead times and calendar end boundaries.
        return utc if 1 < utc.year < 9999 else None
    except ValueError, OverflowError:
        return None


def validate_airing(air_date: str, air_time: str | None, air_stamp: str | None) -> None:
    """Validate published dates and instants from TVmaze and saved snapshots."""
    day = date.fromisoformat(air_date)
    if not 1 < day.year < 9999 or day.isoformat() != air_date:
        raise ValueError("Invalid episode date")
    if air_time:
        time.fromisoformat(air_time)
    if air_stamp and parse_stamp(air_stamp) is None:
        raise ValueError("Invalid episode timestamp")


def episode_stamp(episode: EpisodeInfo) -> datetime | None:
    """TVmaze can supply a placeholder airstamp without an announced airtime."""
    if not episode.air_time:
        return None
    try:
        time.fromisoformat(episode.air_time)
    except ValueError:
        return None
    return parse_stamp(episode.air_stamp)


def local_date(episode: EpisodeInfo, zone: ZoneInfo) -> date | None:
    """Prefer the HA-local date and fall back to the published date."""
    if (stamp := episode_stamp(episode)) is not None:
        return stamp.astimezone(zone).date()
    try:
        return date.fromisoformat(episode.air_date)
    except ValueError:
        return None


def has_aired(episode: EpisodeInfo, now: datetime, zone: ZoneInfo) -> bool:
    """Date-only episodes remain scheduled for the entire local day."""
    if (stamp := episode_stamp(episode)) is not None:
        return stamp <= now
    day = local_date(episode, zone)
    return day is not None and day < now.astimezone(zone).date()


def episode_order(episode: EpisodeInfo, zone: ZoneInfo) -> tuple[date, datetime, int]:
    """Sort simultaneous releases by stable ID and date-only entries last."""
    return (
        local_date(episode, zone) or date.max,
        episode_stamp(episode) or datetime.max.replace(tzinfo=UTC),
        episode.episode_id,
    )


def cached_episodes(state: LastKnownState) -> tuple[EpisodeInfo, ...]:
    """Include embedded pointers for upgrades and partial refreshes."""
    episodes = {episode.episode_id: episode for episode in state.episodes}
    for episode in (state.previous_episode, state.episode):
        if episode is not None:
            episodes.setdefault(episode.episode_id, episode)
    return tuple(episodes.values())


def actionable_episodes(state: LastKnownState) -> tuple[EpisodeInfo, ...]:
    """Return episodes eligible for events or an automation-facing timestamp."""
    if (
        not state.has_successful_value
        or state.consecutive_not_found >= MISSING_SHOW_404_THRESHOLD
    ):
        return ()
    # A previous pointer alone is useful for display. It becomes eligible for
    # catch-up only when the episode was already tracked or is in the list.
    episodes = {episode.episode_id: episode for episode in state.episodes}
    if state.episode is not None:
        episodes[state.episode.episode_id] = state.episode
    unconfirmed = set(state.unconfirmed_episode_ids)
    return tuple(
        episode
        for episode_id, episode in episodes.items()
        if episode_id not in unconfirmed
    )


def bounded_episodes(
    episodes: tuple[EpisodeInfo, ...], now: datetime, zone: ZoneInfo
) -> tuple[tuple[EpisodeInfo, ...], bool]:
    """Keep the nearest upcoming episodes and latest recent local dates."""
    oldest = now.astimezone(zone).date() - timedelta(days=RECENT_DAYS - 1)
    upcoming = []
    recent = []
    relevant = (
        episode
        for episode in episodes
        if (day := local_date(episode, zone)) is not None and day >= oldest
    )
    for episode in sorted(relevant, key=lambda episode: episode_order(episode, zone)):
        if has_aired(episode, now, zone):
            recent.append(episode)
        else:
            upcoming.append(episode)
    return (
        (*recent[-MAX_RECENT_EPISODES:], *upcoming[:MAX_UPCOMING_EPISODES]),
        len(upcoming) > MAX_UPCOMING_EPISODES or len(recent) > MAX_RECENT_EPISODES,
    )


def confirmed_date_only_progression(
    old: EpisodeInfo | None, schedule: ShowScheduleInfo, now: datetime, zone: ZoneInfo
) -> bool:
    """A verified previous pointer can advance without an exact airing time."""
    previous = schedule.previous_episode
    return (
        old is not None
        and previous is not None
        and old.episode_id == previous.episode_id
        and old.air_date == previous.air_date == now.astimezone(zone).date().isoformat()
        and episode_stamp(old) is None
        and episode_stamp(previous) is None
        and (
            schedule.next_episode is None
            or schedule.next_episode.episode_id != old.episode_id
        )
    )


def reconcile_episode_cache(
    state: LastKnownState,
    schedule: ShowScheduleInfo,
    now: datetime,
    zone: ZoneInfo,
    *,
    verified: bool,
) -> tuple[tuple[EpisodeInfo, ...], bool, tuple[int, ...]]:
    """Keep useful cached dates while honoring direct evidence about pointers."""
    if verified and schedule.episode_list is not None:
        episodes = {episode.episode_id: episode for episode in schedule.episode_list}
    else:
        episodes = {episode.episode_id: episode for episode in state.episodes}
        if state.episode is not None:
            episodes[state.episode.episode_id] = state.episode

    next_episode, previous = schedule.next_episode, schedule.previous_episode
    # A complete list plus a positive next pointer can revalidate retained
    # episodes. A fresh empty next pointer still contradicts its former head.
    unconfirmed = (
        set() if verified and next_episode else set(state.unconfirmed_episode_ids)
    )
    if next_episode is not None:
        episodes[next_episode.episode_id] = next_episode
        unconfirmed.discard(next_episode.episode_id)
    elif (
        state.episode is not None
        and not has_aired(state.episode, now, zone)
        and not (
            verified
            and confirmed_date_only_progression(state.episode, schedule, now, zone)
        )
    ):
        unconfirmed.add(state.episode.episode_id)

    # Preserve ordinary progression, even when only the previous pointer
    # confirms an airing. Keep unrelated imported history on the display path.
    if (
        previous is not None
        and previous.episode_id in episodes
        and has_aired(previous, now, zone)
    ):
        episodes[previous.episode_id] = previous
        unconfirmed.discard(previous.episode_id)

    bounded, truncated = bounded_episodes(tuple(episodes.values()), now, zone)
    return (
        bounded,
        truncated or (not verified and state.episodes_truncated),
        tuple(
            episode.episode_id
            for episode in bounded
            if episode.episode_id in unconfirmed
        ),
    )


def episode_list_error(schedule: ShowScheduleInfo) -> str | None:
    """Detect partial responses or conflicting TVmaze cache generations."""
    if schedule.episode_list is None:
        return schedule.episode_list_error
    by_id = {episode.episode_id: episode for episode in schedule.episode_list}
    for pointer in (schedule.previous_episode, schedule.next_episode):
        if pointer is None:
            continue
        entry = by_id.get(pointer.episode_id)
        if (
            entry is None
            or entry.air_date != pointer.air_date
            or parse_stamp(entry.air_stamp) != parse_stamp(pointer.air_stamp)
            or episode_stamp(entry) != episode_stamp(pointer)
        ):
            return "TVmaze episode list and show schedule disagree"
    return None


def refresh_period(
    state: LastKnownState, now: datetime, poll_interval: timedelta, zone: ZoneInfo
) -> timedelta:
    """Recheck dormant series independently of the active series' cadence."""
    if (
        state.show_status == "Ended"
        and state.episode is None
        and not state.episodes_error
        and state.last_attempt_successful is not False
        and not has_upcoming_episodes(state, now, zone)
    ):
        return timedelta(days=ENDED_RECHECK_DAYS)
    return poll_interval


def freshness_expires(
    state: LastKnownState, now: datetime, poll_interval: timedelta, zone: ZoneInfo
) -> datetime | None:
    """The instant a previously verified schedule becomes outdated."""
    if (verified := parse_stamp(state.episodes_verified_at)) is None:
        return None
    return (
        verified + refresh_period(state, now, poll_interval, zone) + timedelta(hours=1)
    )


def schedule_freshness(
    state: LastKnownState, now: datetime, poll_interval: timedelta, zone: ZoneInfo
) -> str:
    """Classify failed, outdated, unverified and verified data consistently."""
    if state.consecutive_not_found >= MISSING_SHOW_404_THRESHOLD:
        return "unavailable"
    if (
        state.last_attempt_successful is False
        or state.episodes_error
        or state.unconfirmed_episode_ids
    ):
        return "stale" if state.has_successful_value else "unavailable"
    expires = freshness_expires(state, now, poll_interval, zone)
    if expires is None:
        return "unverified"
    return "stale" if now >= expires else "fresh"


def has_upcoming_episodes(state: LastKnownState, now: datetime, zone: ZoneInfo) -> bool:
    """Include specials even when TVmaze has no embedded next pointer."""
    return any(
        local_date(episode, zone) is not None and not has_aired(episode, now, zone)
        for episode in cached_episodes(state)
    )


def awaiting_schedule(state: LastKnownState, now: datetime, zone: ZoneInfo) -> bool:
    """Identify running shows with a verified schedule and no upcoming date."""
    return (
        state.episodes_verified_at is not None
        and state.show_status == "Running"
        and not has_upcoming_episodes(state, now, zone)
    )


def summarize(
    results: Iterable[ShowUpdateResult],
    now: datetime,
    zone: ZoneInfo,
    poll_interval: timedelta,
) -> dict[str, datetime | str | int | None]:
    """Count known episodes without duplicating linked and listed episodes."""
    today = now.astimezone(zone).date()
    week_end = today + timedelta(days=7)
    recent_start = today - timedelta(days=RECENT_DAYS - 1)
    counts = dict.fromkeys(
        (
            "episodes_today",
            "episodes_week",
            "episodes_recent",
            "shows_followed",
            "shows_awaiting",
            "shows_stale",
        ),
        0,
    )
    next_airing: tuple[datetime, int, int, str] | None = None
    available = False
    for show, state in ((result.show, result.state) for result in results):
        counts["shows_followed"] += 1
        freshness = schedule_freshness(state, now, poll_interval, zone)
        if freshness != "fresh":
            counts["shows_stale"] += 1
        if not state.has_successful_value or freshness == "unavailable":
            continue
        available = True
        if freshness == "fresh" and awaiting_schedule(state, now, zone):
            counts["shows_awaiting"] += 1
        for episode in cached_episodes(state):
            day = local_date(episode, zone)
            if day is None:
                continue
            if day == today:
                counts["episodes_today"] += 1
            if today <= day < week_end:
                counts["episodes_week"] += 1
            if recent_start <= day <= today and has_aired(episode, now, zone):
                counts["episodes_recent"] += 1
        for episode in actionable_episodes(state):
            if (stamp := episode_stamp(episode)) is not None and stamp > now:
                candidate = (
                    stamp,
                    show.tvmaze_id,
                    episode.episode_id,
                    show.canonical_name,
                )
                if next_airing is None or candidate < next_airing:
                    next_airing = candidate
    values: dict[str, datetime | str | int | None] = dict(counts)
    if not available and counts["shows_followed"]:
        for metric in ("episodes_today", "episodes_week", "episodes_recent"):
            values[metric] = None
    values["next_airing"] = next_airing[0] if next_airing else None
    values["next_show"] = next_airing[3] if next_airing else None
    return values
