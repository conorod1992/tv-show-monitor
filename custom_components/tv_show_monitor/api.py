"""Asynchronous TVmaze API client."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import date, time
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any

from aiohttp import ClientError, ClientResponse, ClientSession

from .const import (
    API_BASE_URL,
    USER_AGENT,
    ConfiguredShow,
    EpisodeInfo,
    ShowScheduleInfo,
)
from .pacing import RequestPacer
from .schedule import parse_stamp

_LOGGER = logging.getLogger(__name__)
REQUEST_TIMEOUT = 15
MAX_RETRIES = 1
MAX_RETRY_AFTER = 30.0
RETRY_DELAY = 1.0
RETRYABLE_STATUSES = {500, 502, 503, 504}
MAX_SEARCH_CANDIDATES = 10


class TVMazeError(Exception):
    """Base error for TVmaze communication and response validation."""


class TVMazeNotFoundError(TVMazeError):
    """A show or API resource was not found."""


class TVMazeRateLimitError(TVMazeError):
    """TVmaze continued rate-limiting after retry."""


class TVMazeResponseError(TVMazeError):
    """TVmaze returned malformed or unexpected data."""


@dataclass(frozen=True, slots=True)
class ShowSearchCandidate:
    """A TVmaze search result with enough metadata for user disambiguation."""

    tvmaze_id: int
    name: str
    url: str | None
    premiered: str | None
    status: str | None
    network: str | None
    country: str | None

    def as_configured_show(self, entered_name: str) -> ConfiguredShow:
        """Convert this candidate into persistent configuration."""
        return ConfiguredShow(self.tvmaze_id, self.name, entered_name, self.url)

    @property
    def label(self) -> str:
        """Return a compact human-readable candidate label."""
        details: list[str] = []
        if self.premiered:
            details.append(self.premiered[:4])
        if self.country:
            details.append(self.country)
        if self.network:
            details.append(self.network)
        if self.status:
            details.append(self.status)
        return f"{self.name} — {' · '.join(details)}" if details else self.name


class TVMazeClient:
    """Small typed client using Home Assistant's shared aiohttp session."""

    def __init__(
        self, session: ClientSession, pacer: RequestPacer | None = None
    ) -> None:
        self._session = session
        self._pacer = pacer

    async def _async_wait_for_request_slot(self) -> None:
        if self._pacer is not None:
            await self._pacer.async_wait()

    async def async_search_shows(self, query: str) -> list[ShowSearchCandidate]:
        """Return ranked TVmaze search candidates for a title."""
        payload = await self._async_get("/search/shows", params={"q": query})
        if not isinstance(payload, list):
            raise TVMazeResponseError("Unexpected title-search response")

        candidates: list[ShowSearchCandidate] = []
        for item in payload[:MAX_SEARCH_CANDIDATES]:
            if not isinstance(item, dict) or not isinstance(item.get("show"), dict):
                continue
            show = item["show"]
            show_id = show.get("id")
            name = show.get("name")
            if (
                type(show_id) is not int
                or show_id <= 0
                or not isinstance(name, str)
                or not name.strip()
            ):
                continue
            url = show.get("url")
            if url is not None and not isinstance(url, str):
                url = None
            candidates.append(
                ShowSearchCandidate(
                    tvmaze_id=show_id,
                    name=name.strip(),
                    url=url,
                    premiered=_optional_str_loose(show.get("premiered")),
                    status=_optional_str_loose(show.get("status")),
                    network=_show_network_name(show),
                    country=_show_country_name(show),
                )
            )
        return candidates

    async def async_search_show(self, query: str) -> ConfiguredShow | None:
        """Resolve a title to TVmaze's highest-ranked search result."""
        candidates = await self.async_search_shows(query)
        return candidates[0].as_configured_show(query) if candidates else None

    async def async_get_show_schedule(self, tvmaze_id: int) -> ShowScheduleInfo:
        """Return show lifecycle, outlet, artwork and episode schedule information."""
        payload = await self._async_get(
            f"/shows/{tvmaze_id}",
            params={"embed[]": ["nextepisode", "previousepisode"]},
        )
        if not isinstance(payload, dict):
            raise TVMazeResponseError("Unexpected show response")
        if (
            type(payload.get("id")) is not int
            or payload["id"] != tvmaze_id
            or not isinstance(payload.get("name"), str)
        ):
            raise TVMazeResponseError("Show response is missing required data")

        embedded = payload.get("_embedded")
        if embedded is None:
            embedded = {}
        if not isinstance(embedded, dict):
            raise TVMazeResponseError("Invalid embedded episode data")
        links = payload.get("_links")
        if isinstance(links, dict) and any(
            links.get(key) and embedded.get(key) is None
            for key in ("nextepisode", "previousepisode")
        ):
            raise TVMazeResponseError("Show response omitted linked episode data")

        schedule_days, schedule_time = _show_schedule(payload)
        return ShowScheduleInfo(
            show_status=_optional_str_loose(payload.get("status")),
            next_episode=_parse_episode(embedded.get("nextepisode")),
            previous_episode=_parse_episode(embedded.get("previousepisode")),
            show_image_url=_show_image_url(payload),
            ended_date=_optional_str_loose(payload.get("ended")),
            network_name=_show_channel_name(payload, "network"),
            web_channel_name=_show_channel_name(payload, "webChannel"),
            schedule_days=schedule_days,
            schedule_time=schedule_time,
            summary=_plain_summary(payload.get("summary")),
        )

    async def async_get_next_episode(self, tvmaze_id: int) -> EpisodeInfo | None:
        """Return the next episode, retained for callers that only need that value."""
        return (await self.async_get_show_schedule(tvmaze_id)).next_episode

    async def _async_get_episode_list(self, tvmaze_id: int) -> tuple[EpisodeInfo, ...]:
        """Return the dated episodes, including specials, from a complete response."""
        payload = await self._async_get(
            f"/shows/{tvmaze_id}/episodes", params={"specials": "1"}
        )
        if not isinstance(payload, list):
            raise TVMazeResponseError("Unexpected episode list response")
        episode_ids: set[int] = set()
        episodes: list[EpisodeInfo] = []
        for item in payload:
            if not isinstance(item, dict):
                raise TVMazeResponseError("Invalid entry in episode list")
            episode_id = item.get("id")
            if (
                type(episode_id) is not int
                or episode_id <= 0
                or episode_id in episode_ids
            ):
                raise TVMazeResponseError(
                    "Invalid or repeated episode ID in episode list"
                )
            episode_ids.add(episode_id)
            if "airdate" not in item:
                raise TVMazeResponseError("Episode list entry omitted its air date")
            if item["airdate"] in (None, "") and item.get("airstamp") in (None, ""):
                continue
            episode = _parse_episode(item)
            if episode is not None:
                episodes.append(episode)
        return tuple(episodes)

    async def _async_get(self, path: str, *, params: dict[str, str | list[str]]) -> Any:
        for attempt in range(MAX_RETRIES + 1):
            await self._async_wait_for_request_slot()
            retry_delay: float | None = None
            try:
                async with asyncio.timeout(REQUEST_TIMEOUT):
                    response = await self._session.get(
                        f"{API_BASE_URL}{path}",
                        params=params,
                        headers={
                            "User-Agent": USER_AGENT,
                            "Accept": "application/json",
                        },
                    )
                    async with response:
                        if response.status == 429:
                            retry_delay = _retry_delay(response)
                            if self._pacer is not None:
                                self._pacer.defer(retry_delay)
                            if attempt >= MAX_RETRIES:
                                raise TVMazeRateLimitError("TVmaze rate limit exceeded")
                            _LOGGER.warning(
                                "TVmaze rate limited a request; retrying in %.1f seconds",
                                retry_delay,
                            )
                        elif response.status in RETRYABLE_STATUSES:
                            if attempt >= MAX_RETRIES:
                                raise TVMazeError(
                                    f"TVmaze returned HTTP {response.status}"
                                )
                            retry_delay = RETRY_DELAY
                            _LOGGER.warning(
                                "TVmaze returned HTTP %s; retrying once",
                                response.status,
                            )
                        elif response.status == 404:
                            raise TVMazeNotFoundError("TVmaze resource not found")
                        elif response.status >= 400:
                            raise TVMazeError(f"TVmaze returned HTTP {response.status}")
                        else:
                            try:
                                return await response.json()
                            except (ValueError, TypeError) as err:
                                raise TVMazeResponseError(
                                    "TVmaze returned invalid JSON"
                                ) from err
            except TimeoutError as err:
                if attempt >= MAX_RETRIES:
                    raise TVMazeError("TVmaze request timed out") from err
                _LOGGER.warning("TVmaze request timed out; retrying once")
                retry_delay = RETRY_DELAY
            except ClientError as err:
                if attempt >= MAX_RETRIES:
                    raise TVMazeError("Unable to communicate with TVmaze") from err
                _LOGGER.warning("TVmaze request failed; retrying once: %s", err)
                retry_delay = RETRY_DELAY

            if retry_delay is not None:
                await asyncio.sleep(retry_delay)

        raise TVMazeRateLimitError("TVmaze rate limit exceeded")


