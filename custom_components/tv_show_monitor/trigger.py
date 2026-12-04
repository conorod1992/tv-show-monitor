"""Modern visual automation triggers for TV Show Monitor."""

from __future__ import annotations

from collections.abc import Callable
from typing import ClassVar, cast

from homeassistant.const import CONF_OPTIONS, CONF_TARGET
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.target import (
    TargetSelection,
    async_extract_referenced_entity_ids,
)
from homeassistant.helpers.trigger import Trigger, TriggerActionRunner, TriggerConfig
from homeassistant.helpers.typing import ConfigType

from .compat import vol
from .const import (
    DOMAIN,
    EPISODE_STARTS_AIRING,
    NEW_EPISODES_SCHEDULED,
    SHOW_STATUS_CHANGED,
    SHOW_STATUS_OPTIONS,
    SIGNAL_OCCURRENCE,
)

CONF_SHOWS = "shows"
CONF_NEW_STATUS = "new_status"
_SHOW_OPTION: dict[object, object] = {vol.Optional(CONF_SHOWS): [cv.string]}


class ScheduleTrigger(Trigger):
    """Subscribe to detected occurrences and apply the configured filters."""

    kind: ClassVar[str]
    _option_schema: ClassVar[dict[object, object]] = _SHOW_OPTION

    @classmethod
    async def async_validate_config(
        cls, hass: HomeAssistant, config: ConfigType
    ) -> ConfigType:
        return cast(
            ConfigType,
            vol.Schema(
                {
                    vol.Optional(CONF_TARGET): cv.TARGET_FIELDS,
                    vol.Optional(CONF_OPTIONS, default=dict): cls._option_schema,
                }
            )(config),
        )

    def __init__(self, hass: HomeAssistant, config: TriggerConfig) -> None:
        super().__init__(hass, config)
        self._target = TargetSelection(config.target or {})
        self._options = config.options or {}

    def _matches_target(self, entry_id: str, show_device_id: str | None) -> bool:
        if not self._target.has_any_target:
            return True
        selected = async_extract_referenced_entity_ids(self._hass, self._target)
        registry = er.async_get(self._hass)
        aggregate = dr.async_get(self._hass).async_get_device(
            identifiers={(DOMAIN, f"schedule:{entry_id}")}
        )
        device_ids = {show_device_id}
        if aggregate is not None:
            device_ids.add(aggregate.id)
        return any(
            (entity := registry.async_get(entity_id)) is not None
            and entity.platform == DOMAIN
            and entity.config_entry_id == entry_id
            and entity.device_id in device_ids
            for entity_id in selected.referenced | selected.indirectly_referenced
        )

    async def async_attach_runner(
        self, run_action: TriggerActionRunner, did_not_trigger: object = None
    ) -> Callable[[], None]:
        show_filter = set(self._options.get(CONF_SHOWS, []))
        status_filter = SHOW_STATUS_OPTIONS.get(self._options.get(CONF_NEW_STATUS, ""))

        @callback
        def receive(entry_id: str, kind: str, data: dict[str, object]) -> None:
            if kind != self.kind or (
                status_filter and data.get("new_status") != status_filter
            ):
                return
            show_device = dr.async_get(self._hass).async_get_device(
                identifiers={(DOMAIN, str(data["tvmaze_show_id"]))}
            )
            device_id = show_device.id if show_device is not None else None
            if (
                show_filter and device_id not in show_filter
            ) or not self._matches_target(entry_id, device_id):
                return
            run_action({"event_type": kind, **data}, str(data["show_name"]))

        return async_dispatcher_connect(self._hass, SIGNAL_OCCURRENCE, receive)


class EpisodeStartsAiringTrigger(ScheduleTrigger):
    kind = EPISODE_STARTS_AIRING


class NewEpisodesScheduledTrigger(ScheduleTrigger):
    kind = NEW_EPISODES_SCHEDULED


class ShowStatusChangedTrigger(ScheduleTrigger):
    kind = SHOW_STATUS_CHANGED
    _option_schema: ClassVar[dict[object, object]] = {
        **_SHOW_OPTION,
        vol.Optional(CONF_NEW_STATUS): vol.In(SHOW_STATUS_OPTIONS),
    }


async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
    """Return the named triggers that Home Assistant registers."""
    return {
        EPISODE_STARTS_AIRING: EpisodeStartsAiringTrigger,
        NEW_EPISODES_SCHEDULED: NewEpisodesScheduledTrigger,
        SHOW_STATUS_CHANGED: ShowStatusChangedTrigger,
    }
