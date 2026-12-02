"""Selectable Home Assistant LLM API for cached television schedules."""

# mypy: warn-unused-ignores=False

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm

from .compat import vol
from .const import DOMAIN
from .coordinator import TVShowMonitorCoordinator
from .query import QUERY_SCHEMA, async_query_schedule


class ScheduleTool(llm.Tool):
    """Read the schedule of followed shows the user has exposed to Assist."""

    name = "tv_show_monitor__schedule"
    title = "Query TV show schedule"
    integration = DOMAIN
    description = (
        "Look up cached TVmaze episodes for followed TV shows exposed to Assist. "
        "Use today, tonight, upcoming, next, recent, awaiting, or ended. "
        "Report date-only times and stale, unverified or unavailable coverage accurately."
    )
    parameters = QUERY_SCHEMA
    if hasattr(llm, "ToolAnnotations"):
        annotations = llm.ToolAnnotations(  # type: ignore[attr-defined]
            read_only=True, destructive=False, idempotent=True, open_world=False
        )

    def __init__(self, coordinator: TVShowMonitorCoordinator) -> None:
        self._coordinator = coordinator

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> Any:
        """Validate even on Core versions that let tools do their own validation."""
        try:
            args = self.parameters(tool_input.tool_args)
        except vol.Invalid as err:
            raise HomeAssistantError(f"Invalid schedule query: {err}") from err
        result = await async_query_schedule(
            hass,
            self._coordinator,
            args,
            llm_context.context,
            assistant=llm_context.assistant or "conversation",
        )
        if hasattr(llm, "ToolResult"):
            return llm.ToolResult(data=result)  # type: ignore[attr-defined]
        return result


class ScheduleAPI(llm.API):
    """An opt-in schedule API selectable in supported conversation agents."""

    def __init__(
        self, hass: HomeAssistant, api_id: str, coordinator: TVShowMonitorCoordinator
    ) -> None:
        super().__init__(hass=hass, id=api_id, name="TV Show Monitor")
        self._tool = ScheduleTool(coordinator)

    async def async_get_api_instance(
        self, llm_context: llm.LLMContext
    ) -> llm.APIInstance:
        """Expose the single schedule tool to the agent."""
        return llm.APIInstance(
            api=self,
            api_prompt=(
                "Use the TV Show Monitor tool for schedules of followed shows. "
                "Interpret its dates in the returned Home Assistant timezone and distinguish "
                "date-only, unverified and stale schedules from verified exact airtimes."
            ),
            llm_context=llm_context,
            tools=[self._tool],
        )
