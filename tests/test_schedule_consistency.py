"""Regression tests for the shared schedule, service and event rules."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.tv_show_monitor.api import TVMazeError
from custom_components.tv_show_monitor.const import (
    AGGREGATE_ID_PREFIX,
    CONF_POLL_INTERVAL,
    CONF_REMINDER_LEADS,
    CONF_SHOWS,
    DOMAIN,
    EVENT_EPISODE_AIRING,
    EVENT_EPISODE_REMINDER,
    EVENT_EPISODE_TODAY,
    EVENT_SCHEDULE_CHANGED,
    MAX_EVENT_KEYS,
    MAX_UPCOMING_EPISODES,
    ShowScheduleInfo,
)
from custom_components.tv_show_monitor.query import SERVICE_QUERY, show_entity_id
from custom_components.tv_show_monitor.rate_limited_api import RateLimitedTVMazeClient
from custom_components.tv_show_monitor.schedule_websocket import (
    WS_SCHEDULE,
    websocket_schedule,
)
from custom_components.tv_show_monitor.websocket_api import _async_replace_shows
from tests.test_api import FakeResponse, FakeSession

T = datetime(2026, 10, 12, 19, tzinfo=UTC)


@pytest.fixture
async def monitor(hass, freezer, severance, episode):
    freezer.move_to(T)
    await hass.config.async_set_time_zone("UTC")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SHOWS: [severance.as_dict()]},
        options={CONF_REMINDER_LEADS: ["30"]},
    )
    entry.add_to_hass(hass)
    client = AsyncMock()
    client.async_get_show_schedule.return_value = ShowScheduleInfo(
        "Running", episode, None, episode_list=(episode,)
    )
    with patch(
        "custom_components.tv_show_monitor.RateLimitedTVMazeClient", return_value=client
    ):
        yield entry, client.async_get_show_schedule
        if entry.state.value == "loaded":
            await hass.config_entries.async_unload(entry.entry_id)


async def start(hass, entry):
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry.runtime_data.coordinator


async def query(hass, period, **options):
    return await hass.services.async_call(
        DOMAIN,
        SERVICE_QUERY,
        {"period": period, **options},
        blocking=True,
        return_response=True,
    )


async def tick(hass, freezer, hours):
    now = T + timedelta(hours=hours)
    freezer.move_to(now)
    async_fire_time_changed(hass, now)
    await hass.async_block_till_done(wait_background_tasks=True)


def aggregate(hass, entry, metric):
    key = f"{AGGREGATE_ID_PREFIX}{entry.entry_id}_{metric}"
    return hass.states.get(
        er.async_get(hass).async_get_entity_id("sensor", DOMAIN, key)
    ).state


async def test_explicit_withdrawal(hass, monitor):
    entry, fetch = monitor
    coordinator = await start(hass, entry)
    fetch.return_value = ShowScheduleInfo(
        "Running", None, None, episode_list_error="offline"
    )
    await coordinator.async_refresh()
    result = await query(hass, "next")
    state = coordinator.data[216].state
    assert state.unconfirmed_episode_ids == (12345,)
    assert result["results"] == []
    assert aggregate(hass, entry, "next_airing") == "unknown"


async def test_equivalent_absolute_timestamps(hass, freezer, monitor, episode):
    entry, fetch = monitor
    airings = async_capture_events(hass, EVENT_EPISODE_AIRING)
    corrections = async_capture_events(hass, EVENT_SCHEDULE_CHANGED)
    coordinator = await start(hass, entry)
    await tick(hass, freezer, 1)
    assert len(airings) == 1
    alternative = replace(episode, air_stamp="2026-10-12T20:00:00Z")
    fetch.return_value = ShowScheduleInfo(
        "Running", alternative, None, episode_list=(alternative,)
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert len(airings) == 1
    assert corrections == []


async def test_bad_embedded_episode(hass, monitor):
    entry, fetch = monitor
    coordinator = await start(hass, entry)
    invalid = {
        "id": 12345,
        "name": "Episode",
        "airdate": "2026-02-31",
        "airtime": "20:00",
    }
    fake = FakeSession(
        FakeResponse(
            payload={
                "id": 216,
                "name": "Severance",
                "status": "Running",
                "_embedded": {"nextepisode": invalid},
            }
        ),
        FakeResponse(payload=[invalid]),
    )
    api = RateLimitedTVMazeClient(fake)
    with patch.object(api, "_async_wait_for_request_slot", new_callable=AsyncMock):
        fetch.side_effect = api.async_get_show_schedule
        await coordinator.async_refresh()
    entity_id = show_entity_id(er.async_get(hass), 216)
    state = coordinator.data[216].state
    assert hass.states.get(entity_id).state == "2026-10-12"
    assert state.last_attempt_successful is False


async def test_awaiting_on_failed_refresh(hass, monitor):
    entry, fetch = monitor
    fetch.return_value = ShowScheduleInfo("Running", None, None, episode_list=())
    coordinator = await start(hass, entry)
    fetch.side_effect = TVMazeError("offline")
    await coordinator.async_refresh()
    result = await query(hass, "awaiting")
    assert (
        len(result["results"]) == 0
        and coordinator.aggregate_values["shows_awaiting"] == 0
    )


async def test_simultaneous_tie(hass, monitor, episode, severance):
    entry, fetch = monitor
    other = replace(severance, tvmaze_id=217, canonical_name="Another Show")
    hass.config_entries.async_update_entry(
        entry, data={CONF_SHOWS: [severance.as_dict(), other.as_dict()]}
    )

    def response(show_id):
        row = replace(episode, episode_id=1000 - show_id)
        return ShowScheduleInfo("Running", row, None, episode_list=(row,))

    fetch.side_effect = response
    coordinator = await start(hass, entry)
    result = await query(hass, "next")
    assert result["results"][0]["show_id"] == 216
    assert coordinator.aggregate_values["next_show"] == "Severance"


async def test_previous_pointer_advances_date_only_release_without_false_alert(
    hass, monitor, episode
):
    entry, fetch = monitor
    current = replace(episode, air_time="", air_stamp="2026-10-12T00:00:00+00:00")
    future = replace(
        current,
        episode_id=999,
        number=5,
        air_date="2026-10-19",
        air_stamp="2026-10-19T00:00:00+00:00",
    )
    changes = async_capture_events(hass, EVENT_SCHEDULE_CHANGED)
    fetch.side_effect = [
        ShowScheduleInfo("Running", current, None, episode_list=(current, future)),
        ShowScheduleInfo("Running", future, current, episode_list=(current, future)),
        ShowScheduleInfo("Running", None, current, episode_list=(current,)),
    ]
    coordinator = await start(hass, entry)
    await coordinator.async_refresh()
    assert changes == []
    await coordinator.async_refresh()
    assert [event.data["change_type"] for event in changes] == ["schedule_cleared"]


async def test_legacy_offset_keys_survive_reload(hass, freezer, monitor, episode):
    entry, fetch = monitor
    original = replace(episode, air_stamp="2026-10-12T21:00:00+01:00")
    fetch.return_value = ShowScheduleInfo(
        "Running", original, None, episode_list=(original,)
    )
    airings = async_capture_events(hass, EVENT_EPISODE_AIRING)
    coordinator = await start(hass, entry)
    await tick(hass, freezer, 1)
    assert len(airings) == 1
    old_key = f"{episode.episode_id}:{original.air_stamp}"
    coordinator._states[216] = replace(
        coordinator._states[216],
        episode_airing_fired_key=old_key,
        delivered_events=(f"{EVENT_EPISODE_AIRING}:{old_key}",),
    )
    fetch.return_value = ShowScheduleInfo(
        "Running", None, episode, episode_list=(episode,)
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert len(airings) == 1


@pytest.mark.parametrize(
    "edit", [False, True, "manual refresh", "remove", "rematch", "repeated edits"]
)
async def test_reminder_after_management_edit(
    hass, freezer, monitor, episode, severance, edit
):
    entry, fetch = monitor
    stamp = T + timedelta(hours=27)
    release = replace(
        episode,
        air_date=stamp.date().isoformat(),
        air_time="22:00",
        air_stamp=stamp.isoformat(),
    )
    fetch.side_effect = lambda sid: (
        ShowScheduleInfo("Running", release, None, episode_list=(release,))
        if sid == 216
        else ShowScheduleInfo("Running", None, None, episode_list=())
    )
    reminders = async_capture_events(hass, EVENT_EPISODE_REMINDER)
    airings = async_capture_events(hass, EVENT_EPISODE_AIRING)
    await start(hass, entry)
    await tick(hass, freezer, 23)
    if edit:
        new = replace(severance, tvmaze_id=217, canonical_name="Another Show")
        assert await _async_replace_shows(hass, entry, (severance, new))
        await hass.async_block_till_done()
        if edit in ("rematch", "repeated edits"):
            other = replace(new, tvmaze_id=218, canonical_name="Another edition")
            assert await _async_replace_shows(hass, entry, (severance, other))
        if edit in ("remove", "repeated edits"):
            assert await _async_replace_shows(hass, entry, (severance,))
        await hass.async_block_till_done()
    await tick(hass, freezer, 24.05)
    if edit == "manual refresh":
        await entry.runtime_data.coordinator.async_request_refresh()
        await hass.async_block_till_done()
    await tick(hass, freezer, 26.5)
    before = await query(hass, "next", show_id=216)
    stale_counter = aggregate(hass, entry, "shows_stale")
    await tick(hass, freezer, 27)
    assert len(airings) == 1
    assert len(reminders) == 1
    assert before["coverage"]["fresh"] == 1
    assert stale_counter == "0"
    if edit is True:
        # Keep the older show's deadline without polling the new one twice.
        assert [c.args[0] for c in fetch.await_args_list] == [216, 217, 216]


@pytest.mark.parametrize("poll_days", [1, 7, 29, 31])
async def test_ended_recheck_uses_its_own_clock(hass, freezer, monitor, poll_days):
    entry, fetch = monitor
    hass.config_entries.async_update_entry(
        entry, options={CONF_POLL_INTERVAL: poll_days * 24}
    )
    fetch.return_value = ShowScheduleInfo("Ended", None, None, episode_list=())
    await start(hass, entry)
    await tick(hass, freezer, 29 * 24 + 1)
    assert fetch.await_count == 1
    await tick(hass, freezer, 30 * 24)
    assert fetch.await_count == 2
    assert aggregate(hass, entry, "shows_stale") == "0"


async def test_stale_boundary_fires_when_periodic_polling_disabled(
    hass, freezer, monitor
):
    entry, fetch = monitor
    hass.config_entries.async_update_entry(entry, pref_disable_polling=True)
    await start(hass, entry)
    await tick(hass, freezer, 24.5)
    assert aggregate(hass, entry, "shows_stale") == "0"
    await tick(hass, freezer, 25.1)
    assert aggregate(hass, entry, "shows_stale") == "1"
    assert fetch.await_count == 1


async def test_renamed_sensor(hass, monitor, hass_ws_client):
    entry, _ = monitor
    await start(hass, entry)
    ws = await hass_ws_client(hass)
    await ws.send_json_auto_id({"type": WS_SCHEDULE})
    assert (await ws.receive_json())["success"]
    initial = (await ws.receive_json())["event"]["shows"][0]
    registry = er.async_get(hass)
    renamed = "sensor.custom_episode_name"
    registry.async_update_entity(initial["entity_id"], new_entity_id=renamed)
    await hass.async_block_till_done()
    assert hass.states.get(renamed) is not None
    await ws.send_json_auto_id({"type": "ping"})
    messages = []
    while True:
        reply = await ws.receive_json()
        if reply["type"] == "pong":
            break
        messages.append(reply["event"]["shows"][0]["entity_id"])
    assert messages == [renamed]


async def test_native_options_reuse_schedules_and_keep_panel(hass, monitor, severance):
    entry, fetch = monitor
    with patch("custom_components.tv_show_monitor.async_unregister_frontend") as remove:
        await start(hass, entry)
        extra = replace(severance, tvmaze_id=2, canonical_name="Show B")
        assert await _async_replace_shows(hass, entry, (severance, extra))
        assert fetch.await_count == 2
        fetch.reset_mock()
        for step, values in (
            ("remove_show", {"show_id": "2"}),
            ("reminders", {CONF_REMINDER_LEADS: ["15"]}),
        ):
            previous = entry.runtime_data.coordinator
            menu = await hass.config_entries.options.async_init(entry.entry_id)
            form = await hass.config_entries.options.async_configure(
                menu["flow_id"], {"next_step_id": step}
            )
            result = await hass.config_entries.options.async_configure(
                form["flow_id"], values
            )
            assert result["type"] == "create_entry"
            await hass.async_block_till_done(wait_background_tasks=True)
            assert not previous.active
            current = entry.runtime_data.coordinator
            assert current.active and current.shows == (severance,)
            fetch.assert_not_awaited()
            remove.assert_not_called()
        assert current._reminder_leads == (15,)
        assert await hass.config_entries.async_unload(entry.entry_id)
        remove.assert_called_once_with(hass)


async def test_failed_managed_setup_removes_panel(hass, monitor, severance):
    entry, _ = monitor
    await start(hass, entry)
    with (
        patch(
            "custom_components.tv_show_monitor.async_register_frontend",
            side_effect=RuntimeError("test setup failure"),
        ),
        patch(
            "custom_components.tv_show_monitor.management.async_unregister_frontend"
        ) as remove,
    ):
        assert not await _async_replace_shows(hass, entry, (severance,))
        remove.assert_called_once_with(hass)
    assert await hass.config_entries.async_reload(entry.entry_id)


async def test_reminder_stream_advances_after_delivery(hass, monitor, freezer, episode):
    entry, fetch = monitor
    await start(hass, entry)
    # Advancing the clock by 30 minutes at once also runs aiohttp heartbeat
    # timeouts. Exercise the real subscription with an in-process transport.
    ws = MagicMock(subscriptions={})
    ws.user.permissions.check_entity.return_value = True
    websocket_schedule(hass, ws, {"id": 1, "type": WS_SCHEDULE})

    def latest():
        return ws.send_event.call_args.args[1]["shows"][0]["reminder"]

    try:
        assert latest() == {
            "status": "scheduled",
            "at": (T + timedelta(minutes=30)).isoformat(),
            "lead_minutes": 30,
            "episode_id": episode.episode_id,
            "requires_refresh": False,
        }
        await tick(hass, freezer, 0.5)
        assert latest()["status"] == "leads_passed"
        await tick(hass, freezer, 1)
        assert latest()["status"] == "not_scheduled"
        assert ws.send_event.call_count == 3
        assert fetch.await_count == 1
    finally:
        ws.subscriptions.pop(1)()


async def test_reminder_explains_eligibility(hass, monitor, episode):
    entry, _ = monitor
    coordinator = await start(hass, entry)
    state = coordinator._states[216]

    def status(**changes):
        coordinator._states[216] = replace(state, **changes)
        return coordinator.next_reminder(216, T)["status"]

    assert status(last_attempt_successful=False) == "stale"
    assert status(episodes_verified_at=None) == "unverified"
    assert status(unconfirmed_episode_ids=(episode.episode_id,)) == "unconfirmed"
    assert status(episode=None, episodes=()) == "not_scheduled"
    assert status(episode=replace(episode, air_time=""), episodes=()) == "date_only"
    future = replace(episode, air_stamp=(T + timedelta(days=2)).isoformat())
    assert status(episode=future, episodes=()) == "scheduled"
    assert coordinator.next_reminder(216, T)["requires_refresh"]
    coordinator._reminder_leads = ()
    assert status() == "disabled"


async def test_season_release_leads_do_not_evict_daily_events(
    hass, freezer, monitor, episode
):
    """Multiple leads must leave room for events replayable on reload."""
    entry, fetch = monitor
    leads = [360, 120, 60, 30, 15, 5]
    hass.config_entries.async_update_entry(
        entry, options={CONF_REMINDER_LEADS: [str(i) for i in leads]}
    )
    stamp = T + timedelta(hours=13)
    rows = tuple(
        replace(
            episode,
            episode_id=300 + i,
            number=i + 1,
            air_date=stamp.date().isoformat(),
            air_time="08:00",
            air_stamp=stamp.isoformat(),
        )
        for i in range(MAX_UPCOMING_EPISODES)
    )
    fetch.return_value = ShowScheduleInfo("Running", rows[0], None, episode_list=rows)
    today = async_capture_events(hass, EVENT_EPISODE_TODAY)
    reminders = async_capture_events(hass, EVENT_EPISODE_REMINDER)
    airings = async_capture_events(hass, EVENT_EPISODE_AIRING)
    coordinator = await start(hass, entry)
    await tick(hass, freezer, 5)  # Midnight
    assert len(today) == len(rows)
    for lead in leads:
        await tick(hass, freezer, 13 - lead / 60)
    assert len(coordinator.persisted_state(216).delivered_events) <= MAX_EVENT_KEYS
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await tick(hass, freezer, 13)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    for events in (today, airings):
        assert sorted(event.data["episode_id"] for event in events) == [
            row.episode_id for row in rows
        ]
    assert sorted(
        (event.data["episode_id"], event.data["lead_minutes"]) for event in reminders
    ) == sorted((row.episode_id, lead) for row in rows for lead in leads)
    assert (
        len(entry.runtime_data.coordinator.persisted_state(216).delivered_events)
        <= MAX_EVENT_KEYS
    )
