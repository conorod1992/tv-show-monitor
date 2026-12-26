"""Full Home Assistant setup, WebSocket mutation and registry lifecycle checks."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tv_show_monitor.api import ShowSearchCandidate
from custom_components.tv_show_monitor.const import (
    AGGREGATE_ID_PREFIX,
    CONF_POLL_INTERVAL,
    CONF_SHOWS,
    DOMAIN,
    ShowScheduleInfo,
)
from custom_components.tv_show_monitor.management import async_reload_options
from custom_components.tv_show_monitor.websocket_api import (
    WS_ADD,
    WS_CHANGE_MATCH,
    WS_REMOVE,
)


def _candidate(show_id: int, title: str) -> ShowSearchCandidate:
    return ShowSearchCandidate(
        tvmaze_id=show_id,
        name=title,
        url=f"https://tvmaze.test/{show_id}",
        premiered="2022-01-01",
        status="Running",
        network="Test Network",
        country="United States",
    )


def _entity_ids(hass, entry):
    registry = er.async_get(hass)
    return {
        item.unique_id: item.entity_id
        for item in er.async_entries_for_config_entry(registry, entry.entry_id)
        if item.platform == DOMAIN
        and not item.unique_id.startswith(AGGREGATE_ID_PREFIX)
    }


def _device_ids(hass, entry):
    return {
        device.id
        for device in dr.async_entries_for_config_entry(
            dr.async_get(hass), entry.entry_id
        )
        if (DOMAIN, f"schedule:{entry.entry_id}") not in device.identifiers
    }


async def test_websocket_add_remove_runs_real_ha_reload_and_registry_cleanup(
    hass, hass_ws_client, severance
):
    """Add and remove a show through actual config-entry reloads and platforms."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SHOWS: [severance.as_dict()]},
        options={CONF_SHOWS: [severance.as_dict()], CONF_POLL_INTERVAL: 24},
        entry_id="tv-show-monitor-lifecycle",
    )
    entry.add_to_hass(hass)
    # Register frontend HTTP routes before the WebSocket test client freezes
    # the aiohttp router, just as happens during normal Home Assistant boot.
    assert await async_setup_component(hass, "frontend", {})
    client = await hass_ws_client(hass)
    schedule_client = AsyncMock()
    schedule_client.async_get_show_schedule.return_value = ShowScheduleInfo(
        "Running", None, None
    )

    with (
        patch(
            "custom_components.tv_show_monitor.RateLimitedTVMazeClient",
            return_value=schedule_client,
        ),
        patch(
            "custom_components.tv_show_monitor.async_register_frontend",
            new_callable=AsyncMock,
        ),
        patch(
            "custom_components.tv_show_monitor.async_unregister_frontend",
        ),
        patch(
            "custom_components.tv_show_monitor.websocket_api.TVMazeClient"
        ) as search_client,
    ):
        search_client.return_value.async_search_shows = AsyncMock(
            return_value=[_candidate(2, "Doctor Who")]
        )
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        initial_entities = _entity_ids(hass, entry)
        assert set(initial_entities) == {f"{DOMAIN}_216_next_episode"}
        assert (
            hass.states.get(initial_entities[f"{DOMAIN}_216_next_episode"]) is not None
        )
        assert len(_device_ids(hass, entry)) == 1
        schedule_client.async_get_show_schedule.assert_awaited_once_with(216)

        await client.send_json_auto_id(
            {"type": WS_ADD, "query": "Doctor Who", "tvmaze_id": 2}
        )
        added = await client.receive_json()
        assert added["success"], added
        assert added["result"]["reloaded"] is True
        await hass.async_block_till_done()

        after_add = _entity_ids(hass, entry)
        assert set(after_add) == {
            f"{DOMAIN}_216_next_episode",
            f"{DOMAIN}_2_next_episode",
        }
        assert len(_device_ids(hass, entry)) == 2
        assert hass.states.get(after_add[f"{DOMAIN}_2_next_episode"]) is not None
        assert (
            after_add[f"{DOMAIN}_216_next_episode"]
            == initial_entities[f"{DOMAIN}_216_next_episode"]
        )
        assert [
            call.args[0]
            for call in schedule_client.async_get_show_schedule.await_args_list
        ] == [216, 2]
        stored = await entry.runtime_data.coordinator._store.async_load()
        assert set(stored["shows"]) == {"216", "2"}

        # Disabled entities still need registry and device cleanup on removal.
        er.async_get(hass).async_update_entity(
            initial_entities[f"{DOMAIN}_216_next_episode"],
            disabled_by=er.RegistryEntryDisabler.USER,
        )
        await hass.async_block_till_done()

        await client.send_json_auto_id({"type": WS_REMOVE, "tvmaze_id": 216})
        removed = await client.receive_json()
        assert removed["success"], removed
        assert removed["result"]["reloaded"] is True
        await hass.async_block_till_done()

        after_remove = _entity_ids(hass, entry)
        assert set(after_remove) == {f"{DOMAIN}_2_next_episode"}
        assert hass.states.get(initial_entities[f"{DOMAIN}_216_next_episode"]) is None
        assert len(_device_ids(hass, entry)) == 1
        assert hass.states.get(after_remove[f"{DOMAIN}_2_next_episode"]) is not None
        stored = await entry.runtime_data.coordinator._store.async_load()
        assert set(stored["shows"]) == {"2"}

        await client.send_json_auto_id({"type": WS_REMOVE, "tvmaze_id": 2})
        final = await client.receive_json()
        assert final["success"], final
        assert final["result"]["reloaded"] is True
        await hass.async_block_till_done()

        assert _entity_ids(hass, entry) == {}
        assert _device_ids(hass, entry) == set()
        assert hass.states.get(after_remove[f"{DOMAIN}_2_next_episode"]) is None
        stored = await entry.runtime_data.coordinator._store.async_load()
        assert stored["shows"] == {}
        assert schedule_client.async_get_show_schedule.await_count == 2

        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_websocket_rematch_replaces_entity_device_and_cache(
    hass, hass_ws_client, severance
):
    """A rematch must retire the old sensor/device without leaving cached data."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SHOWS: [severance.as_dict()]},
        options={CONF_SHOWS: [severance.as_dict()], CONF_POLL_INTERVAL: 24},
        entry_id="tv-show-monitor-rematch",
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, "frontend", {})
    client = await hass_ws_client(hass)
    schedule_client = AsyncMock()
    schedule_client.async_get_show_schedule.return_value = ShowScheduleInfo(
        "Running", None, None
    )

    with (
        patch(
            "custom_components.tv_show_monitor.RateLimitedTVMazeClient",
            return_value=schedule_client,
        ),
        patch(
            "custom_components.tv_show_monitor.async_register_frontend",
            new_callable=AsyncMock,
        ),
        patch("custom_components.tv_show_monitor.async_unregister_frontend"),
        patch(
            "custom_components.tv_show_monitor.websocket_api.TVMazeClient"
        ) as search_client,
    ):
        search_client.return_value.async_search_shows = AsyncMock(
            return_value=[_candidate(4, "Severance revised")]
        )
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        before = _entity_ids(hass, entry)
        assert set(before) == {f"{DOMAIN}_216_next_episode"}
        assert len(_device_ids(hass, entry)) == 1
        await client.send_json_auto_id(
            {
                "type": WS_CHANGE_MATCH,
                "confirm_device_change": True,
                "old_tvmaze_id": 216,
                "tvmaze_id": 4,
                "query": "Severance revised",
            }
        )
        response = await client.receive_json()
        assert response["success"], response
        assert response["result"]["reloaded"] is True
        await hass.async_block_till_done()

        after = _entity_ids(hass, entry)
        assert set(after) == {f"{DOMAIN}_4_next_episode"}
        assert hass.states.get(before[f"{DOMAIN}_216_next_episode"]) is None
        assert hass.states.get(after[f"{DOMAIN}_4_next_episode"]) is not None
        assert len(_device_ids(hass, entry)) == 1
        stored = await entry.runtime_data.coordinator._store.async_load()
        assert set(stored["shows"]) == {"4"}
        assert [show["tvmaze_id"] for show in entry.options[CONF_SHOWS]] == [4]
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_overlapping_edits_keep_the_viewer_registered_until_latest_options_load(
    hass, severance
):
    """Apply a second edit during the new show's initial fetch."""
    first_show = severance.as_dict()
    second_show = _candidate(2, "Doctor Who").as_configured_show("Doctor Who").as_dict()
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SHOWS: [first_show]},
        options={CONF_SHOWS: [first_show], CONF_POLL_INTERVAL: 24},
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, "frontend", {})
    started = asyncio.Event()
    release = asyncio.Event()

    async def lookup(show_id):
        if show_id == 2:
            started.set()
            await release.wait()
        return ShowScheduleInfo("Running", None, None, episode_list=())

    with (
        patch("custom_components.tv_show_monitor.RateLimitedTVMazeClient") as provider,
        patch(
            "custom_components.tv_show_monitor.async_unregister_frontend"
        ) as unregister,
    ):
        fetch = provider.return_value.async_get_show_schedule = AsyncMock(
            side_effect=lookup
        )
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        added = hass.async_create_task(
            async_reload_options(
                hass, entry, {**entry.options, CONF_SHOWS: [first_show, second_show]}
            )
        )
        await asyncio.wait_for(started.wait(), 5)
        removed = hass.async_create_task(
            async_reload_options(
                hass, entry, {**entry.options, CONF_SHOWS: [second_show]}
            )
        )
        await asyncio.sleep(0)
        release.set()
        assert all(await asyncio.gather(added, removed))
        await hass.async_block_till_done()
        unregister.assert_not_called()
        assert [show.tvmaze_id for show in entry.runtime_data.coordinator.shows] == [2]
        assert set(_entity_ids(hass, entry)) == {f"{DOMAIN}_2_next_episode"}
        assert fetch.await_count == 2
        assert await hass.config_entries.async_unload(entry.entry_id)
        unregister.assert_called_once_with(hass)
