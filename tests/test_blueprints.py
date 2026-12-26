"""Validate the optional, manually importable Home Assistant blueprints."""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from homeassistant.setup import async_setup_component

from custom_components.tv_show_monitor.const import (
    EVENT_EPISODE_AIRING,
    EVENT_EPISODE_REMINDER,
    EVENT_EPISODE_TODAY,
    EVENT_STATUS_CHANGED,
)


def test_readme_links_every_notification_blueprint():
    root = Path(__file__).parents[1]
    readme = (root / "README.md").read_text(encoding="utf-8")
    overview = readme.split("## Optional notification automation blueprints")[1].split(
        "###"
    )[0]
    links = re.findall(r"\]\((blueprints/automation/[^)]+\.yaml)\)", overview)
    actual = sorted(
        path.relative_to(root).as_posix()
        for path in (root / "blueprints/automation").glob("*.yaml")
    )
    assert sorted(links) == actual
    assert "Advance reminder" in overview and "Maximum queued runs" in overview


class _BlueprintLoader(yaml.SafeLoader):
    """Parse Home Assistant's !input tag without expanding blueprint inputs."""


def _input(loader: _BlueprintLoader, node: yaml.ScalarNode) -> dict[str, str]:
    return {"blueprint_input": loader.construct_scalar(node)}


_BlueprintLoader.add_constructor("!input", _input)


@pytest.mark.parametrize(
    ("filename", "events"),
    [
        (
            "tv_show_monitor_episode_notification.yaml",
            {"tv_show_monitor_episode_today", "tv_show_monitor_episode_airing"},
        ),
        (
            "tv_show_monitor_schedule_alerts.yaml",
            {"tv_show_monitor_schedule_changed", "tv_show_monitor_status_changed"},
        ),
        (
            "tv_show_monitor_advance_reminder.yaml",
            {"tv_show_monitor_episode_reminder"},
        ),
    ],
)
def test_blueprints_parse_and_use_supported_event_contracts(
    filename: str, events: set[str]
) -> None:
    """Blueprints must remain valid YAML with declared inputs and real event names."""
    path = Path(__file__).parents[1] / "blueprints" / "automation" / filename
    document = yaml.load(path.read_text(encoding="utf-8"), Loader=_BlueprintLoader)

    assert document["blueprint"]["domain"] == "automation"
    inputs = document["blueprint"]["input"]
    assert inputs["notify_entity"]["selector"]["entity"]["filter"][0] == {
        "domain": "notify"
    }
    assert document["actions"][0]["action"] == "notify.send_message"
    assert document["actions"][0]["target"]["entity_id"] == {
        "blueprint_input": "notify_entity"
    }
    assert document["variables"]["selected_show"] == {"blueprint_input": "show_filter"}
    assert document["mode"] == "queued"
    assert document["max"] == {"blueprint_input": "queue_capacity"}
    assert inputs["queue_capacity"]["default"] >= 100
    assert inputs["show_id"]["default"] == 0

    configured_events = set()
    for trigger in document["triggers"]:
        assert trigger["trigger"] == "event"
        event_type = trigger["event_type"]
        if isinstance(event_type, dict):
            input_name = event_type["blueprint_input"]
            assert input_name in inputs
            configured_events.update(
                option["value"]
                for option in inputs[input_name]["selector"]["select"]["options"]
            )
        else:
            configured_events.add(event_type)
    assert configured_events == events


async def run_blueprint(hass, tmp_path, filename, **inputs):
    """Load the published YAML through Core's blueprint and automation engines."""
    hass.config.config_dir = str(tmp_path)
    name = f"tv_show_monitor_{filename}.yaml"
    path = tmp_path / "blueprints" / "automation" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        (Path(__file__).parents[1] / "blueprints" / "automation" / name).read_bytes()
    )
    gate = asyncio.Event()
    calls = []

    async def collect(call):
        calls.append(call.data["message"])
        await gate.wait()

    hass.services.async_register("notify", "send_message", collect)
    config = {
        "alias": "Collector",
        "use_blueprint": {
            "path": name,
            "input": {"notify_entity": "notify.test_destination", **inputs},
        },
    }
    assert await async_setup_component(hass, "automation", {"automation": [config]})
    await hass.async_block_till_done()
    assert hass.states.is_state("automation.collector", "on")
    return gate, calls


def send(hass, kind, i, *, show_id=None):
    hass.bus.async_fire(
        kind,
        {
            "tvmaze_show_id": show_id or i + 1,
            "show_name": f"Show {show_id or i + 1}",
            "episode_name": f"Pilot {i}",
            "episode_code": f"S01E{i + 1:02}",
            "air_stamp": (datetime.now(UTC) - timedelta(hours=6)).isoformat(),
            "lead_minutes": 30,
            "old_status": "Running",
            "new_status": "Ended",
        },
    )


@pytest.mark.parametrize(
    ("filename", "event_type"),
    [
        ("episode_notification", EVENT_EPISODE_TODAY),
        ("advance_reminder", EVENT_EPISODE_REMINDER),
        ("schedule_alerts", EVENT_STATUS_CHANGED),
    ],
)
@pytest.mark.parametrize("size", [1, 25, 30, 50])
async def test_blueprint_delivery_under_load(
    hass, tmp_path, caplog, filename, event_type, size
):
    gate, calls = await run_blueprint(hass, tmp_path, filename)
    try:
        for i in range(size):
            send(hass, event_type, i)
        for _ in range(15):
            await asyncio.sleep(0)
    finally:
        gate.set()
    await hass.async_block_till_done()
    assert len(set(calls)) == len(calls) == size
    assert "maximum number of runs exceeded" not in caplog.text.lower()


@pytest.mark.parametrize(
    ("filename", "event_type"),
    [
        ("episode_notification", EVENT_EPISODE_TODAY),
        ("advance_reminder", EVENT_EPISODE_REMINDER),
    ],
)
async def test_blueprint_full_season_release(hass, tmp_path, filename, event_type):
    """The queue must hold a whole season for a single show under a slow receiver."""
    gate, calls = await run_blueprint(hass, tmp_path, filename, show_id=216)
    try:
        for i in range(128):
            send(hass, event_type, i, show_id=216)
        for _ in range(15):
            await asyncio.sleep(0)
    finally:
        gate.set()
    await hass.async_block_till_done()
    assert len(set(calls)) == len(calls) == 128


async def test_blueprint_limits_and_recovery_messages(hass, tmp_path, freezer, caplog):
    freezer.move_to(datetime(2026, 10, 12, 22, tzinfo=UTC))
    await hass.config.async_set_time_zone("Europe/Dublin")
    gate, calls = await run_blueprint(
        hass,
        tmp_path,
        "episode_notification",
        event_type=EVENT_EPISODE_AIRING,
        show_id=216,
        queue_capacity=4,
    )
    try:
        send(hass, EVENT_EPISODE_AIRING, 20, show_id=2)
        for i in range(5):
            send(hass, EVENT_EPISODE_AIRING, i, show_id=216)
        for _ in range(15):
            await asyncio.sleep(0)
    finally:
        gate.set()
    await hass.async_block_till_done()
    assert len(set(calls)) == len(calls) == 4
    assert all(
        "Show 216" in msg and "17:00 on 12 Oct 2026" in msg and "airing now" not in msg
        for msg in calls
    )
    assert "maximum number of runs exceeded" in caplog.text.lower()
