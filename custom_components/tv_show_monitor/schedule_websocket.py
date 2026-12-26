"""Authenticated schedule data shared by the viewer and Lovelace card."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.components.websocket_api.connection import ActiveConnection
from homeassistant.components.websocket_api.decorators import (
    async_response,
    require_admin,
    websocket_command,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)

from .compat import vol
from .const import DOMAIN, RECENT_DAYS, ShowUpdateResult
from .coordinator import TVShowMonitorCoordinator
from .query import show_entity_id
from .schedule import (
    actionable_episodes,
    cached_episodes,
    episode_order,
    episode_stamp,
    local_date,
    schedule_freshness,
)

WS_SCHEDULE = f"{DOMAIN}/subscribe_schedule"
WS_DETAILS = f"{DOMAIN}/show_details"
WS_REFRESH = f"{DOMAIN}/refresh"
_SIGNAL = f"{DOMAIN}_schedule_updated"


@callback
def async_schedule_changed(hass: HomeAssistant) -> None:
    """Notify subscribers after a cache, time boundary, or entry lifecycle change."""
    async_dispatcher_send(hass, _SIGNAL)


@callback
def async_register_schedule_commands(hass: HomeAssistant) -> None:
    """Register schedule commands alongside the management API."""
    websocket_api.async_register_command(hass, websocket_schedule)
    websocket_api.async_register_command(hass, websocket_details)
    websocket_api.async_register_command(hass, websocket_refresh)


@callback
def _coordinator(hass: HomeAssistant) -> TVShowMonitorCoordinator | None:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            coordinator: TVShowMonitorCoordinator = entry.runtime_data.coordinator
            return coordinator if coordinator.active else None
    return None


@websocket_command({vol.Required("type"): WS_SCHEDULE})
def websocket_schedule(
    hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
) -> None:
    """Send an initial schedule and updates without recording episode payloads."""
    message_id = msg["id"]
    registry = er.async_get(hass)
    # Multiple shows can air at the same instant. Coalesce changes on that turn
    # of the event loop so each client receives one snapshot.
    pending = False

    @callback
    def send() -> None:
        nonlocal pending
        pending = False
        if message_id not in connection.subscriptions:
            return
        coordinator = _coordinator(hass)
        if coordinator is None:
            connection.send_event(message_id, {"available": False})
            return
        now = datetime.now(UTC)
        shows = []
        for result in coordinator.data.values():
            entity_id = show_entity_id(registry, result.show.tvmaze_id)
            if entity_id and connection.user.permissions.check_entity(
                entity_id, POLICY_READ
            ):
                shows.append(_show_payload(coordinator, result, entity_id, now))
        connection.send_event(
            message_id,
            {"available": True, "time_zone": coordinator.zone.key, "shows": shows},
        )

    @callback
    def schedule_send() -> None:
        nonlocal pending
        if not pending:
            pending = True
            hass.loop.call_soon(send)

    connection.subscriptions[message_id] = async_dispatcher_connect(
        hass, _SIGNAL, schedule_send
    )
    connection.send_result(message_id)
    send()


@websocket_command(
    {
        vol.Required("type"): WS_DETAILS,
        vol.Required("show_id"): vol.All(int, vol.Range(min=1)),
    }
)
def websocket_details(
    hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return one followed show's cached description to readers of its sensor."""
    coordinator = _coordinator(hass)
    show_id = msg["show_id"]
    entity_id = show_entity_id(er.async_get(hass), show_id)
    if (
        coordinator is None
        or entity_id is None
        or not connection.user.permissions.check_entity(entity_id, POLICY_READ)
        or (result := coordinator.data.get(show_id)) is None
    ):
        connection.send_error(msg["id"], "unknown_show", "This show is unavailable")
        return
    connection.send_result(msg["id"], {"summary": result.state.summary})


@require_admin
@websocket_command({vol.Required("type"): WS_REFRESH})
@async_response
async def websocket_refresh(
    hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
) -> None:
    """Use Home Assistant's coalesced coordinator refresh for the viewer."""
    coordinator = _coordinator(hass)
    if coordinator is None:
        connection.send_error(msg["id"], "not_loaded", "TV Show Monitor is unavailable")
        return
    await coordinator.async_request_refresh()
    connection.send_result(msg["id"])


def _show_payload(
    coordinator: TVShowMonitorCoordinator,
    result: ShowUpdateResult,
    entity_id: str,
    now: datetime,
) -> dict[str, Any]:
    show, state = result.show, result.state
    zone = coordinator.zone
    interval = coordinator.poll_interval
    freshness = schedule_freshness(state, now, interval, zone)
    oldest = now.astimezone(zone).date() - timedelta(days=RECENT_DAYS - 1)
    episodes = []
    if freshness != "unavailable":
        eligible = {ep.episode_id for ep in actionable_episodes(state)}
        for episode in sorted(
            cached_episodes(state), key=lambda item: episode_order(item, zone)
        ):
            day = local_date(episode, zone)
            if day is None or day < oldest:
                continue
            absolute = episode_stamp(episode)
            episodes.append(
                {
                    "id": episode.episode_id,
                    "confirmed": episode.episode_id
                    not in state.unconfirmed_episode_ids,
                    "eligible": episode.episode_id in eligible,
                    "name": episode.name,
                    "season": episode.season,
                    "number": episode.number,
                    "type": episode.episode_type,
                    "date": day.isoformat(),
                    "stamp": absolute.isoformat() if absolute else None,
                    "runtime": episode.runtime,
                    "url": episode.url,
                }
            )
    return {
        "id": show.tvmaze_id,
        "name": show.canonical_name,
        "label": show.label,
        "url": show.show_url,
        "entity_id": entity_id,
        "image": state.show_image_url,
        "status": state.show_status,
        "network": state.network_name,
        "web_channel": state.web_channel_name,
        "ended_date": state.ended_date,
        "freshness": freshness,
        "verified_at": state.episodes_verified_at,
        "last_successful_update": state.last_successful_update,
        "truncated": state.episodes_truncated,
        "reminder": coordinator.next_reminder(show.tvmaze_id, now),
        "episodes": episodes,
    }