def _parse_episode(value: Any) -> EpisodeInfo | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise TVMazeResponseError("Invalid episode data")
    episode_id = value.get("id")
    name = value.get("name")
    air_date = value.get("airdate")
    if (
        type(episode_id) is not int
        or episode_id <= 0
        or not isinstance(name, str)
        or not isinstance(air_date, str)
        or not air_date
    ):
        raise TVMazeResponseError("Episode is missing required data")
    # The embedded pointers are committed even if the separate list request
    # fails. Validate both sources before they can replace the last good date.
    air_time = _optional_str(value, "airtime")
    air_stamp = _optional_str(value, "airstamp")
    try:
        if date.fromisoformat(air_date).isoformat() != air_date:
            raise ValueError
        if air_time:
            time.fromisoformat(air_time)
    except ValueError as err:
        raise TVMazeResponseError("Invalid episode date or airtime") from err
    if air_stamp and parse_stamp(air_stamp) is None:
        raise TVMazeResponseError("Invalid episode timestamp")
    return EpisodeInfo(
        episode_id=episode_id,
        name=name,
        season=_optional_int(value, "season"),
        number=_optional_int(value, "number"),
        episode_type=_optional_str(value, "type"),
        air_date=air_date,
        air_time=air_time,
        air_stamp=air_stamp,
        runtime=_optional_int(value, "runtime"),
        url=_optional_str(value, "url"),
    )


