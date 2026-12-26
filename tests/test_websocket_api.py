"""Tests for the TV Show Monitor viewer WebSocket API."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tv_show_monitor.api import ShowSearchCandidate, TVMazeClient
from custom_components.tv_show_monitor.const import (
    CONF_POLL_INTERVAL,
    CONF_SHOWS,
    DOMAIN,
)
from custom_components.tv_show_monitor.websocket_api import (
    WS_ADD,
    WS_CHANGE_MATCH,
    WS_CONFIG,
    WS_REMOVE,
    WS_SEARCH,
    async_register_websocket_api,
)


def candidate(tvmaze_id: int, name: str) -> ShowSearchCandidate:
    """Return a TVmaze search candidate."""
    return ShowSearchCandidate(
        tvmaze_id=tvmaze_id,
        name=name,
        url=f"https://tvmaze.test/{tvmaze_id}",
        premiered="2022-01-01",
        status="Running",
        network="Test Network",
        country="United States",
    )


async def _management_client(hass, hass_ws_client):
    client = await hass_ws_client(hass)
    async_register_websocket_api(hass)
    return client


@pytest.mark.parametrize(
    "payload",
    [
        {"type": WS_SEARCH, "query": ""},
        {"type": WS_SEARCH, "query": "x" * 101},
        {"type": WS_ADD, "query": "Severance", "tvmaze_id": 0},
        {"type": WS_CHANGE_MATCH, "query": "Show", "tvmaze_id": 2, "old_tvmaze_id": 0},
    ],
)
async def test_invalid_management_messages_are_rejected_by_schema(
    hass, hass_ws_client, payload
):
    """Both HA validation backends reject invalid input before calling TVmaze."""
    client = await _management_client(hass, hass_ws_client)
    with patch.object(TVMazeClient, "async_search_shows", AsyncMock()) as search:
        await client.send_json_auto_id(payload)
        response = await client.receive_json()
    assert response["success"] is False
    assert response["error"]["code"] == "invalid_format"
    search.assert_not_awaited()


async def test_config_returns_authoritative_show_list(hass, hass_ws_client, severance):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SHOWS: [severance.as_dict()]},
        options={CONF_SHOWS: [severance.as_dict()], CONF_POLL_INTERVAL: 24},
    )
    entry.add_to_hass(hass)
    client = await _management_client(hass, hass_ws_client)

    await client.send_json_auto_id({"type": WS_CONFIG})
    response = await client.receive_json()

    assert response["success"] is True
    assert response["result"]["shows"] == [
        {**severance.as_dict(), "label": "Severance · TVmaze #216", "references": []}
    ]
    assert response["result"]["show_count"] == 1
    assert response["result"]["max_shows"] == 50


async def test_search_marks_already_configured_results(hass, hass_ws_client, severance):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SHOWS: [severance.as_dict()]},
        options={CONF_SHOWS: [severance.as_dict()], CONF_POLL_INTERVAL: 24},
    )
    entry.add_to_hass(hass)
    client = await _management_client(hass, hass_ws_client)
    search = AsyncMock(
        return_value=[candidate(216, "Severance"), candidate(2, "Doctor Who")]
    )

    with patch.object(TVMazeClient, "async_search_shows", search):
        await client.send_json_auto_id({"type": WS_SEARCH, "query": "Severance"})
        response = await client.receive_json()

    assert response["success"] is True
    assert response["result"]["query"] == "Severance"
    first = response["result"]["candidates"][0]
    assert first["already_added"] is True
    assert (
        first["label"] == "Severance (2022, Test Network, United States) · TVmaze #216"
    )
    assert first["status"] == "Running"
    assert response["result"]["candidates"][1]["already_added"] is False
    search.assert_awaited_once_with("Severance")


async def test_add_validates_selection_saves_options_and_reloads(
    hass, hass_ws_client, severance
):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SHOWS: [severance.as_dict()]},
        options={CONF_SHOWS: [severance.as_dict()], CONF_POLL_INTERVAL: 48},
    )
    entry.add_to_hass(hass)
    client = await _management_client(hass, hass_ws_client)
    search = AsyncMock(return_value=[candidate(2, "Doctor Who")])
    reload_entry = AsyncMock(return_value=True)

    with (
        patch.object(TVMazeClient, "async_search_shows", search),
        patch.object(hass.config_entries, "async_reload", reload_entry),
    ):
        await client.send_json_auto_id(
            {"type": WS_ADD, "query": "Doctor Who", "tvmaze_id": 2}
        )
        response = await client.receive_json()

    assert response["success"] is True
    assert response["result"]["reloaded"] is True
    assert [show["tvmaze_id"] for show in entry.options[CONF_SHOWS]] == [216, 2]
    assert entry.options[CONF_POLL_INTERVAL] == 48
    reload_entry.assert_awaited_once_with(entry.entry_id)


async def test_remove_can_leave_an_empty_show_list(hass, hass_ws_client, severance):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SHOWS: [severance.as_dict()]},
        options={CONF_SHOWS: [severance.as_dict()], CONF_POLL_INTERVAL: 24},
    )
    entry.add_to_hass(hass)
    client = await _management_client(hass, hass_ws_client)
    reload_entry = AsyncMock(return_value=True)

    with patch.object(hass.config_entries, "async_reload", reload_entry):
        await client.send_json_auto_id({"type": WS_REMOVE, "tvmaze_id": 216})
        response = await client.receive_json()

    assert response["success"] is True
    assert response["result"]["shows"] == []
    assert entry.options[CONF_SHOWS] == []
    reload_entry.assert_awaited_once_with(entry.entry_id)


async def test_add_preserves_edits_made_while_search_was_pending(
    hass, hass_ws_client, severance
):
    """A delayed add must not restore a show removed by another admin."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SHOWS: [severance.as_dict()]},
        options={CONF_SHOWS: [severance.as_dict()], CONF_POLL_INTERVAL: 24},
    )
    entry.add_to_hass(hass)
    client = await _management_client(hass, hass_ws_client)
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_search(query):
        started.set()
        await release.wait()
        return [candidate(2, "Doctor Who")]

    with (
        patch.object(TVMazeClient, "async_search_shows", side_effect=slow_search),
        patch.object(hass.config_entries, "async_reload", AsyncMock(return_value=True)),
    ):
        await client.send_json_auto_id(
            {"type": WS_ADD, "query": "Doctor Who", "tvmaze_id": 2}
        )
        await started.wait()
        hass.config_entries.async_update_entry(
            entry, options={CONF_SHOWS: [], CONF_POLL_INTERVAL: 24}
        )
        release.set()
        response = await client.receive_json()

    assert response["success"] is True
    assert [show["tvmaze_id"] for show in entry.options[CONF_SHOWS]] == [2]


