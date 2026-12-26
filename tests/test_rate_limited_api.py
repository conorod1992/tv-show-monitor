"""Tests for coordinator TVmaze request pacing."""

from __future__ import annotations

import asyncio
from collections import Counter
from itertools import pairwise
from types import SimpleNamespace
from unittest.mock import patch

from custom_components.tv_show_monitor.api import TVMazeClient
from custom_components.tv_show_monitor.pacing import MIN_REQUEST_INTERVAL, request_pacer
from custom_components.tv_show_monitor.rate_limited_api import (
    RateLimitedTVMazeClient,
)

from .test_api import FakeResponse, FakeSession


class FakeClock:
    """Deterministic monotonic clock advanced by fake sleeps."""

    def __init__(self) -> None:
        self.now = 100.0
        self.delays: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.delays.append(delay)
        self.now += delay


async def test_request_slots_are_spaced_at_safe_interval() -> None:
    clock = FakeClock()
    client = RateLimitedTVMazeClient(None)  # type: ignore[arg-type]

    with (
        patch(
            "custom_components.tv_show_monitor.pacing.time.monotonic",
            new=clock.monotonic,
        ),
        patch(
            "custom_components.tv_show_monitor.pacing.asyncio.sleep",
            new=clock.sleep,
        ),
    ):
        await client._async_wait_for_request_slot()
        await client._async_wait_for_request_slot()
        await client._async_wait_for_request_slot()

    assert clock.delays == [MIN_REQUEST_INTERVAL, MIN_REQUEST_INTERVAL]


async def test_elapsed_time_does_not_add_unnecessary_delay() -> None:
    clock = FakeClock()
    client = RateLimitedTVMazeClient(None)  # type: ignore[arg-type]

    with (
        patch(
            "custom_components.tv_show_monitor.pacing.time.monotonic",
            new=clock.monotonic,
        ),
        patch(
            "custom_components.tv_show_monitor.pacing.asyncio.sleep",
            new=clock.sleep,
        ),
    ):
        await client._async_wait_for_request_slot()
        clock.now += MIN_REQUEST_INTERVAL
        await client._async_wait_for_request_slot()

    assert clock.delays == []


async def test_attempts_share_the_budget_including_search_and_cooldown(hass):
    clock = FakeClock()
    starts = []

    class Trace(FakeSession):
        async def get(self, *args, **kwargs):
            starts.append(clock.now)
            return await super().get(*args, **kwargs)

    session = Trace(
        FakeResponse(status=503),
        FakeResponse(payload={"id": 216, "name": "Severance"}),
        FakeResponse(payload=[]),
        FakeResponse(status=429, headers={"Retry-After": "4"}),
        FakeResponse(payload=[]),
    )
    refresh = RateLimitedTVMazeClient(session, request_pacer(hass))
    search = TVMazeClient(session, request_pacer(hass))
    with (
        patch(
            "custom_components.tv_show_monitor.pacing.time.monotonic", clock.monotonic
        ),
        patch("custom_components.tv_show_monitor.pacing.asyncio.sleep", clock.sleep),
    ):
        await refresh.async_get_show_schedule(216)
        await search.async_search_shows("another")
        assert starts == [100, 101, 101.5, 102, 106]
        request_pacer(hass).defer(3)
        await refresh._async_wait_for_request_slot()
        assert clock.now == 109


async def test_five_refresh_workers_and_searches_share_every_start(hass):
    """Include callers already waiting for the pacer when a 429 arrives."""
    clock = FakeClock()
    attempts = Counter()
    starts = []
    rate_limited_at = []

    async def pause(seconds):
        await asyncio.sleep(0)
        clock.now += seconds

    class ConcurrentSession:
        async def get(self, url, *, params, **kwargs):
            path = url.split("api.tvmaze.com")[-1]
            attempts[path] += 1
            starts.append((path, clock.now))
            await asyncio.sleep(0)
            if path == "/shows/1" and attempts[path] == 1:
                rate_limited_at.append(clock.now)
                return FakeResponse(status=429, headers={"Retry-After": "4"})
            if path == "/shows/2" and attempts[path] == 1:
                return FakeResponse(status=503)
            if path.endswith("/episodes") or path.startswith("/search"):
                return FakeResponse(payload=[])
            return FakeResponse(payload={"id": int(path.split("/")[-1]), "name": path})

    session = ConcurrentSession()
    refresh = RateLimitedTVMazeClient(session, request_pacer(hass))
    search = TVMazeClient(session, request_pacer(hass))
    timers = SimpleNamespace(sleep=pause, timeout=asyncio.timeout)
    with (
        patch("custom_components.tv_show_monitor.pacing.time", clock),
        patch("custom_components.tv_show_monitor.pacing.asyncio", timers),
        patch("custom_components.tv_show_monitor.api.asyncio", timers),
    ):
        await asyncio.gather(
            *(refresh.async_get_show_schedule(sid) for sid in range(1, 6)),
            *(search.async_search_shows(q) for q in ["North", "South"]),
        )
    assert len(starts) == 14
    assert (
        attempts["/shows/1"] == attempts["/shows/2"] == attempts["/search/shows"] == 2
    )
    assert all(b[1] - a[1] >= MIN_REQUEST_INTERVAL for a, b in pairwise(starts))
    assert starts[1][1] >= rate_limited_at[0] + 4