class _SummaryParser(HTMLParser):
    """Keep TVmaze description text without carrying markup into Home Assistant."""

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._ignored = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self._ignored = True
        if tag in {"p", "br", "li"}:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self._ignored = False

    def handle_data(self, data: str) -> None:
        if not self._ignored:
            self.parts.append(data)


def _plain_summary(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    parser = _SummaryParser()
    try:
        parser.feed(value[:16000])
        parser.close()
    except AssertionError, ValueError:
        return None
    return " ".join("".join(parser.parts).split())[:2500] or None


def _retry_delay(response: ClientResponse) -> float:
    value = response.headers.get("Retry-After")
    if not value:
        return RETRY_DELAY
    try:
        return min(MAX_RETRY_AFTER, max(0.0, float(value)))
    except ValueError:
        try:
            delay = (
                parsedate_to_datetime(value)
                - parsedate_to_datetime(response.headers["Date"])
            ).total_seconds()
            return min(MAX_RETRY_AFTER, max(0.0, delay))
        except KeyError, TypeError, ValueError:
            return RETRY_DELAY


def _show_network_name(show: dict[str, Any]) -> str | None:
    for key in ("network", "webChannel"):
        name = _show_channel_name(show, key)
        if name:
            return name
    return None


def _show_channel_name(show: dict[str, Any], key: str) -> str | None:
    value = show.get(key)
    if not isinstance(value, dict):
        return None
    return _optional_str_loose(value.get("name"))


def _show_country_name(show: dict[str, Any]) -> str | None:
    for key in ("network", "webChannel"):
        value = show.get(key)
        if not isinstance(value, dict):
            continue
        country = value.get("country")
        if isinstance(country, dict):
            name = country.get("name")
            if isinstance(name, str):
                return name
    return None


def _show_schedule(show: dict[str, Any]) -> tuple[tuple[str, ...], str | None]:
    schedule = show.get("schedule")
    if not isinstance(schedule, dict):
        return (), None
    days = schedule.get("days")
    schedule_days = (
        tuple(day for day in days if isinstance(day, str))
        if isinstance(days, list)
        else ()
    )
    return schedule_days, _optional_str_loose(schedule.get("time"))


def _show_image_url(show: dict[str, Any]) -> str | None:
    image = show.get("image")
    if not isinstance(image, dict):
        return None
    for key in ("medium", "original"):
        value = image.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _optional_str_loose(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _optional_int(data: dict[str, Any], key: str) -> int | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, int):
        raise TVMazeResponseError(f"Episode contains invalid {key}")
    return value


def _optional_str(data: dict[str, Any], key: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise TVMazeResponseError(f"Episode contains invalid {key}")
    return value
