"""One TVmaze request budget per Home Assistant instance."""

from __future__ import annotations

import asyncio
import time

from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN

MIN_REQUEST_INTERVAL = 0.5
_PACER_KEY = f"{DOMAIN}_request_pacer"


class RequestPacer:
    """Serialize start times, including retries, without serializing responses."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._next_request_at = 0.0

    async def async_wait(self) -> None:
        """Recheck the deadline when a concurrent response extends the cooldown."""
        async with self._lock:
            while True:
                delay = self._next_request_at - time.monotonic()
                if delay <= 0:
                    break
                await asyncio.sleep(delay)
            self._next_request_at = time.monotonic() + MIN_REQUEST_INTERVAL

    def defer(self, seconds: float) -> None:
        """Apply a rate-limit response to all waiting requests."""
        self._next_request_at = max(self._next_request_at, time.monotonic() + seconds)


@callback
def request_pacer(hass: HomeAssistant) -> RequestPacer:
    """Share pacing between setup, viewer edits and refreshes across reloads."""
    if _PACER_KEY not in hass.data:
        hass.data[_PACER_KEY] = RequestPacer()
    pacer: RequestPacer = hass.data[_PACER_KEY]
    return pacer
