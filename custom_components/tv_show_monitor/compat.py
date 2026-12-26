"""Bridge Home Assistant's validation and HTTP module migrations."""

# Optional-import and duplicate-alias diagnostics differ between HA versions.
# mypy: warn-unused-ignores=False

from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr

# Select HA's backend, even if both validation libraries happen to be installed.
if hasattr(cv, "probatio"):
    import probatio as vol  # type: ignore[import-not-found]
else:
    import voluptuous as vol  # type: ignore[no-redef]

try:
    import homeassistant.components.http.server as _http
except ImportError:
    import homeassistant.components.http as _http  # type: ignore[no-redef]

StaticPathConfig = _http.StaticPathConfig


def lookup_device(
    hass: HomeAssistant, identifier: tuple[str, str], entry_id: str
) -> dr.DeviceEntry | None:
    """Resolve devices within their owning entry on Core versions supporting it."""
    registry = dr.async_get(hass)
    if hasattr(registry, "async_get_device_by_identifier"):
        device: dr.DeviceEntry | None = registry.async_get_device_by_identifier(
            identifier, entry_id
        )
        return device
    return registry.async_get_device(identifiers={identifier})


__all__ = ["StaticPathConfig", "lookup_device", "vol"]
