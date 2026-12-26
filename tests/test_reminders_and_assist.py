"""Verify automation events, the native Assist API and the response action."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.tv_show_monitor.const import (
    CONF_REMINDER_LEADS,
    CONF_SHOWS,
    DOMAIN,
    EVENT_EPISODE_AIRING,
    EVENT_EPISODE_REMINDER,
    EVENT_SCHEDULE_CHANGED,
    ShowScheduleInfo,
)
from custom_components.tv_show_monitor.query import SERVICE_QUERY, show_entity_id


async def test_multiple_advance_reminders_use_real_ha_timers(
    hass, freezer, severance, episode
):
    start = datetime(2026, 10, 12, 18, tzinfo=UTC)
    freezer.move_to(start)
    special = replace(
        episode, episode_id=999, number=None, episode_type="significant_special"
    )
    date_only = replace(special, episode_id=1000, air_time="")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SHOWS: [severance.as_dict()]},
        options={CONF_REMINDER_LEADS: ["60", "15"]},
    )
    entry.add_to_hass(hass)
    events = async_capture_events(hass, EVENT_EPISODE_REMINDER)
    client = AsyncMock()
    complete = ShowScheduleInfo(
        "Running", episode, None, episode_list=(episode, special, date_only)
    )
    client.async_get_show_schedule.return_value = complete

    async def tick(minutes):
        freezer.move_to(start + timedelta(minutes=minutes))
        async_fire_time_changed(hass, datetime.now(UTC))
        await hass.async_block_till_done()

    with patch(
        "custom_components.tv_show_monitor.RateLimitedTVMazeClient", return_value=client
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await tick(60)
        assert sorted(
            (event.data["episode_id"], event.data["lead_minutes"]) for event in events
        ) == [(999, 60), (episode.episode_id, 60)]
        await tick(80)
        client.async_get_show_schedule.return_value = replace(
            complete,
            episode_list=None,
            episode_list_error="simulated incomplete data",
        )
        assert await hass.config_entries.async_reload(entry.entry_id)
        await tick(105)
        assert len(events) == 2
        client.async_get_show_schedule.return_value = complete
        await entry.runtime_data.coordinator.async_refresh()
        await tick(106)
        assert len(events) == 2  # A missed lead time is not replayed after recovery.
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_llm_discovery_permissions_execution_and_lifecycle(
    hass,
    hass_admin_user,
    freezer,
    severance,
    episode,
):
    freezer.move_to("2026-10-12T19:00:00+00:00")
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "conversation", {})
    await hass.config.async_set_time_zone("Europe/Dublin")
    second_show = replace(severance, tvmaze_id=2, canonical_name="Hidden title")
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_SHOWS: [severance.as_dict(), second_show.as_dict()]}
    )
    entry.add_to_hass(hass)
    client = AsyncMock()
    client.async_get_show_schedule.return_value = ShowScheduleInfo(
        "Running", episode, None, episode_list=(episode,)
    )
    context = Context(user_id=hass_admin_user.id)
    llm_context = llm.LLMContext(
        platform="conversation",
        context=context,
        language="en",
        assistant="conversation",
        device_id=None,
    )
    assert DOMAIN not in {api.id for api in llm.async_get_apis(hass)}
    with patch(
        "custom_components.tv_show_monitor.RateLimitedTVMazeClient", return_value=client
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        registry = er.async_get(hass)
        async_expose_entity(hass, "conversation", show_entity_id(registry, 216), True)
        async_expose_entity(hass, "conversation", show_entity_id(registry, 2), False)
        assert DOMAIN in {api.id for api in llm.async_get_apis(hass)}
        api = await llm.async_get_api(hass, DOMAIN, llm_context)
        assert [tool.name for tool in api.tools] == ["tv_show_monitor__schedule"]
        name = api.tools[0].name

        payload = await api.async_call_tool(llm.ToolInput(name, {"period": "tonight"}))
        # Newer Core returns a ToolResult wrapping the same response.
        payload = getattr(payload, "data", payload)
        assert payload["matched_shows"] == 1
        assert payload["coverage"]["fresh"] == 1
        assert [item["show_id"] for item in payload["results"]] == [216]
        assert payload["results"][0]["episode_id"] == episode.episode_id
        assert payload["results"][0]["airing_time"] == "2026-10-12T21:00:00+01:00"
        with pytest.raises(HomeAssistantError, match="Invalid schedule query"):
            await api.async_call_tool(llm.ToolInput(name, {"limit": 999}))
        with pytest.raises(HomeAssistantError, match="integers"):
            await api.async_call_tool(llm.ToolInput(name, {"days": True}))
        service_result = await hass.services.async_call(
            DOMAIN,
            SERVICE_QUERY,
            {"period": "next", "show_id": 2},
            blocking=True,
            return_response=True,
            context=context,
        )
        assert service_result["results"][0]["show"] == "Hidden title"
        assert client.async_get_show_schedule.await_count == 2

        assert await hass.config_entries.async_reload(entry.entry_id)
        with pytest.raises(HomeAssistantError, match="currently unavailable"):
            await api.async_call_tool(llm.ToolInput(name, {}))
        assert await llm.async_get_api(hass, DOMAIN, llm_context)
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert DOMAIN not in {api.id for api in llm.async_get_apis(hass)}
        assert not hass.services.has_service(DOMAIN, SERVICE_QUERY)


async def test_reschedule_replaces_deadlines_and_cancels_missing_secondary_episode(
    hass,
    freezer,
    severance,
    episode,
):
    start = datetime(2026, 10, 12, 19, tzinfo=UTC)
    freezer.move_to(start)
    special = replace(
        episode,
        episode_id=999,
        number=None,
        air_stamp=(start + timedelta(minutes=45)).isoformat(),
    )
    rescheduled = replace(
        episode, air_stamp=(start + timedelta(minutes=70)).isoformat()
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SHOWS: [severance.as_dict()]},
        options={CONF_REMINDER_LEADS: ["30"]},
    )
    entry.add_to_hass(hass)
    client = AsyncMock()
    client.async_get_show_schedule.side_effect = [
        ShowScheduleInfo("Running", episode, None, episode_list=(special, episode)),
        ShowScheduleInfo("Running", rescheduled, None, episode_list=(rescheduled,)),
    ]
    reminders = async_capture_events(hass, EVENT_EPISODE_REMINDER)
    airings = async_capture_events(hass, EVENT_EPISODE_AIRING)
    changes = async_capture_events(hass, EVENT_SCHEDULE_CHANGED)

    async def tick(minutes):
        freezer.move_to(start + timedelta(minutes=minutes))
        async_fire_time_changed(hass, datetime.now(UTC))
        await hass.async_block_till_done()

    with patch(
        "custom_components.tv_show_monitor.RateLimitedTVMazeClient", return_value=client
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await tick(10)
        await entry.runtime_data.coordinator.async_refresh()
        await tick(30)
        assert reminders == []
        assert [event.data["change_type"] for event in changes] == ["rescheduled"]
        await tick(40)
        assert [event.data["episode_id"] for event in reminders] == [episode.episode_id]
        await tick(60)
        assert airings == []
        await tick(70)
        assert [event.data["episode_id"] for event in airings] == [episode.episode_id]
        assert await hass.config_entries.async_unload(entry.entry_id)