async def test_management_reload_flag_is_scoped_and_cleared(
    hass, hass_ws_client, severance
):
    """Only the management-triggered reload should skip unchanged cached shows."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SHOWS: [severance.as_dict()]},
        options={CONF_SHOWS: [severance.as_dict()], CONF_POLL_INTERVAL: 24},
    )
    entry.add_to_hass(hass)
    client = await _management_client(hass, hass_ws_client)
    key = f"{DOMAIN}_management_reload_{entry.entry_id}"
    observed = []

    async def reload_entry(_entry_id):
        observed.append(key in hass.data)
        return True

    with patch.object(hass.config_entries, "async_reload", side_effect=reload_entry):
        await client.send_json_auto_id({"type": WS_REMOVE, "tvmaze_id": 216})
        response = await client.receive_json()

    assert response["success"] is True
    assert observed == [True]
    assert key not in hass.data


async def test_management_reload_failure_keeps_saved_changes_but_clears_flag(
    hass, hass_ws_client, severance
):
    """A failed reload must not make a later ordinary reload skip fetching."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SHOWS: [severance.as_dict()]},
        options={CONF_SHOWS: [severance.as_dict()], CONF_POLL_INTERVAL: 24},
    )
    entry.add_to_hass(hass)
    client = await _management_client(hass, hass_ws_client)
    key = f"{DOMAIN}_management_reload_{entry.entry_id}"

    with patch.object(
        hass.config_entries,
        "async_reload",
        AsyncMock(side_effect=RuntimeError("unload failed")),
    ):
        await client.send_json_auto_id({"type": WS_REMOVE, "tvmaze_id": 216})
        response = await client.receive_json()

    assert response["success"] is True
    assert response["result"]["reloaded"] is False
    assert entry.options[CONF_SHOWS] == []
    assert key not in hass.data


async def test_change_match_replaces_only_selected_show(
    hass, hass_ws_client, severance
):
    """Viewer rematch preserves other shows and the polling interval."""
    other = candidate(2, "Doctor Who").as_configured_show("Doctor Who")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SHOWS: [severance.as_dict(), other.as_dict()]},
        options={
            CONF_SHOWS: [severance.as_dict(), other.as_dict()],
            CONF_POLL_INTERVAL: 72,
        },
    )
    entry.add_to_hass(hass)
    client = await _management_client(hass, hass_ws_client)
    with (
        patch.object(
            TVMazeClient,
            "async_search_shows",
            AsyncMock(return_value=[candidate(4, "Severance (2026)")]),
        ) as search,
        patch.object(
            hass.config_entries, "async_reload", AsyncMock(return_value=True)
        ) as reload_entry,
    ):
        await client.send_json_auto_id(
            {
                "type": WS_CHANGE_MATCH,
                "confirm_device_change": True,
                "old_tvmaze_id": 216,
                "tvmaze_id": 4,
                "query": "Severance (2026)",
            }
        )
        response = await client.receive_json()

    assert response["success"] is True
    assert response["result"]["reloaded"] is True
    assert [show["tvmaze_id"] for show in entry.options[CONF_SHOWS]] == [4, 2]
    assert entry.options[CONF_POLL_INTERVAL] == 72
    search.assert_awaited_once_with("Severance (2026)")
    reload_entry.assert_awaited_once_with(entry.entry_id)


