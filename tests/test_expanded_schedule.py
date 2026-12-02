"""Expanded episodes, cache integrity and aggregate entities in Home Assistant."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.tv_show_monitor.const import (
    AGGREGATE_ID_PREFIX,
    CONF_SHOWS,
    DOMAIN,
    EVENT_EPISODE_AIRING,
    EVENT_EPISODE_TODAY,
    ShowScheduleInfo,
)
from custom_components.tv_show_monitor.rate_limited_api import RateLimitedTVMazeClient
from custom_components.tv_show_monitor.schedule import bounded_episodes

from .test_api import FakeResponse, FakeSession


async def test_episode_list_includes_specials_and_rejects_malformed_entries():
    responses = (
        FakeResponse(payload={"id": 216, "name": "Severance"}),
        FakeResponse(
            payload=[
                {
                    "id": 1,
                    "name": "Special",
                    "airdate": "2026-10-12",
                    "type": "significant_special",
                },
                {"id": 2, "name": "Unknown", "airdate": None},
            ]
        ),
        FakeResponse(payload={"id": 216, "name": "Severance"}),
        FakeResponse(payload=[{"id": 1, "name": "Incomplete"}]),
    )
    client = RateLimitedTVMazeClient(FakeSession(*responses))
    with patch.object(
        client, "_async_wait_for_request_slot", new_callable=AsyncMock
    ) as slots:
        complete = await client.async_get_show_schedule(216)
        incomplete = await client.async_get_show_schedule(216)
    assert [
        (episode.episode_id, episode.episode_type) for episode in complete.episode_list
    ] == [(1, "significant_special")]
    assert incomplete.episode_list is None
    assert incomplete.episode_list_error
    assert slots.await_count == 4


def test_cache_bounds_and_dst_chronology(episode):
    now = datetime(2026, 10, 25, tzinfo=UTC)
    stamps = ("2026-10-25T01:15:00+01:00", "2026-10-25T01:15:00+00:00")
    early, late = [
        replace(episode, episode_id=index, air_date="2026-10-25", air_stamp=stamp)
        for index, stamp in enumerate(stamps)
    ]
    date_only = replace(late, episode_id=2, air_stamp=None)
    future = tuple(
        replace(date_only, episode_id=index, air_date="2026-11-05")
        for index in range(3, 250)
    )
    retained, truncated = bounded_episodes(
        (*future, date_only, late, early), now, ZoneInfo("Europe/Dublin")
    )
    assert retained[:3] == (early, late, date_only)
    assert len(retained) == 128
    assert truncated


async def test_same_time_episodes_aggregate_reload_and_incomplete_list(
    hass, freezer, severance, episode
):
    start = datetime(2026, 10, 12, 19, 0, tzinfo=UTC)
    freezer.move_to(start)
    simultaneous = replace(episode, episode_id=episode.episode_id + 1, number=5)
    date_only = replace(
        episode, episode_id=episode.episode_id + 2, air_stamp=None, air_time=None
    )
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SHOWS: [severance.as_dict()]})
    entry.add_to_hass(hass)
    client = AsyncMock()
    client.async_get_show_schedule.side_effect = [
        ShowScheduleInfo(
            "Running", episode, None, episode_list=(simultaneous, date_only, episode)
        ),
        ShowScheduleInfo("Running", episode, None, episode_list=()),
    ]
    today_events = async_capture_events(hass, EVENT_EPISODE_TODAY)
    airing_events = async_capture_events(hass, EVENT_EPISODE_AIRING)
    with patch(
        "custom_components.tv_show_monitor.RateLimitedTVMazeClient", return_value=client
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        registry = er.async_get(hass)
        prefix = f"{AGGREGATE_ID_PREFIX}{entry.entry_id}_"

        def entity(metric):
            return registry.async_get_entity_id("sensor", DOMAIN, prefix + metric)

        today_id = entity("episodes_today")
        next_id = entity("next_airing")
        assert hass.states.get(today_id).state == "3"
        assert hass.states.get(next_id).attributes["device_class"] == "timestamp"
        assert hass.states.get(entity("episodes_recent")) is None
        device_id = (
            dr.async_get(hass)
            .async_get_device(identifiers={(DOMAIN, f"schedule:{entry.entry_id}")})
            .id
        )
        assert len(today_events) == 3
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entity("episodes_today") == today_id
        assert registry.async_get(today_id).device_id == device_id
        assert hass.states.get(today_id).state == "3"
        assert hass.states.get(entity("shows_stale")).state == "1"
        assert len(today_events) == 3
        freezer.move_to(start + timedelta(hours=1))
        async_fire_time_changed(hass, datetime.now(UTC))
        await hass.async_block_till_done()
        assert sorted(event.data["episode_id"] for event in airing_events) == [
            episode.episode_id,
            simultaneous.episode_id,
        ]
        assert hass.states.get(next_id).state == "unknown"
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_unload_cancels_an_in_flight_refresh(hass, severance, episode):
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SHOWS: [severance.as_dict()]})
    entry.add_to_hass(hass)
    client = AsyncMock()
    initial = ShowScheduleInfo("Running", episode, None, episode_list=(episode,))
    client.async_get_show_schedule.return_value = initial
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def hold_request(_show_id):
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    with patch(
        "custom_components.tv_show_monitor.RateLimitedTVMazeClient", return_value=client
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        coordinator = entry.runtime_data.coordinator
        client.async_get_show_schedule.side_effect = hold_request
        refresh = asyncio.create_task(coordinator.async_refresh())
        await started.wait()
        assert await hass.config_entries.async_unload(entry.entry_id)
        await refresh

    assert cancelled.is_set()
    stored = await coordinator._store.async_load()
    assert stored["shows"]["216"]["episode"]["episode_id"] == episode.episode_id
