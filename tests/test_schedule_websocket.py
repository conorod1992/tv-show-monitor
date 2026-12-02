"""Verify schedule subscriptions and detail permissions through real HA WebSockets."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tv_show_monitor.api import TVMazeClient
from custom_components.tv_show_monitor.const import CONF_SHOWS, DOMAIN, ShowScheduleInfo
from custom_components.tv_show_monitor.schedule_websocket import (
    WS_DETAILS,
    WS_REFRESH,
    WS_SCHEDULE,
)
from custom_components.tv_show_monitor.websocket_api import WS_CONFIG

from .test_api import FakeResponse, FakeSession


async def test_description_from_existing_show_request_is_plain_text():
    client = TVMazeClient(
        FakeSession(
            FakeResponse(
                payload={
                    "id": 216,
                    "name": "Severance",
                    "summary": "<p>Text &amp; <strong>detail</strong></p><script>hidden</script><p>A second line.</p>",
                }
            )
        )
    )
    assert (
        await client.async_get_show_schedule(216)
    ).summary == "Text & detail A second line."


async def test_read_only_schedule_stream_survives_reload(
    hass, hass_ws_client, hass_read_only_access_token, severance, episode
):
    await hass.config.async_set_time_zone("Europe/Dublin")
    next_release = datetime.now(UTC) + timedelta(days=1, minutes=30)
    episode = replace(
        episode,
        air_date=next_release.astimezone(ZoneInfo("Europe/Dublin")).date().isoformat(),
        air_stamp=next_release.isoformat(),
    )
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SHOWS: [severance.as_dict()]})
    entry.add_to_hass(hass)
    sample = ShowScheduleInfo(
        "Running",
        episode,
        None,
        episode_list=(episode, replace(episode, episode_id=999, air_time="")),
        summary="The description",
    )
    client = AsyncMock()
    client.async_get_show_schedule.side_effect = [
        sample,
        replace(sample, summary="Updated description"),
    ]
    with patch(
        "custom_components.tv_show_monitor.RateLimitedTVMazeClient", return_value=client
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        ws = await hass_ws_client(hass, access_token=hass_read_only_access_token)
        await ws.send_json_auto_id({"type": WS_SCHEDULE})
        assert (await ws.receive_json())["success"]
        event = (await ws.receive_json())["event"]
        assert event["available"]
        assert event["time_zone"] == "Europe/Dublin"
        row = event["shows"][0]
        assert row["entity_id"] == "sensor.severance_next_episode"
        assert row["freshness"] == "fresh"
        assert [item["id"] for item in row["episodes"]] == [episode.episode_id, 999]
        assert row["episodes"][1]["stamp"] is None
        assert "summary" not in row

        for command in (WS_REFRESH, WS_CONFIG):
            await ws.send_json_auto_id({"type": command})
            assert (await ws.receive_json())["error"]["code"] == "unauthorized"
        await ws.send_json_auto_id({"type": WS_DETAILS, "show_id": 216})
        assert (await ws.receive_json())["result"] == {"summary": "The description"}
        assert client.async_get_show_schedule.await_count == 1
        await hass.config.async_update(time_zone="America/New_York")
        localized = (await ws.receive_json())["event"]
        assert localized["time_zone"] == "America/New_York"

        assert await hass.config_entries.async_reload(entry.entry_id)
        first = (await ws.receive_json())["event"]
        restored = first if first["available"] else (await ws.receive_json())["event"]
        assert restored["available"]
        assert restored["shows"][0]["entity_id"] == row["entity_id"]
        await ws.send_json_auto_id({"type": WS_DETAILS, "show_id": 216})
        assert (await ws.receive_json())["result"] == {"summary": "Updated description"}
        assert client.async_get_show_schedule.await_count == 2
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert (await ws.receive_json())["event"] == {"available": False}
