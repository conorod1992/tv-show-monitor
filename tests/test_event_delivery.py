"""Regression tests for event delivery through Home Assistant's entry and timer paths."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, PropertyMock, patch

import pytest
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.tv_show_monitor.api import TVMazeError, TVMazeNotFoundError
from custom_components.tv_show_monitor.const import (
    AGGREGATE_ID_PREFIX,
    CONF_REMINDER_LEADS,
    CONF_SHOWS,
    DOMAIN,
    EVENT_EPISODE_AIRING,
    EVENT_EPISODE_REMINDER,
    EVENT_EPISODE_TODAY,
    EVENT_SCHEDULE_CHANGED,
    MISSING_SHOW_404_THRESHOLD,
    STORAGE_KEY_PREFIX,
    STORAGE_VERSION,
    LastKnownState,
    ShowScheduleInfo,
)
from custom_components.tv_show_monitor.query import SERVICE_QUERY
from custom_components.tv_show_monitor.schedule import cached_episodes

START = datetime(2026, 10, 12, 19, tzinfo=UTC)


@pytest.fixture
def monitor(hass, freezer, severance, episode):
    """Provide a real HA entry and clock, with a controlled TVmaze transport."""
    freezer.move_to(START)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SHOWS: [severance.as_dict()]},
        options={CONF_REMINDER_LEADS: ["30"]},
    )
    entry.add_to_hass(hass)
    client = AsyncMock()
    initial = ShowScheduleInfo("Running", episode, None, episode_list=(episode,))
    client.async_get_show_schedule.return_value = initial
    with patch(
        "custom_components.tv_show_monitor.RateLimitedTVMazeClient", return_value=client
    ):
        yield entry, client, initial


async def tick(hass, freezer, actual):
    freezer.move_to(actual)
    async_fire_time_changed(hass, actual)
    await hass.async_block_till_done()


def next_airing(hass, entry):
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{AGGREGATE_ID_PREFIX}{entry.entry_id}_next_airing"
    )
    return hass.states.get(entity_id).state


async def save_cache(hass, entry, state):
    store = Store(hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}.{entry.entry_id}")
    await store.async_save({"shows": {"216": state}})


@pytest.mark.parametrize(
    ("late_by", "expected_airings"), [(timedelta(hours=1), 2), (timedelta(hours=7), 0)]
)
async def test_late_timer_uses_real_clock_and_rearms_only_for_future_boundaries(
    hass, freezer, monitor, episode, late_by, expected_airings
):
    entry, client, initial = monitor
    airing = START + timedelta(hours=1)
    later = airing + timedelta(hours=9)
    simultaneous = replace(episode, episode_id=18, number=5)
    future = replace(
        episode,
        episode_id=19,
        number=6,
        air_date=later.date().isoformat(),
        air_stamp=later.isoformat(),
    )
    client.async_get_show_schedule.return_value = replace(
        initial, episode_list=(episode, simultaneous, future)
    )
    reminders = async_capture_events(hass, EVENT_EPISODE_REMINDER)
    airings = async_capture_events(hass, EVENT_EPISODE_AIRING)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert datetime.fromisoformat(next_airing(hass, entry)) == airing

    await tick(hass, freezer, airing + late_by)
    assert reminders == []
    assert len(airings) == expected_airings
    assert datetime.fromisoformat(next_airing(hass, entry)) == later
    await tick(hass, freezer, later - timedelta(minutes=30))
    assert [event.data["episode_id"] for event in reminders] == [future.episode_id]
    assert len(airings) == expected_airings
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("change", ["cleared", "replaced", "missing"])
async def test_actionable_schedule_tracks_positive_and_negative_evidence(
    hass, freezer, monitor, episode, change
):
    entry, client, initial = monitor
    airing = START + timedelta(hours=1)
    later = airing + timedelta(hours=2)
    other = replace(episode, episode_id=17, number=5, air_stamp=later.isoformat())
    client.async_get_show_schedule.return_value = replace(
        initial, episode_list=(episode, other)
    )
    airings = async_capture_events(hass, EVENT_EPISODE_AIRING)
    changes = async_capture_events(hass, EVENT_SCHEDULE_CHANGED)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data.coordinator
    if change == "missing":
        client.async_get_show_schedule.side_effect = TVMazeNotFoundError("missing")
        for _ in range(MISSING_SHOW_404_THRESHOLD - 1):
            await coordinator.async_refresh()
            assert datetime.fromisoformat(next_airing(hass, entry)) == airing
        await coordinator.async_refresh()
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert next_airing(hass, entry) == "unknown"
    else:
        client.async_get_show_schedule.return_value = ShowScheduleInfo(
            "Running",
            other if change == "replaced" else None,
            None,
            episode_list_error="episode list offline",
        )
        await coordinator.async_refresh()
        assert len(changes) == 1
        assert changes[0].data["change_type"] == (
            "schedule_cleared" if change == "cleared" else "next_episode_changed"
        )
        # A later offline refresh, including after reload, keeps the same evidence.
        client.async_get_show_schedule.side_effect = TVMazeError("offline")
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        state = entry.runtime_data.coordinator.data[216].state
        assert episode in cached_episodes(state)
        assert datetime.fromisoformat(next_airing(hass, entry)) == (
            later if change == "cleared" else airing
        )
    await tick(hass, freezer, airing)
    assert [event.data["episode_id"] for event in airings] == (
        [episode.episode_id] if change == "replaced" else []
    )
    await tick(hass, freezer, later)
    assert [event.data["episode_id"] for event in airings] == {
        "cleared": [other.episode_id],
        "replaced": [episode.episode_id, other.episode_id],
        "missing": [],
    }[change]
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("startup_result", ["withdrawn", "previous", "offline"])
async def test_startup_reconciles_old_events_against_latest_evidence(
    hass, freezer, monitor, episode, startup_result
):
    entry, client, _ = monitor
    await hass.config.async_set_time_zone("UTC")
    now = START + timedelta(hours=2)
    freezer.move_to(now)
    following = replace(
        episode,
        episode_id=17,
        number=5,
        air_date="2026-10-13",
        air_stamp="2026-10-13T20:00:00+00:00",
    )
    state = LastKnownState(
        has_successful_value=True, episode=following, episodes=(episode, following)
    )
    await save_cache(hass, entry, state.as_dict())
    if startup_result == "offline":
        client.async_get_show_schedule.side_effect = TVMazeError("offline")
    else:
        previous = episode if startup_result == "previous" else None
        client.async_get_show_schedule.return_value = ShowScheduleInfo(
            "Running",
            following,
            previous,
            episode_list=(following,) if previous is None else None,
            episode_list_error="episode list offline" if previous else None,
        )
    today = async_capture_events(hass, EVENT_EPISODE_TODAY)
    airings = async_capture_events(hass, EVENT_EPISODE_AIRING)
    with patch.object(
        type(hass), "is_running", new_callable=PropertyMock, return_value=False
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert today == airings == []
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    expected = [] if startup_result == "withdrawn" else [episode.episode_id]
    assert [event.data["episode_id"] for event in today] == expected
    assert [event.data["episode_id"] for event in airings] == expected
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert [event.data["episode_id"] for event in today] == expected
    assert [event.data["episode_id"] for event in airings] == expected
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_first_follow_keeps_history_and_today_without_replaying_airings(
    hass, freezer, monitor, episode
):
    entry, client, _ = monitor
    await hass.config.async_set_time_zone("UTC")
    now = START + timedelta(hours=2)
    freezer.move_to(now)
    following = replace(
        episode, episode_id=28, number=5, air_stamp="2026-10-12T22:00:00+00:00"
    )
    client.async_get_show_schedule.return_value = ShowScheduleInfo(
        "Running", following, episode, episode_list=(episode, following)
    )
    airings = async_capture_events(hass, EVENT_EPISODE_AIRING)
    today = async_capture_events(hass, EVENT_EPISODE_TODAY)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert airings == []
    assert following.episode_id in [event.data["episode_id"] for event in today]
    assert episode in cached_episodes(entry.runtime_data.coordinator.data[216].state)
    history = await hass.services.async_call(
        DOMAIN, SERVICE_QUERY, {"period": "recent"}, blocking=True, return_response=True
    )
    assert [row["episode_id"] for row in history["results"]] == [episode.episode_id]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert airings == []
    await tick(hass, freezer, now + timedelta(hours=1))
    assert [event.data["episode_id"] for event in airings] == [following.episode_id]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_offline_upgrade_of_legacy_store_catches_up_head_once(
    hass, freezer, monitor, episode
):
    entry, client, _ = monitor
    freezer.move_to(START + timedelta(hours=2))
    # Use the 1.5.0 storage shape, with no expanded cache or tracking fields.
    await save_cache(
        hass,
        entry,
        {
            "has_successful_value": True,
            "episode": episode.as_dict(),
            "show_status": "Running",
        },
    )
    client.async_get_show_schedule.side_effect = TVMazeError("offline")
    airings = async_capture_events(hass, EVENT_EPISODE_AIRING)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert [event.data["episode_id"] for event in airings] == [episode.episode_id]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert [event.data["episode_id"] for event in airings] == [episode.episode_id]
    assert await hass.config_entries.async_unload(entry.entry_id)
