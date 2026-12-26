"""Constants and typed models for TV Show Monitor."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime
from typing import Any

DOMAIN = "tv_show_monitor"
NAME = "TV Show Monitor"
VERSION = "1.8.0"
API_BASE_URL = "https://api.tvmaze.com"
USER_AGENT = "TV-Show-Monitor/HomeAssistant"
DEFAULT_POLL_INTERVAL_HOURS = 24
MIN_POLL_INTERVAL_HOURS = 24
MAX_POLL_INTERVAL_HOURS = 24 * 31
MAX_SHOWS = 50
MISSING_SHOW_404_THRESHOLD = 3
ENDED_RECHECK_DAYS = 30
CONF_SHOWS = "shows"
CONF_SHOW_NAMES = "show_names"
CONF_POLL_INTERVAL = "poll_interval_hours"
CONF_CALENDARS = "calendar_shows"
PLATFORMS = ["sensor", "event", "calendar"]
STORAGE_VERSION = 1
STORAGE_KEY_PREFIX = f"{DOMAIN}.state"
NO_NEXT_EPISODE = "No next episode found"
EVENT_SCHEDULE_CHANGED = f"{DOMAIN}_schedule_changed"
EVENT_EPISODE_TODAY = f"{DOMAIN}_episode_today"
EVENT_EPISODE_AIRING = f"{DOMAIN}_episode_airing"
EVENT_STATUS_CHANGED = f"{DOMAIN}_status_changed"
EVENT_EPISODE_REMINDER = f"{DOMAIN}_episode_reminder"
SIGNAL_OCCURRENCE = f"{DOMAIN}_occurrence"
EPISODE_STARTS_AIRING = "episode_starts_airing"
NEW_EPISODES_SCHEDULED = "new_episodes_scheduled"
SHOW_STATUS_CHANGED = "show_status_changed"
OCCURRENCE_TYPES = (EPISODE_STARTS_AIRING, NEW_EPISODES_SCHEDULED, SHOW_STATUS_CHANGED)
SHOW_STATUS_OPTIONS = {
    "in_development": "In Development",
    "running": "Running",
    "to_be_determined": "To Be Determined",
    "ended": "Ended",
}
SHOW_STATUSES = frozenset(SHOW_STATUS_OPTIONS.values())
SHOW_DEVICE_MODEL = "TV Show"
CONF_REMINDER_LEADS = "reminder_leads"
REMINDER_LEADS = {
    "5": "5 minutes",
    "15": "15 minutes",
    "30": "30 minutes",
    "60": "1 hour",
    "120": "2 hours",
    "360": "6 hours",
    "1440": "1 day",
    "2880": "2 days",
    "10080": "1 week",
}
AGGREGATE_ID_PREFIX = f"{DOMAIN}_schedule_"
RECENT_DAYS = 7
MAX_UPCOMING_EPISODES = 128
MAX_RECENT_EPISODES = 64
MAX_EVENT_KEYS = 768


@dataclass(frozen=True, slots=True)
class ConfiguredShow:
    """A TVmaze show selected by the user."""

    tvmaze_id: int
    canonical_name: str
    entered_name: str
    show_url: str | None = None
    premiered: str | None = None
    network: str | None = None
    country: str | None = None

    @property
    def label(self) -> str:
        """Identify an edition even for legacy records or identical titles."""
        parts = (
            self.premiered[:4] if self.premiered else None,
            self.network,
            self.country,
        )
        details = ", ".join(part for part in parts if part)
        suffix = f" ({details})" if details else ""
        return f"{self.canonical_name}{suffix} · TVmaze #{self.tvmaze_id}"

    def as_dict(self) -> dict[str, Any]:
        """Return a serialisable representation."""
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> ConfiguredShow:
        """Create a configured show from stored config-entry data."""
        return cls(
            tvmaze_id=int(value["tvmaze_id"]),
            canonical_name=str(value["canonical_name"]),
            entered_name=str(value["entered_name"]),
            show_url=str(value["show_url"]) if value.get("show_url") else None,
            premiered=_optional_str(value.get("premiered")),
            network=_optional_str(value.get("network")),
            country=_optional_str(value.get("country")),
        )


@dataclass(frozen=True, slots=True)
class EpisodeInfo:
    """A scheduled TVmaze episode."""

    episode_id: int
    name: str
    season: int | None
    number: int | None
    episode_type: str | None
    air_date: str
    air_time: str | None
    air_stamp: str | None
    runtime: int | None
    url: str | None

    def as_dict(self) -> dict[str, Any]:
        """Return a serialisable representation."""
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> EpisodeInfo:
        """Create episode information from storage."""
        return cls(
            episode_id=int(value["episode_id"]),
            name=str(value["name"]),
            season=_optional_int(value.get("season")),
            number=_optional_int(value.get("number")),
            episode_type=_optional_str(value.get("episode_type")),
            air_date=str(value["air_date"]),
            air_time=_optional_str(value.get("air_time")),
            air_stamp=_optional_str(value.get("air_stamp")),
            runtime=_optional_int(value.get("runtime")),
            url=_optional_str(value.get("url")),
        )


@dataclass(frozen=True, slots=True)
class ShowScheduleInfo:
    """Current TVmaze schedule information for a show."""

    show_status: str | None
    next_episode: EpisodeInfo | None
    previous_episode: EpisodeInfo | None
    show_image_url: str | None = None
    ended_date: str | None = None
    network_name: str | None = None
    web_channel_name: str | None = None
    schedule_days: tuple[str, ...] = ()
    schedule_time: str | None = None
    episode_list: tuple[EpisodeInfo, ...] | None = None
    episode_list_error: str | None = None
    summary: str | None = None


@dataclass(frozen=True, slots=True)
class LastKnownState:
    """Persisted last-known state and latest refresh diagnostics."""

    has_successful_value: bool = False
    episode: EpisodeInfo | None = None
    last_successful_update: str | None = None
    last_update_attempt: str | None = None
    last_attempt_successful: bool | None = None
    last_error: str | None = None
    show_status: str | None = None
    previous_episode: EpisodeInfo | None = None
    show_image_url: str | None = None
    consecutive_not_found: int = 0
    ended_date: str | None = None
    network_name: str | None = None
    web_channel_name: str | None = None
    schedule_days: tuple[str, ...] = ()
    schedule_time: str | None = None
    episode_today_fired_key: str | None = None
    episode_airing_fired_key: str | None = None
    episodes: tuple[EpisodeInfo, ...] = ()
    episodes_verified_at: str | None = None
    episodes_error: str | None = None
    episodes_truncated: bool = False
    delivered_events: tuple[str, ...] = ()
    summary: str | None = None
    unconfirmed_episode_ids: tuple[int, ...] = ()
    airings_tracked_from: str | None = None
    last_known_status: str | None = None
    scheduled_episode_ids: tuple[int, ...] | None = None

    def as_dict(self) -> dict[str, Any]:
        """Return a serialisable representation."""
        value = {field.name: getattr(self, field.name) for field in fields(self)}
        value["episode"] = self.episode.as_dict() if self.episode else None
        value["previous_episode"] = (
            self.previous_episode.as_dict() if self.previous_episode else None
        )
        value["schedule_days"] = list(self.schedule_days)
        value["episodes"] = [episode.as_dict() for episode in self.episodes]
        value["delivered_events"] = list(self.delivered_events)
        value["unconfirmed_episode_ids"] = list(self.unconfirmed_episode_ids)
        if self.scheduled_episode_ids is not None:
            value["scheduled_episode_ids"] = list(self.scheduled_episode_ids)
        return value

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> LastKnownState:
        """Create state from storage."""
        episode = value.get("episode")
        previous_episode = value.get("previous_episode")
        consecutive_not_found = value.get("consecutive_not_found", 0)
        schedule_days = value.get("schedule_days", [])
        scheduled_ids = value.get("scheduled_episode_ids")
        if not isinstance(schedule_days, list) or not all(
            isinstance(day, str) for day in schedule_days
        ):
            schedule_days = []
        return cls(
            has_successful_value=bool(value.get("has_successful_value", False)),
            episode=EpisodeInfo.from_dict(episode)
            if isinstance(episode, dict)
            else None,
            last_successful_update=_optional_str(value.get("last_successful_update")),
            last_update_attempt=_optional_str(value.get("last_update_attempt")),
            last_attempt_successful=value.get("last_attempt_successful"),
            last_error=_optional_str(value.get("last_error")),
            show_status=_optional_str(value.get("show_status")),
            previous_episode=EpisodeInfo.from_dict(previous_episode)
            if isinstance(previous_episode, dict)
            else None,
            show_image_url=_optional_str(value.get("show_image_url")),
            consecutive_not_found=max(0, int(consecutive_not_found)),
            ended_date=_optional_str(value.get("ended_date")),
            network_name=_optional_str(value.get("network_name")),
            web_channel_name=_optional_str(value.get("web_channel_name")),
            schedule_days=tuple(schedule_days),
            schedule_time=_optional_str(value.get("schedule_time")),
            episode_today_fired_key=_optional_str(value.get("episode_today_fired_key")),
            episode_airing_fired_key=_optional_str(
                value.get("episode_airing_fired_key")
            ),
            episodes=_stored_episodes(value.get("episodes")),
            episodes_verified_at=_optional_str(value.get("episodes_verified_at")),
            episodes_error=_optional_str(value.get("episodes_error")),
            episodes_truncated=value.get("episodes_truncated") is True,
            delivered_events=tuple(
                key
                for key in _bounded_list(value.get("delivered_events"), MAX_EVENT_KEYS)
                if isinstance(key, str)
            ),
            summary=_optional_str(value.get("summary")),
            unconfirmed_episode_ids=tuple(
                episode_id
                for episode_id in _bounded_list(
                    value.get("unconfirmed_episode_ids"),
                    MAX_UPCOMING_EPISODES + MAX_RECENT_EPISODES,
                )
                if type(episode_id) is int and episode_id > 0
            ),
            airings_tracked_from=_optional_str(value.get("airings_tracked_from")),
            last_known_status=_optional_str(value.get("last_known_status")),
            scheduled_episode_ids=(
                tuple(scheduled_ids)
                if isinstance(scheduled_ids, list)
                and len(scheduled_ids) <= MAX_UPCOMING_EPISODES + MAX_RECENT_EPISODES
                and all(type(item) is int and item > 0 for item in scheduled_ids)
                else None
            ),
        )


@dataclass(frozen=True, slots=True)
class ShowUpdateResult:
    """The complete entity-facing result for one show."""

    show: ConfiguredShow
    state: LastKnownState


def utc_now_iso() -> str:
    """Return an ISO timestamp in UTC for persistent diagnostics."""
    return datetime.now(UTC).isoformat()


def _bounded_list(value: Any, limit: int) -> list[Any]:
    return value[:limit] if isinstance(value, list) else []


def _stored_episodes(value: Any) -> tuple[EpisodeInfo, ...]:
    episodes = []
    for raw_episode in _bounded_list(
        value, MAX_UPCOMING_EPISODES + MAX_RECENT_EPISODES
    ):
        if isinstance(raw_episode, dict):
            try:
                episodes.append(EpisodeInfo.from_dict(raw_episode))
            except KeyError, TypeError, ValueError:
                continue
    return tuple(episodes)


def _optional_int(value: Any) -> int | None:
    return int(value) if value is not None else None


def _optional_str(value: Any) -> str | None:
    return str(value) if value is not None else None


def calendar_ids(options: Mapping[str, Any]) -> set[int]:
    """Fail closed for unknown or malformed selections."""
    selected = options.get(CONF_CALENDARS)
    if not isinstance(selected, list) or not all(
        isinstance(value, str) and value.isdecimal() and len(value) <= 16
        for value in selected
    ):
        return set()
    return {
        int(value) for value in selected if str(int(value)) == value and int(value) > 0
    }


def retained_calendars(
    options: Mapping[str, Any], shows: tuple[ConfiguredShow, ...]
) -> list[str]:
    """Do not transfer calendar selection to a new TVmaze identity."""
    selected = calendar_ids(options)
    return [str(show.tvmaze_id) for show in shows if show.tvmaze_id in selected]
