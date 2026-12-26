"""Exercise opt-in calendar entities through Home Assistant and the cache."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.tv_show_monitor.calendar import ShowCalendar
from custom_components.tv_show_monitor.const import (
    CONF_CALENDARS,
    CONF_SHOWS,
    DOMAIN,
    ShowScheduleInfo,
    calendar_ids,
)
from custom_components.tv_show_monitor.websocket_api import _async_replace_shows
from tests.test_import_review import options

NOW = datetime(2026, 10, 12, 19, tzinfo=UTC)


@pytest.fixture
async def library(hass, freezer, severance, episode):
    freezer.move_to(NOW)
    await hass.config.async_set_time_zone("UTC")
    hidden = replace(severance, tvmaze_id=2, canonical_name="Unselected show")
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_SHOWS: [severance.as_dict(), hidden.as_dict()]}
    )
    entry.add_to_hass(hass)
    date_only = replace(episode, episode_id=11, name="No time", air_time="")
    simultaneous = replace(episode, episode_id=22, name="Double bill", runtime=None)

    async def fetch(sid):
        if sid == 216:
            return ShowScheduleInfo(
                "Running",
                episode,
                None,
                episode_list=(episode, date_only, simultaneous),
            )
        return ShowScheduleInfo(
            "Running",
            None,
            None,
            episode_list=(replace(episode, name="Private episode"),),
        )

    client = AsyncMock()
    client.async_get_show_schedule.side_effect = fetch
    with patch(
        "custom_components.tv_show_monitor.RateLimitedTVMazeClient", return_value=client
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        client.async_get_show_schedule.reset_mock()
        yield entry, client.async_get_show_schedule
        await hass.config_entries.async_unload(entry.entry_id)


async def select(hass, entry, ids):
    form = await options(hass, entry, "calendars")
    result = await hass.config_entries.options.async_configure(
        form["flow_id"], {CONF_CALENDARS: ids}
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done(wait_background_tasks=True)


def calendar_entity(hass, show_id=216):
    return er.async_get(hass).async_get_entity_id(
        "calendar", DOMAIN, f"{DOMAIN}_{show_id}_calendar"
    )


async def test_calendar_scope_and_read_only_service(hass, library):
    entry, fetch = library
    assert not calendar_entity(hass) and not calendar_entity(hass, 2)
    await select(hass, entry, ["216"])
    entity_id = calendar_entity(hass)
    assert entity_id and not calendar_entity(hass, 2)
    state = hass.states.get(entity_id)
    assert state.state == "on"
    assert state.attributes["all_day"]
    # Core omits supported_features when no write operations are exposed.
    assert not state.attributes.get("supported_features")
    assert not er.async_get(hass).async_get(entity_id).supported_features
    response = await hass.services.async_call(
        "calendar",
        "get_events",
        {
            "entity_id": entity_id,
            "start_date_time": NOW.isoformat(),
            "end_date_time": (NOW + timedelta(days=1)).isoformat(),
        },
        blocking=True,
        return_response=True,
    )
    events = response[entity_id]["events"]
    assert len(events) == 3
    assert events[0]["start"] == "2026-10-12" and events[0]["end"] == "2026-10-13"
    assert all(
        "TVmaze #216" in row["description"] and "fresh" in row["description"]
        for row in events
    )
    assert "Private episode" not in repr(response)
    await select(hass, entry, [])
    assert not calendar_entity(hass)
    assert hass.states.get(entity_id) is None
    fetch.assert_not_awaited()


async def test_removal_and_rematch_do_not_transfer_calendar(hass, library, severance):
    entry, _ = library
    await select(hass, entry, ["216"])
    registry = er.async_get(hass)
    old_device = registry.async_get(calendar_entity(hass)).device_id
    substitute = replace(severance, tvmaze_id=7)
    assert await _async_replace_shows(hass, entry, (substitute,))
    assert not calendar_entity(hass, 7) and not calendar_entity(hass)
    assert not dr.async_get(hass).async_get(old_device)
    assert entry.options[CONF_CALENDARS] == []
    assert await _async_replace_shows(hass, entry, (severance, substitute))
    assert not calendar_entity(hass)


async def test_simultaneous_events_zone_change_and_boundaries(
    hass, library, severance, freezer
):
    entry, fetch = library
    entity = ShowCalendar(entry.runtime_data.coordinator, severance)
    start = NOW + timedelta(hours=1)
    events = await entity.async_get_events(hass, start, start + timedelta(minutes=10))
    assert len(events) == len({row.uid for row in events}) == 3
    assert events[0].start == date(2026, 10, 12)
    assert events[0].end == date(2026, 10, 13)
    assert events[1].start == events[2].start == start
    assert {row.end - row.start for row in events[1:]} == {
        timedelta(minutes=52),
        timedelta(hours=1),
    }
    assert len(await entity.async_get_events(hass, NOW, start)) == 1
    assert (
        len(
            await entity.async_get_events(
                hass, start + timedelta(hours=1), start + timedelta(hours=2)
            )
        )
        == 1
    )
    await hass.config.async_set_time_zone("Asia/Tokyo")
    await hass.async_block_till_done()
    local = await entity.async_get_events(hass, start, start + timedelta(hours=1))
    assert len(local) == 2 and local[0].start_datetime_local.day == 13
    assert entity.event.start == start
    await select(hass, entry, ["216"])
    current = calendar_entity(hass)
    assert hass.states.get(current).state == "off"
    for hour, expected in ((1, "on"), (2, "off")):
        at = NOW + timedelta(hours=hour)
        freezer.move_to(at)
        async_fire_time_changed(hass, at)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(current).state == expected
    fetch.assert_not_awaited()


async def test_all_day_calendar_uses_dst_and_excludes_withdrawals(
    hass, library, severance, episode
):
    entry, _ = library
    await hass.config.async_set_time_zone("Europe/Dublin")
    await hass.async_block_till_done()
    coordinator = entry.runtime_data.coordinator
    result = coordinator.data[216]
    date_only = replace(episode, air_date="2026-10-25", air_time="")
    withdrawn = replace(episode, episode_id=53)
    coordinator.data[216] = replace(
        result,
        state=replace(
            result.state,
            episode=None,
            episodes=(withdrawn, date_only),
            unconfirmed_episode_ids=(53,),
            episodes_truncated=True,
        ),
    )
    entity = ShowCalendar(coordinator, severance)
    [event] = await entity.async_get_events(hass, NOW, NOW + timedelta(days=30))
    assert event.end_datetime_local.astimezone(
        UTC
    ) - event.start_datetime_local.astimezone(UTC) == timedelta(hours=25)
    assert "partial" in event.description and "stale" in event.description


@pytest.mark.parametrize("value", ["all", "216", [216], ["216", "invalid"], None])
def test_bad_calendar_option_fails_closed(value):
    assert not calendar_ids({CONF_CALENDARS: value})
