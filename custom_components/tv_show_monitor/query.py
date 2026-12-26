"""Read-only cached schedule queries for Home Assistant automations and Assist."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components.homeassistant.exposed_entities import async_should_expose
from homeassistant.core import (
    Context,
    HomeAssistant,
    ServiceCall,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .compat import vol
from .const import DOMAIN, RECENT_DAYS, ShowUpdateResult
from .coordinator import TVShowMonitorCoordinator
from .schedule import (
    actionable_episodes,
    awaiting_schedule,
    cached_episodes,
    episode_order,
    episode_stamp,
    has_aired,
    local_date,
    schedule_freshness,
)

SERVICE_QUERY = "query_schedule"
QUERY_MODES = ("today", "tonight", "upcoming", "next", "recent", "awaiting", "ended")
QUERY_SCHEMA = vol.Schema(
    {
        vol.Optional(
            "period",
            default="upcoming",
            description="today, tonight (18:00 to midnight), upcoming, next, recent, awaiting or ended",
        ): vol.In(QUERY_MODES),
        vol.Optional(
            "days",
            description="Number of local calendar days. Upcoming defaults to seven. Recent and ended cover at most seven.",
        ): vol.All(int, vol.Range(min=1, max=30)),
        vol.Optional(
            "show", description="Exact name of a followed show, case-insensitive"
        ): vol.All(str, vol.Length(min=1, max=120)),
        vol.Optional(
            "show_id",
            description="TVmaze ID of a followed show. Use this for duplicate titles.",
        ): vol.All(int, vol.Range(min=1)),
        vol.Optional(
            "limit",
            default=12,
            description="Maximum matching episodes or shows to return",
        ): vol.All(int, vol.Range(min=1, max=25)),
    }
)


@callback
def show_entity_id(registry: er.EntityRegistry, show_id: int) -> str | None:
    """Resolve the current entity ID, including user renames."""
    return registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_{show_id}_next_episode"
    )


async def async_query_schedule(
    hass: HomeAssistant,
    coordinator: TVShowMonitorCoordinator,
    arguments: dict[str, Any],
    context: Context | None,
    *,
    assistant: str | None = None,
) -> dict[str, Any]:
    """Query only shows that the caller can read or that Assist can access."""
    if not coordinator.active:
        raise HomeAssistantError("TV Show Monitor is currently unavailable")
    user = None
    if context is not None and context.user_id is not None:
        user = await hass.auth.async_get_user(context.user_id)
        if user is None or not user.is_active:
            raise HomeAssistantError("The requesting user is unavailable")
    if not coordinator.active:
        raise HomeAssistantError("TV Show Monitor is currently unavailable")
    registry = er.async_get(hass)
    visible = []
    for result in coordinator.data.values():
        entity_id = show_entity_id(registry, result.show.tvmaze_id)
        if entity_id is None:
            continue
        if user is not None and not user.permissions.check_entity(
            entity_id, POLICY_READ
        ):
            continue
        if assistant is not None and (
            hass.states.get(entity_id) is None
            or not async_should_expose(hass, assistant, entity_id)
        ):
            continue
        visible.append(result)
    return _query(coordinator, visible, arguments)


def _query(
    coordinator: TVShowMonitorCoordinator,
    visible: list[ShowUpdateResult],
    arguments: dict[str, Any],
) -> dict[str, Any]:
    now = datetime.now(UTC)
    zone = coordinator.zone
    today = now.astimezone(zone).date()
    period = arguments["period"]
    title = arguments.get("show", "").strip()
    show_id = arguments.get("show_id")
    days = arguments.get("days", RECENT_DAYS)
    limit = arguments["limit"]
    if any(type(value) is not int for value in (days, limit)) or (
        show_id is not None and type(show_id) is not int
    ):
        raise HomeAssistantError("Days, limit and show ID must be integers")
    if "show" in arguments and (not title or show_id is not None):
        raise HomeAssistantError(
            "Supply either one nonempty show title or one TVmaze ID"
        )
    if "days" in arguments and period not in {"upcoming", "recent", "ended"}:
        raise HomeAssistantError("Days applies to upcoming, recent and ended queries")
    if period in {"recent", "ended"} and days > RECENT_DAYS:
        raise HomeAssistantError(
            f"Recent and ended queries support up to {RECENT_DAYS} days"
        )
    if show_id is not None:
        visible = [result for result in visible if result.show.tvmaze_id == show_id]
    if title:
        visible = [
            result
            for result in visible
            if title.casefold() == result.show.canonical_name.casefold()
        ]
        if len(visible) > 1:
            raise HomeAssistantError(
                "Several exposed shows have this title. Use a TVmaze show ID."
            )

    start = today - timedelta(days=days - 1) if period in {"recent", "ended"} else today
    end = today + timedelta(days=days if period == "upcoming" else 1)
    coverage = dict.fromkeys(("fresh", "stale", "unverified", "unavailable"), 0)
    ranked: list[tuple[tuple[date, datetime, int, int], dict[str, Any]]] = []
    truncated = False
    poll_interval = coordinator.update_interval or timedelta(hours=24)
    for show, state in ((result.show, result.state) for result in visible):
        freshness = schedule_freshness(state, now, poll_interval, zone)
        coverage[freshness] += 1
        truncated |= state.episodes_truncated
        if freshness == "unavailable" or not state.has_successful_value:
            continue
        info = {
            "show": show.canonical_name,
            "show_id": show.tvmaze_id,
            "show_status": state.show_status,
            "schedule_freshness": freshness,
            "verified_at": state.episodes_verified_at,
        }
        if period in {"awaiting", "ended"}:
            if (
                period == "awaiting"
                and freshness == "fresh"
                and awaiting_schedule(state, now, zone)
            ):
                ranked.append(((today, now, show.tvmaze_id, 0), info))
            if period == "ended" and state.show_status == "Ended" and state.ended_date:
                try:
                    ended = date.fromisoformat(state.ended_date)
                except ValueError:
                    continue
                if start <= ended < end:
                    ranked.append(
                        (
                            (ended, now, show.tvmaze_id, 0),
                            {**info, "ended_date": ended.isoformat()},
                        )
                    )
            continue

        episodes = (
            actionable_episodes(state)
            if period in {"next", "upcoming"}
            else cached_episodes(state)
        )
        for episode in episodes:
            if episode.episode_id in state.unconfirmed_episode_ids:
                continue
            day = local_date(episode, zone)
            if day is None or (period != "next" and not start <= day < end):
                continue
            aired = has_aired(episode, now, zone)
            if (period == "recent" and not aired) or (
                period in {"upcoming", "next"} and aired
            ):
                continue
            stamp = episode_stamp(episode)
            local = stamp.astimezone(zone) if stamp is not None else None
            if period == "tonight" and (local is None or local.hour < 18):
                continue
            day_key, stamp_key, episode_id = episode_order(episode, zone)
            ranked.append(
                (
                    (day_key, stamp_key, show.tvmaze_id, episode_id),
                    {
                        **info,
                        "episode_id": episode.episode_id,
                        "episode_name": episode.name,
                        "season": episode.season,
                        "episode_number": episode.number,
                        "episode_type": episode.episode_type,
                        "airing_date": day.isoformat(),
                        "airing_time": local.isoformat() if local else None,
                        "timing": "exact" if local else "date_only",
                        "aired": aired,
                    },
                )
            )
    ranked.sort(key=lambda item: item[0], reverse=period in {"recent", "ended"})
    effective_limit = 1 if period == "next" else limit
    return {
        "period": period,
        "time_zone": zone.key,
        "from_date": start.isoformat() if period not in {"next", "awaiting"} else None,
        "through_date": (end - timedelta(days=1)).isoformat()
        if period not in {"next", "awaiting"}
        else None,
        "coverage": coverage,
        "matched_shows": len(visible),
        "results_truncated": len(ranked) > effective_limit or truncated,
        "results": [row for _, row in ranked[:effective_limit]],
    }


@callback
def async_register_query_action(
    hass: HomeAssistant, coordinator: TVShowMonitorCoordinator
) -> None:
    """Register a native response action with the same query schema."""

    async def handle(call: ServiceCall) -> dict[str, Any]:
        return await async_query_schedule(
            hass, coordinator, dict(call.data), call.context
        )

    hass.services.async_register(
        DOMAIN,
        SERVICE_QUERY,
        handle,
        schema=QUERY_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
