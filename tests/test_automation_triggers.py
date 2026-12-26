"""Exercise integration triggers and Event received against Home Assistant Core."""

import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

from homeassistant.components.labs import async_update_preview_feature
from homeassistant.components.labs.const import LABS_DATA
from homeassistant.components.websocket_api.automation import (
    async_get_triggers_for_target,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import trigger
from homeassistant.helpers.translation import async_get_translations
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.tv_show_monitor.api import TVMazeError
from custom_components.tv_show_monitor.compat import lookup_device
from custom_components.tv_show_monitor.const import (
    AGGREGATE_ID_PREFIX,
    CONF_SHOWS,
    DOMAIN,
    OCCURRENCE_TYPES,
    SHOW_STATUS_OPTIONS,
    ShowScheduleInfo,
)
from custom_components.tv_show_monitor.websocket_api import _async_replace_shows


async def attach(hass, config, action):
    configs = await trigger.async_validate_trigger_config(
        hass, cv.TRIGGER_SCHEMA(config)
    )
    remove = await trigger.async_initialize_triggers(
        hass, configs, action, "automation", "test", logging.getLogger(__name__).log
    )
    assert remove is not None
    return remove


async def test_schedule_automation_discovery_delivery_and_lifecycle(
    hass, freezer, severance, episode
):
    start = datetime(2026, 10, 12, 19, tzinfo=UTC)
    freezer.move_to(start)
    other = replace(severance, tvmaze_id=217, canonical_name="Another Show")
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_SHOWS: [severance.as_dict(), other.as_dict()]}
    )
    entry.add_to_hass(hass)
    client = AsyncMock()
    unscheduled = replace(
        episode, episode_id=300, number=5, air_date="", air_stamp=None
    )
    initial = ShowScheduleInfo(
        "Running", episode, None, episode_list=(episode, unscheduled)
    )
    schedules = {
        216: initial,
        217: ShowScheduleInfo("Running", None, None, episode_list_error="no baseline"),
    }

    async def fetch(show_id):
        response = schedules[show_id]
        if isinstance(response, Exception):
            raise response
        return response

    client.async_get_show_schedule.side_effect = fetch
    assert await async_setup_component(hass, "labs", {})
    if "automation.new_triggers_conditions" in hass.data[LABS_DATA].preview_features:
        await async_update_preview_feature(
            hass, "automation", "new_triggers_conditions", True
        )
    assert await async_setup_component(hass, "automation", {})
    named, generic, filtered = [], [], []

    async def on_named(variables, _context=None):
        named.append(variables["trigger"])

    async def on_generic(variables, _context=None):
        generic.append(variables["trigger"]["to_state"].attributes)

    async def on_filtered(variables, _context=None):
        filtered.append(variables["trigger"])

    async def tick(now):
        freezer.move_to(now)
        async_fire_time_changed(hass, now)
        await hass.async_block_till_done()

    async def refresh():
        await entry.runtime_data.coordinator.async_refresh()
        await hass.async_block_till_done()

    with patch(
        "custom_components.tv_show_monitor.RateLimitedTVMazeClient", return_value=client
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        device = lookup_device(
            hass, (DOMAIN, f"schedule:{entry.entry_id}"), entry.entry_id
        )
        show_device = lookup_device(hass, (DOMAIN, "216"), entry.entry_id)
        event_entity = er.async_get(hass).async_get_entity_id(
            "event", DOMAIN, f"{AGGREGATE_ID_PREFIX}{entry.entry_id}_events"
        )
        assert hass.states.get(event_entity).name == "TV Show Monitor Events"
        assert hass.states.get(event_entity).state == "unknown"
        assert hass.states.get(event_entity).attributes["event_types"] == list(
            OCCURRENCE_TYPES
        )
        keys = {f"{DOMAIN}.{kind}" for kind in OCCURRENCE_TYPES}
        descriptions = await trigger.async_get_all_descriptions(hass)
        assert keys <= descriptions.keys()
        status_selector = descriptions[f"{DOMAIN}.show_status_changed"]["fields"][
            "new_status"
        ]["selector"]["select"]
        assert status_selector["mode"] == "dropdown"
        assert status_selector["options"] == list(SHOW_STATUS_OPTIONS)
        assert descriptions[f"{DOMAIN}.new_episodes_scheduled"]["fields"]["shows"][
            "selector"
        ]["device"]["multiple"]
        for target in (
            {"device_id": device.id},
            {"device_id": show_device.id},
            {"entity_id": event_entity},
        ):
            reachable = await async_get_triggers_for_target(hass, target, True)
            assert keys <= reachable
        assert "event.received" in await async_get_triggers_for_target(
            hass, {"entity_id": event_entity}, True
        )
        labels = await async_get_translations(hass, "en", "triggers", {DOMAIN})
        assert (
            labels[f"component.{DOMAIN}.triggers.episode_starts_airing.name"]
            == "Episode starts airing"
        )
        assert (
            labels[
                f"component.{DOMAIN}.triggers.show_status_changed.fields.new_status.name"
            ]
            == "New status"
        )
        selectors = await async_get_translations(hass, "en", "selector", {DOMAIN})
        assert (
            selectors[f"component.{DOMAIN}.selector.show_status.options.ended"]
            == "Ended (includes cancellations)"
        )
        entity_labels = await async_get_translations(hass, "en", "entity", {DOMAIN})
        assert (
            entity_labels[
                f"component.{DOMAIN}.entity.event.events.state_attributes.event_type.state.new_episodes_scheduled"
            ]
            == "New episodes scheduled"
        )
        remove_named = await attach(
            hass,
            [
                {"trigger": key, "target": {"device_id": device.id}}
                for key in sorted(keys)
            ],
            on_named,
        )
        remove_generic = await attach(
            hass,
            [
                {
                    "trigger": "event.received",
                    "target": {"entity_id": event_entity},
                    "options": {"event_type": list(OCCURRENCE_TYPES)},
                }
            ],
            on_generic,
        )
        remove_filtered = await attach(
            hass,
            [
                {
                    "trigger": f"{DOMAIN}.show_status_changed",
                    "options": {"shows": [show_device.id], "new_status": "ended"},
                }
            ],
            on_filtered,
        )

        # A partial response, a failed refresh, and a new time for a known
        # episode cannot generate a new-schedule notification.
        airing = start + timedelta(hours=2)
        rescheduled = replace(episode, air_stamp=airing.isoformat())
        second = replace(
            unscheduled, air_date=rescheduled.air_date, air_stamp=rescheduled.air_stamp
        )
        third = replace(rescheduled, episode_id=301, number=6)
        schedules[216] = ShowScheduleInfo(
            None, rescheduled, None, episode_list_error="partial"
        )
        await refresh()
        schedules[216] = TVMazeError("offline")
        await refresh()
        assert named == generic == []
        # A first complete schedule for an already-followed show also baselines.
        undated_time = replace(episode, episode_id=400, air_stamp=None)
        schedules[217] = ShowScheduleInfo(
            "Running", None, None, episode_list=(undated_time,)
        )
        schedules[216] = ShowScheduleInfo(
            "Running", rescheduled, None, episode_list=(rescheduled, second, third)
        )
        await refresh()
        await refresh()
        assert [row["event_type"] for row in named] == ["new_episodes_scheduled"]
        assert [ep["episode_id"] for ep in named[0]["episodes"]] == [300, 301]
        assert named[0]["episode_count"] == 2
        assert generic[0]["episode_preview"] == [
            {key: ep[key] for key in ("episode_id", "episode_code", "air_date")}
            for ep in named[0]["episodes"]
        ]
        assert generic[0]["episodes"] == named[0]["episodes"]
        await tick(start + timedelta(hours=1))
        assert len(named) == 1
        await tick(airing)
        for offset in (10, 20, 30):
            await tick(airing + timedelta(milliseconds=offset))
        assert sorted(item["episode_id"] for item in named[1:]) == sorted(
            [
                episode.episode_id,
                300,
                301,
            ]
        )
        assert all(item["occurred_at"] == airing.isoformat() for item in named[1:])

        schedules[217] = replace(schedules[217], show_status="Ended")
        await refresh()
        assert filtered == []
        await tick(airing + timedelta(seconds=1))
        schedules[216] = replace(schedules[216], show_status=None)
        await refresh()
        schedules[216] = replace(schedules[216], show_status="To Be Determined")
        await refresh()
        assert filtered == []
        await tick(airing + timedelta(seconds=2))
        schedules[216] = replace(schedules[216], show_status="Ended")
        await refresh()
        assert [(item["old_status"], item["new_status"]) for item in filtered] == [
            ("To Be Determined", "Ended")
        ]
        assert len(named) == len(generic) == 7
        for occurrence, attributes in zip(named, generic, strict=True):
            assert all(
                attributes[key] == value
                for key, value in occurrence.items()
                if key in attributes
            )
            assert all(
                occurrence[key] == attributes[key]
                for key in ("event_type", "occurred_at", "tvmaze_show_id")
            )

        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        await refresh()
        assert len(named) == len(generic) == 7
        assert await hass.config_entries.async_unload(entry.entry_id)
        await tick(airing + timedelta(hours=1))
        assert len(named) == len(generic) == 7
        remove_named()
        remove_generic()
        remove_filtered()


async def test_rematch_device_filter(hass, freezer, severance):
    freezer.move_to(datetime(2026, 10, 12, 19, tzinfo=UTC))
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SHOWS: [severance.as_dict()]})
    entry.add_to_hass(hass)
    client = AsyncMock()
    state = ShowScheduleInfo("Running", None, None, episode_list=())
    client.async_get_show_schedule.return_value = state
    assert await async_setup_component(hass, "labs", {})
    if "automation.new_triggers_conditions" in hass.data[LABS_DATA].preview_features:
        await async_update_preview_feature(
            hass, "automation", "new_triggers_conditions", True
        )
    assert await async_setup_component(hass, "automation", {})
    old_fired = []
    all_fired = []

    async def filtered(variables, _context=None):
        old_fired.append(variables["trigger"]["tvmaze_show_id"])

    async def all_shows(variables, _context=None):
        all_fired.append(variables["trigger"]["tvmaze_show_id"])

    with patch(
        "custom_components.tv_show_monitor.RateLimitedTVMazeClient", return_value=client
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        reg = dr.async_get(hass)
        before = lookup_device(hass, (DOMAIN, "216"), entry.entry_id)
        off1 = await attach(
            hass,
            [
                {
                    "trigger": f"{DOMAIN}.show_status_changed",
                    "options": {"shows": [before.id]},
                }
            ],
            filtered,
        )
        off2 = await attach(
            hass, [{"trigger": f"{DOMAIN}.show_status_changed"}], all_shows
        )
        client.async_get_show_schedule.return_value = replace(
            state, show_status="To Be Determined"
        )
        await entry.runtime_data.coordinator.async_refresh()
        await hass.async_block_till_done()
        assert old_fired == [216] and all_fired == [216]
        assert await _async_replace_shows(
            hass, entry, (replace(severance, tvmaze_id=217),)
        )
        await hass.async_block_till_done()
        after = lookup_device(hass, (DOMAIN, "217"), entry.entry_id)
        client.async_get_show_schedule.return_value = replace(
            state, show_status="Ended"
        )
        await entry.runtime_data.coordinator.async_refresh()
        await hass.async_block_till_done()
        assert before.id != after.id and reg.async_get(before.id) is None
        assert old_fired == [216] and all_fired == [216, 217]
        off1()
        off3 = await attach(
            hass,
            [
                {
                    "trigger": f"{DOMAIN}.show_status_changed",
                    "options": {"shows": [after.id]},
                }
            ],
            filtered,
        )
        client.async_get_show_schedule.return_value = state
        await entry.runtime_data.coordinator.async_refresh()
        await hass.async_block_till_done()
        assert old_fired == [216, 217] and all_fired == [216, 217, 217]
        off3()
        off2()
        assert await hass.config_entries.async_unload(entry.entry_id)