async def test_change_match_rejects_existing_or_unverified_match(
    hass, hass_ws_client, severance
):
    """An invalid selection must never remove the original show."""
    other = candidate(2, "Doctor Who").as_configured_show("Doctor Who")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SHOWS: [severance.as_dict(), other.as_dict()]},
        options={CONF_SHOWS: [severance.as_dict(), other.as_dict()]},
    )
    entry.add_to_hass(hass)
    client = await _management_client(hass, hass_ws_client)
    with (
        patch.object(
            TVMazeClient,
            "async_search_shows",
            AsyncMock(return_value=[candidate(2, "Doctor Who")]),
        ),
        patch.object(hass.config_entries, "async_reload", AsyncMock()) as reload_entry,
    ):
        await client.send_json_auto_id(
            {
                "type": WS_CHANGE_MATCH,
                "old_tvmaze_id": 216,
                "tvmaze_id": 2,
                "query": "Doctor Who",
            }
        )
        duplicate = await client.receive_json()
        await client.send_json_auto_id(
            {
                "type": WS_CHANGE_MATCH,
                "old_tvmaze_id": 216,
                "tvmaze_id": 3,
                "query": "Doctor Who",
            }
        )
        unverified = await client.receive_json()
    assert duplicate["success"] is False
    assert duplicate["error"]["code"] == "duplicate_show"
    assert unverified["success"] is False
    assert unverified["error"]["code"] == "invalid_selection"
    assert [show["tvmaze_id"] for show in entry.options[CONF_SHOWS]] == [216, 2]
    reload_entry.assert_not_awaited()


async def test_change_match_does_not_resurrect_a_deleted_show(
    hass, hass_ws_client, severance
):
    """A delayed rematch must not recreate a show removed by another manager."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SHOWS: [severance.as_dict()]},
        options={CONF_SHOWS: [severance.as_dict()]},
    )
    entry.add_to_hass(hass)
    client = await _management_client(hass, hass_ws_client)
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_search(_query):
        started.set()
        await release.wait()
        return [candidate(4, "Severance new")]

    with (
        patch.object(TVMazeClient, "async_search_shows", side_effect=slow_search),
        patch.object(hass.config_entries, "async_reload", AsyncMock()) as reload_entry,
    ):
        await client.send_json_auto_id(
            {
                "type": WS_CHANGE_MATCH,
                "old_tvmaze_id": 216,
                "tvmaze_id": 4,
                "query": "Severance new",
            }
        )
        await started.wait()
        hass.config_entries.async_update_entry(entry, options={CONF_SHOWS: []})
        release.set()
        response = await client.receive_json()

    assert response["success"] is False
    assert response["error"]["code"] == "unknown_show"
    assert entry.options[CONF_SHOWS] == []
    reload_entry.assert_not_awaited()


async def test_rematch_requires_consent_before_changing_device(
    hass, hass_ws_client, severance
):
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SHOWS: [severance.as_dict()]})
    entry.add_to_hass(hass)
    client = await _management_client(hass, hass_ws_client)
    with (
        patch.object(
            TVMazeClient, "async_search_shows", return_value=[candidate(4, "New match")]
        ),
        patch.object(hass.config_entries, "async_reload") as reload,
    ):
        await client.send_json_auto_id(
            {
                "type": WS_CHANGE_MATCH,
                "old_tvmaze_id": 216,
                "tvmaze_id": 4,
                "query": "New match",
            }
        )
        reply = await client.receive_json()
        assert reply["error"]["code"] == "confirmation_required"
        assert not entry.options
        reload.assert_not_awaited()


@pytest.mark.parametrize("bad_id", [True, 1.5, "1.5", 0])
async def test_invalid_identity_never_removes_another_show(
    hass, hass_ws_client, bad_id
):
    show = candidate(1, "One").as_configured_show("One").as_dict()
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SHOWS: [show]})
    entry.add_to_hass(hass)
    client = await _management_client(hass, hass_ws_client)
    with patch.object(hass.config_entries, "async_reload", return_value=True) as reload:
        await client.send_json_auto_id({"type": WS_REMOVE, "tvmaze_id": bad_id})
        response = await client.receive_json()
    assert not response["success"]
    assert entry.options.get(CONF_SHOWS, entry.data[CONF_SHOWS]) == [show]
    reload.assert_not_awaited()
