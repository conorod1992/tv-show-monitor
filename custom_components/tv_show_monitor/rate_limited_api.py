"""Rate-limited TVmaze client for scheduled coordinator refreshes."""

from __future__ import annotations

from dataclasses import replace

from aiohttp import ClientSession

from .api import TVMazeClient, TVMazeError
from .const import ShowScheduleInfo
from .pacing import RequestPacer


class RateLimitedTVMazeClient(TVMazeClient):
    """TVmaze client that spaces show refresh requests across concurrent workers."""

    def __init__(
        self, session: ClientSession, pacer: RequestPacer | None = None
    ) -> None:
        super().__init__(session, pacer or RequestPacer())

    async def async_get_show_schedule(self, tvmaze_id: int) -> ShowScheduleInfo:
        """Preserve valid show metadata if the episode list is unavailable."""
        schedule = await super().async_get_show_schedule(tvmaze_id)
        try:
            episodes = await self._async_get_episode_list(tvmaze_id)
        except TVMazeError as err:
            return replace(schedule, episode_list_error=str(err)[:160])
        return replace(schedule, episode_list=episodes)
