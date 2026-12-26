"""Regression tests for persistent-state write protection."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.tv_show_monitor.const import (
    CONF_SHOWS,
    DOMAIN,
    EVENT_EPISODE_AIRING,
    LastKnownState,
    ShowScheduleInfo,
)
from custom_components.tv_show_monitor.coordinator import TVShowMonitorCoordinator
from custom_components.tv_show_monitor.diagnostics import (
    async_get_config_entry_diagnostics,
)

T = datetime(2026, 10, 12, 19, tzinfo=UTC)


async def test_storage_load_failure_blocks_first_refresh_write(
    hass, severance, episode
):
    """Do not overwrite a cache that could not be loaded during startup."""
    client = AsyncMock()
    client.async_get_show_schedule.return_value = ShowScheduleInfo(
        "Running", episode, None
    )
    entry = MagicMock(entry_id="test")
    coordinator = TVShowMonitorCoordinator(hass, client, (severance,), 24, entry)
    store = AsyncMock()
    store.async_load.side_effect = OSError("read failed")
    coordinator._store = store

    try:
        await coordinator._async_setup()
        data = await coordinator._async_update_data()
        await coordinator._async_save()

        assert data[216].state.episode == episode
        assert coordinator._storage_writes_enabled is False
        store.async_save.assert_not_awaited()
        coordinator.data = data
        entry.runtime_data.coordinator = coordinator
        diagnostics = await async_get_config_entry_diagnostics(hass, entry)
        assert diagnostics["storage"]["status"] == "read_failed"
        assert not diagnostics["storage"]["current_snapshot_saved"]
        assert diagnostics["shows"][0]["has_successful_value"]
        assert not diagnostics["shows"][0]["has_persisted_successful_value"]
        assert ir.async_get(hass).async_get_issue(DOMAIN, "storage_unavailable_test")
    finally:
        await coordinator.async_shutdown()


@pytest.mark.parametrize(
    "bad",
    [
        [],
        {"other": 1},
        {"shows": []},
        {"shows": {"216": []}},
        {"shows": {"216": {"episode": "bad"}}},
        {"shows": {"216": {"episodes": [{"episode_id": 1}]}}},
        {"shows": {"216": {"delivered_events": [1]}}},
        {"shows": {"216": {"has_successful_value": "false"}}},
        {"shows": {"216": {"episodes_verified_at": "9999-12-31T23:59:59Z"}}},
        {"shows": {"216": {"last_update_attempt": "not a timestamp"}}},
        {
            "shows": {
                "216": {
                    "episode": {
                        "episode_id": True,
                        "name": "Pilot",
                        "air_date": "2024-01-01",
                    }
                }
            }
        },
        {
            "shows": {
                "216": {
                    "episode": {
                        "episode_id": 1,
                        "name": "Pilot",
                        "air_date": "2024-01-01",
                        "air_stamp": "9999-12-31T23:59:59Z",
                    }
                }
            }
        },
        {
            "shows": {
                "216": {
                    "episodes": [
                        {"episode_id": 1, "name": "Pilot", "air_date": "2024-01-01"}
                    ]
                    * 2
                }
            }
        },
    ],
)
async def test_bad_cache_is_read_only_until_reload(hass, severance, bad):
    coordinator = TVShowMonitorCoordinator(
        hass, AsyncMock(), (severance,), 24, MagicMock(entry_id="test")
    )
    coordinator._store = store = AsyncMock()
    store.async_load.return_value = bad
    await coordinator._async_setup()
    coordinator._states[216] = LastKnownState(True)
    await coordinator.async_shutdown()
    store.async_save.assert_not_awaited()
    assert coordinator.persistence_diagnostics()["status"] == "invalid_cache"


async def test_readback_catches_silent_failure_and_clears_warning(hass, severance):
    coordinator = TVShowMonitorCoordinator(
        hass, AsyncMock(), (severance,), 24, MagicMock(entry_id="test")
    )
    try:
        await coordinator._async_setup()
        old = LastKnownState(True, show_status="Running")
        coordinator._states[216] = old
        await coordinator._async_save()
        assert coordinator.persisted_state(216) == old
        assert coordinator.persistence_diagnostics()["current_snapshot_saved"]
        coordinator._states[216] = replace(old, show_status="Ended")
        with patch.object(Store, "async_save", return_value=None):
            await coordinator._async_save()
        assert coordinator.persisted_state(216) == old
        assert coordinator.persistence_diagnostics()["status"] == "write_failed"
        assert not coordinator.persistence_diagnostics()["current_snapshot_saved"]
        registry = ir.async_get(hass)
        assert registry.async_get_issue(DOMAIN, "storage_unavailable_test")
        await coordinator._async_save()
        assert coordinator.persisted_state(216).show_status == "Ended"
        assert coordinator.persistence_diagnostics()["current_snapshot_saved"]
        assert not registry.async_get_issue(DOMAIN, "storage_unavailable_test")
    finally:
        await coordinator.async_shutdown()


@pytest.mark.parametrize("fail_first", [False, True])
async def test_marker_updates_while_saving(hass, severance, fail_first):
    coordinator = TVShowMonitorCoordinator(
        hass, AsyncMock(), (severance,), 24, MagicMock(entry_id="test")
    )
    coordinator._store = store = AsyncMock()
    started, resume = asyncio.Event(), asyncio.Event()

    async def write(snapshot):
        if not started.is_set():
            started.set()
            await resume.wait()
            if fail_first:
                raise OSError("transient error")

    store.async_save.side_effect = write
    state = LastKnownState(True, delivered_events=("first",))
    coordinator._states[216] = state
    coordinator._queue_save()
    await started.wait()
    for _ in range(50):
        coordinator._states[216] = replace(state, delivered_events=("first", "second"))
        coordinator._queue_save()
    resume.set()
    await hass.async_block_till_done()
    assert store.async_save.await_count == 2
    assert coordinator.persisted_state(216).delivered_events == ("first", "second")
    assert coordinator.persistence_diagnostics()["status"] == "saved"
    await coordinator.async_shutdown()


async def test_simultaneous_storage_writes(hass, freezer, severance, episode):
    freezer.move_to(T)
    await hass.config.async_set_time_zone("UTC")
    shows = [
        replace(severance, tvmaze_id=i, canonical_name=f"Show {i}").as_dict()
        for i in range(1, 51)
    ]
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SHOWS: shows})
    entry.add_to_hass(hass)
    events = async_capture_events(hass, EVENT_EPISODE_AIRING)

    async def fetch(sid):
        eps = tuple(
            replace(
                episode,
                episode_id=sid * 1000 + n,
                number=n + 1,
                air_date=(T + timedelta(days=n)).date().isoformat(),
                air_stamp=(T + timedelta(days=n, hours=1)).isoformat(),
            )
            for n in range(12)
        )
        return ShowScheduleInfo("Running", eps[0], None, episode_list=eps)

    client = AsyncMock()
    client.async_get_show_schedule.side_effect = fetch
    with patch(
        "custom_components.tv_show_monitor.RateLimitedTVMazeClient", return_value=client
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = entry.runtime_data.coordinator
        snapshots = []
        save = coordinator._store.async_save

        async def yielding_save(data):
            snapshots.append(data)
            await asyncio.sleep(0)
            await save(data)

        with (
            patch.object(coordinator._store, "async_save", side_effect=yielding_save),
            patch.object(
                coordinator,
                "async_update_listeners",
                wraps=coordinator.async_update_listeners,
            ) as notify,
        ):
            now = T + timedelta(hours=1)
            freezer.move_to(now)
            async_fire_time_changed(hass, now)
            await hass.async_block_till_done()
        assert len(events) == 50
        assert len(snapshots) == 1
        assert len(snapshots[0]["shows"]) == 50
        assert all(
            state["episode_airing_fired_key"]
            for state in snapshots[0]["shows"].values()
        )
        notify.assert_called_once()
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert len(events) == 50
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_immediate_unload_flushes_queued_markers(hass, severance):
    coordinator = TVShowMonitorCoordinator(
        hass, AsyncMock(), (severance,), 24, MagicMock(entry_id="test")
    )
    coordinator._states[216] = LastKnownState(True, delivered_events=("just-fired",))
    coordinator._queue_save()
    await coordinator.async_shutdown()
    saved = await coordinator._store.async_load()
    assert saved["shows"]["216"]["delivered_events"] == ["just-fired"]
