"""UI configuration for TV Show Monitor."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import ShowSearchCandidate, TVMazeClient, TVMazeError
from .compat import vol
from .const import (
    CONF_CALENDARS,
    CONF_POLL_INTERVAL,
    CONF_REMINDER_LEADS,
    CONF_SHOW_NAMES,
    CONF_SHOWS,
    DEFAULT_POLL_INTERVAL_HOURS,
    DOMAIN,
    MAX_POLL_INTERVAL_HOURS,
    MAX_SHOWS,
    MIN_POLL_INTERVAL_HOURS,
    NAME,
    REMINDER_LEADS,
    ConfiguredShow,
    retained_calendars,
)
from .management import affected_references
from .pacing import request_pacer

_LOGGER = logging.getLogger(__name__)
CONF_CANDIDATE_ID = "candidate_id"
CONF_SHOW_ID = "show_id"
CONF_SHOW_NAME = "show_name"


@dataclass(slots=True, eq=False)
class _ImportRow:
    """One editable title. Draft selections never update a config entry."""

    title: str
    candidates: list[ShowSearchCandidate]
    match: ShowSearchCandidate | None
    error: str | None = None

    @property
    def label(self) -> str:
        result = self.match.as_configured_show(self.title).label if self.match else "?"
        return f"{self.title} → {result}"


def _preview_text(value: str) -> str:
    """Treat user and provider titles in Markdown descriptions as text."""
    return "`" + " ".join(value.replace("`", "'").split()) + "`"


class TVShowMonitorConfigFlow(ConfigFlow, domain=DOMAIN):
    """Configure a singleton TV Show Monitor entry."""

    VERSION = 1

    def __init__(self) -> None:
        self._rows: list[_ImportRow] = []
        self._editing = 0
        self._search_task: asyncio.Task[None] | None = None
        self._search_count = 0

    @staticmethod
    def async_get_options_flow(config_entry: ConfigEntry) -> TVShowMonitorOptionsFlow:
        """Return the options flow."""
        return TVShowMonitorOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Keep single-title setup fast and stage bulk imports for review."""
        if self._async_current_entries():
            return self.async_abort(reason="already_configured")
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        if user_input is not None:
            names, error = _normalise_names(str(user_input[CONF_SHOW_NAMES]))
            if error:
                errors["base"] = error
            else:
                self._rows = [_ImportRow(title, [], None) for title in names]
                if len(names) > 1:
                    return self._start_import(self._rows)
                await self._async_lookup(self._rows)
                row = self._rows[0]
                if row.error:
                    errors["base"] = row.error
                    placeholders["title"] = row.title
                elif not row.match:
                    return await self.async_step_select_show()
                else:
                    return await self._async_finish()
        return self.async_show_form(
            step_id="user",
            data_schema=_show_schema(user_input),
            errors=errors,
            description_placeholders=placeholders,
        )

    def _start_import(self, rows: list[_ImportRow]) -> ConfigFlowResult:
        """Give Core ownership of a cancellable task while paced searches run."""
        self._search_count = len(rows)
        self._search_task = self.hass.async_create_task(
            self._async_lookup(rows, report_progress=True)
        )
        return self._show_search_progress()

    async def async_step_search_titles(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Move to the unsaved review when all searches have finished."""
        task = self._search_task
        assert task is not None
        if task.done():
            task.result()
            self._search_task = None
            return self.async_show_progress_done(next_step_id="review")
        return self._show_search_progress()

    def _show_search_progress(self) -> ConfigFlowResult:
        return self.async_show_progress(
            step_id="search_titles",
            progress_action="search_titles",
            progress_task=self._search_task,
            description_placeholders={"count": str(self._search_count)},
        )

    async def _async_lookup(
        self, rows: list[_ImportRow], *, report_progress: bool = False
    ) -> None:
        """Search each title once per batch. Leave interrupted rows retryable."""
        searches: dict[str, tuple[list[ShowSearchCandidate], str | None]] = {}
        offline = False
        for index, row in enumerate(rows):
            key = row.title.casefold()
            if key not in searches:
                searches[key] = (
                    ([], "cannot_connect")
                    if offline
                    else await _async_search_candidates(self.hass, row.title)
                )
            row.candidates, row.error = searches[key]
            if row.error == "cannot_connect":
                offline = True
            row.match = _automatic_candidate(row.title, row.candidates)
            if row.match and self._taken(
                row.match.tvmaze_id, ignore=self._rows.index(row)
            ):
                row.error = "duplicate_resolved_show"
                row.match = None
            if report_progress:
                self.async_update_progress((index + 1) / len(rows))

    def _taken(self, show_id: int, *, ignore: int | None = None) -> bool:
        return any(
            index != ignore and row.match and row.match.tvmaze_id == show_id
            for index, row in enumerate(self._rows)
        )

    async def async_step_select_show(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Disambiguate a single title."""
        row = self._rows[0]
        if user_input is not None:
            row.match = _candidate_by_id(
                row.candidates, int(user_input[CONF_CANDIDATE_ID])
            )
            if row.match:
                return await self._async_finish()
        return self.async_show_form(
            step_id="select_show",
            data_schema=_candidate_schema(row.candidates),
            errors={"base": "invalid_selection"} if user_input is not None else {},
            description_placeholders={"title": row.title},
        )

    async def async_step_review(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Review editions and choose just the row that needs attention."""
        pending = [i for i, row in enumerate(self._rows) if row.match is None]
        if user_input is not None:
            if user_input.get("retry_failed"):
                interrupted = [
                    row for row in self._rows if row.error == "cannot_connect"
                ]
                if interrupted:
                    return self._start_import(interrupted)
            if user_input.get("edit_row") or pending:
                self._editing = int(user_input.get("edit_row") or str(pending[0]))
                return await self.async_step_edit_import()
            return await self._async_finish()

        choices = [
            selector.SelectOptionDict(value=str(i), label=f"{i + 1}. {row.label}")
            for i, row in enumerate(self._rows)
        ]
        schema: dict[Any, Any] = {
            vol.Optional("edit_row"): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=choices, mode=selector.SelectSelectorMode.DROPDOWN
                )
            )
        }
        if any(row.error == "cannot_connect" for row in self._rows):
            schema[vol.Optional("retry_failed", default=False)] = (
                selector.BooleanSelector()
            )
        return self.async_show_form(
            step_id="review",
            data_schema=vol.Schema(schema),
            description_placeholders={
                "count": str(len(self._rows)),
                "pending": str(len(pending)),
                "matches": "\n".join(
                    f"- {'⚠' if i in pending else '✓'} {i + 1}. {_preview_text(row.label)}"
                    for i, row in enumerate(self._rows)
                ),
            },
        )

    async def async_step_edit_import(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Correct, disambiguate or omit a draft row, keeping the rest intact."""
        row = self._rows[self._editing]
        error = row.error
        if user_input is not None:
            query = str(user_input[CONF_SHOW_NAME]).strip()
            if user_input.get("omit") and len(self._rows) > 1:
                del self._rows[self._editing]
                return await self.async_step_review()
            if not query:
                error = "no_shows"
            elif query != row.title or not row.candidates:
                row.title = query
                await self._async_lookup([row])
                error = row.error
                if row.match:
                    return await self.async_step_review()
            elif selected := user_input.get(CONF_CANDIDATE_ID):
                candidate = _candidate_by_id(row.candidates, int(selected))
                if candidate is None:
                    error = "invalid_selection"
                elif self._taken(candidate.tvmaze_id, ignore=self._editing):
                    error = "duplicate_resolved_show"
                else:
                    row.match = candidate
                    row.error = None
                    return await self.async_step_review()
            elif row.match:
                return await self.async_step_review()
            else:
                error = "choose_match"

        schema: dict[Any, Any] = {
            vol.Required(CONF_SHOW_NAME, default=row.title): selector.TextSelector()
        }
        if row.candidates:
            schema[vol.Optional(CONF_CANDIDATE_ID)] = _candidate_selector(
                row.candidates
            )
        if len(self._rows) > 1:
            schema[vol.Optional("omit", default=False)] = selector.BooleanSelector()
        return self.async_show_form(
            step_id="edit_import",
            data_schema=vol.Schema(schema),
            description_placeholders={
                "title": row.title,
                "number": str(self._editing + 1),
            },
            errors={"base": error} if error else {},
        )

    async def _async_finish(self) -> ConfigFlowResult:
        """Commit a complete, unique selection once, after the last user action."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if self._async_current_entries():
            return self.async_abort(reason="already_configured")
        shows = [
            row.match.as_configured_show(row.title).as_dict()
            for row in self._rows
            if row.match
        ]
        if len({item["tvmaze_id"] for item in shows}) != len(self._rows):
            return await self.async_step_review()
        return self.async_create_entry(
            title=NAME,
            data={CONF_SHOWS: shows},
            options={
                CONF_SHOWS: shows,
                CONF_POLL_INTERVAL: DEFAULT_POLL_INTERVAL_HOURS,
            },
        )


class TVShowMonitorOptionsFlow(OptionsFlow):
    """Manage followed shows and polling without replacing a multiline list."""

    def __init__(self) -> None:
        self._pending_query: str | None = None
        self._pending_candidates: list[ShowSearchCandidate] = []
        self._change_show_id: int | None = None
        self._replacement: ConfiguredShow | None = None

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the options management menu."""
        current = _entry_shows(self.config_entry)
        menu_options = ["add_show"] if len(current) < MAX_SHOWS else []
        if current:
            menu_options.extend(["remove_show", "change_match", "calendars"])
        menu_options.extend(("poll_interval", "reminders"))
        return self.async_show_menu(
            step_id="init",
            menu_options=menu_options,
            description_placeholders={
                "show_count": str(len(current)),
                "poll_interval": str(_entry_poll_interval(self.config_entry)),
            },
        )

    async def async_step_add_show(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Search for and add one show."""
        current = _entry_shows(self.config_entry)
        if len(current) >= MAX_SHOWS:
            return await self.async_step_init()
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        if user_input is not None:
            query = str(user_input[CONF_SHOW_NAME]).strip()
            if not query:
                errors["base"] = "no_shows"
            else:
                candidates, error = await _async_search_candidates(self.hass, query)
                if error:
                    errors["base"] = error
                    placeholders["title"] = query
                else:
                    self._pending_query = query
                    followed = {
                        show.tvmaze_id for show in _entry_shows(self.config_entry)
                    }
                    self._pending_candidates = [
                        item for item in candidates if item.tvmaze_id not in followed
                    ]
                    candidate = _automatic_candidate(query, candidates)
                    if not self._pending_candidates:
                        errors["base"] = "duplicate_resolved_show"
                    elif candidate is not None and candidate.tvmaze_id not in followed:
                        return self._finish_add(candidate)
                    else:
                        return self._candidate_form("add_select")
        return self.async_show_form(
            step_id="add_show",
            data_schema=_single_show_schema(user_input),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_add_select(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose an ambiguous TVmaze result to add."""
        if not self._pending_query or not self._pending_candidates:
            return await self.async_step_add_show()
        if user_input is None:
            return self._candidate_form("add_select")
        candidate = _candidate_by_id(
            self._pending_candidates, int(user_input[CONF_CANDIDATE_ID])
        )
        if candidate is None:
            return self._candidate_form("add_select", {"base": "invalid_selection"})
        return self._finish_add(candidate)

    async def async_step_remove_show(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Remove one followed show without resolving any titles."""
        current = _entry_shows(self.config_entry)
        if not current:
            return await self.async_step_init()
        if user_input is not None:
            show_id = int(user_input[CONF_SHOW_ID])
            if show_id not in {show.tvmaze_id for show in current}:
                return self.async_show_form(
                    step_id="remove_show",
                    data_schema=_show_choice_schema(current),
                    errors={"base": "invalid_selection"},
                )
            return self._save_options(
                tuple(show for show in current if show.tvmaze_id != show_id)
            )
        return self.async_show_form(
            step_id="remove_show", data_schema=_show_choice_schema(current)
        )

    async def async_step_change_match(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose which configured show should be rematched."""
        current = _entry_shows(self.config_entry)
        if not current:
            return await self.async_step_init()
        if user_input is not None:
            show_id = int(user_input[CONF_SHOW_ID])
            if show_id not in {show.tvmaze_id for show in current}:
                return self.async_show_form(
                    step_id="change_match",
                    data_schema=_show_choice_schema(current),
                    errors={"base": "invalid_selection"},
                )
            self._change_show_id = show_id
            return await self.async_step_change_match_search()
        return self.async_show_form(
            step_id="change_match", data_schema=_show_choice_schema(current)
        )

    async def async_step_change_match_search(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Search TVmaze for a replacement match."""
        current_show = self._change_show()
        if current_show is None:
            return await self.async_step_change_match()
        errors: dict[str, str] = {}
        placeholders = {"current_show": current_show.label}
        defaults = {CONF_SHOW_NAME: current_show.entered_name}
        if user_input is not None:
            query = str(user_input[CONF_SHOW_NAME]).strip()
            if not query:
                errors["base"] = "no_shows"
            else:
                candidates, error = await _async_search_candidates(self.hass, query)
                if error:
                    errors["base"] = error
                    placeholders["title"] = query
                else:
                    self._pending_query = query
                    followed = {
                        show.tvmaze_id for show in _entry_shows(self.config_entry)
                    } - {current_show.tvmaze_id}
                    self._pending_candidates = [
                        item for item in candidates if item.tvmaze_id not in followed
                    ]
                    if self._pending_candidates:
                        return self._candidate_form("change_match_select")
                    errors["base"] = "duplicate_resolved_show"
        return self.async_show_form(
            step_id="change_match_search",
            data_schema=_single_show_schema(user_input or defaults),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_change_match_select(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the replacement TVmaze match."""
        if (
            self._change_show() is None
            or not self._pending_query
            or not self._pending_candidates
        ):
            return await self.async_step_change_match()
        if user_input is None:
            return self._candidate_form("change_match_select")
        candidate = _candidate_by_id(
            self._pending_candidates, int(user_input[CONF_CANDIDATE_ID])
        )
        if candidate is None:
            return self._candidate_form(
                "change_match_select", {"base": "invalid_selection"}
            )
        self._replacement = candidate.as_configured_show(self._pending_query)
        if candidate.tvmaze_id == self._change_show_id:
            return self._finish_change()
        return await self.async_step_confirm_change()

    async def async_step_confirm_change(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the identity change and known affected references before saving."""
        current = self._change_show()
        if current is None or self._replacement is None:
            return await self.async_step_init()
        if user_input is not None:
            if user_input.get("confirm_device_change") is True:
                return self._finish_change()
            return await self.async_step_init()
        references = affected_references(self.hass, current.tvmaze_id)
        return self.async_show_form(
            step_id="confirm_change",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "confirm_device_change", default=False
                    ): selector.BooleanSelector(),
                }
            ),
            description_placeholders={
                "old_show": _preview_text(current.label),
                "new_show": _preview_text(self._replacement.label),
                "references": ", ".join(_preview_text(ref) for ref in references)
                or "—",
            },
        )

    def _finish_change(self) -> ConfigFlowResult:
        current = _entry_shows(self.config_entry)
        assert self._replacement is not None
        previous = self._change_show()
        if not previous or any(
            show.tvmaze_id == self._replacement.tvmaze_id
            and show.tvmaze_id != self._change_show_id
            for show in current
        ):
            return self.async_show_form(
                step_id="change_match_search",
                data_schema=_single_show_schema({CONF_SHOW_NAME: self._pending_query}),
                description_placeholders={
                    "current_show": previous.label if previous else "—"
                },
                errors={"base": "invalid_selection"},
            )
        return self._save_options(
            tuple(
                self._replacement if show.tvmaze_id == self._change_show_id else show
                for show in current
            )
        )

    async def async_step_poll_interval(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change only the polling interval."""
        errors: dict[str, str] = {}
        current = _entry_poll_interval(self.config_entry)
        if user_input is not None:
            interval = user_input[CONF_POLL_INTERVAL]
            error = _poll_interval_error(interval)
            if error:
                errors[CONF_POLL_INTERVAL] = error
            else:
                return self._save_options(
                    _entry_shows(self.config_entry), int(interval)
                )
        return self.async_show_form(
            step_id="poll_interval",
            data_schema=_poll_interval_schema(user_input, current),
            errors=errors,
        )

    async def async_step_calendars(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Make schedule publication a deliberate, per-show decision."""
        shows = _entry_shows(self.config_entry)
        if not shows:
            return await self.async_step_init()
        if user_input is not None:
            return self.async_create_entry(
                data={
                    **self.config_entry.options,
                    CONF_CALENDARS: retained_calendars(user_input, shows),
                }
            )
        return self.async_show_form(
            step_id="calendars",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_CALENDARS,
                        default=retained_calendars(self.config_entry.options, shows),
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            multiple=True,
                            options=[
                                selector.SelectOptionDict(
                                    value=str(show.tvmaze_id), label=show.label
                                )
                                for show in sorted(
                                    shows, key=lambda show: show.label.casefold()
                                )
                            ],
                        )
                    ),
                }
            ),
        )

    async def async_step_reminders(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select advance intervals for the automation event."""
        if user_input is not None:
            return self.async_create_entry(
                data={
                    **self.config_entry.options,
                    CONF_REMINDER_LEADS: user_input[CONF_REMINDER_LEADS],
                }
            )
        return self.async_show_form(
            step_id="reminders",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_REMINDER_LEADS,
                        default=self.config_entry.options.get(CONF_REMINDER_LEADS, []),
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            multiple=True,
                            options=[
                                selector.SelectOptionDict(value=value, label=label)
                                for value, label in REMINDER_LEADS.items()
                            ],
                        )
                    ),
                }
            ),
        )

    def _finish_add(self, candidate: ShowSearchCandidate) -> ConfigFlowResult:
        current = _entry_shows(self.config_entry)
        if len(current) >= MAX_SHOWS or candidate.tvmaze_id in {
            show.tvmaze_id for show in current
        }:
            return self.async_show_form(
                step_id="add_show",
                data_schema=_single_show_schema({CONF_SHOW_NAME: self._pending_query}),
                errors={
                    "base": "too_many_shows"
                    if len(current) >= MAX_SHOWS
                    else "duplicate_resolved_show"
                },
            )
        assert self._pending_query is not None
        return self._save_options(
            (*current, candidate.as_configured_show(self._pending_query))
        )

    def _candidate_form(
        self, step_id: str, errors: dict[str, str] | None = None
    ) -> ConfigFlowResult:
        return self.async_show_form(
            step_id=step_id,
            data_schema=_candidate_schema(self._pending_candidates),
            errors=errors or {},
            description_placeholders={"title": self._pending_query or ""},
        )

    def _change_show(self) -> ConfiguredShow | None:
        if self._change_show_id is None:
            return None
        return next(
            (
                show
                for show in _entry_shows(self.config_entry)
                if show.tvmaze_id == self._change_show_id
            ),
            None,
        )

    def _save_options(
        self,
        shows: tuple[ConfiguredShow, ...],
        interval: int | None = None,
    ) -> ConfigFlowResult:
        return self.async_create_entry(
            data={
                **self.config_entry.options,
                CONF_SHOWS: [show.as_dict() for show in shows],
                CONF_CALENDARS: retained_calendars(self.config_entry.options, shows),
                CONF_POLL_INTERVAL: interval
                if interval is not None
                else _entry_poll_interval(self.config_entry),
            }
        )


def _show_schema(values: dict[str, Any] | None) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_SHOW_NAMES,
                default=(values or {}).get(CONF_SHOW_NAMES, ""),
            ): selector.TextSelector(
                selector.TextSelectorConfig(
                    multiline=True, type=selector.TextSelectorType.TEXT
                )
            )
        }
    )


def _single_show_schema(values: dict[str, Any] | None) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_SHOW_NAME, default=(values or {}).get(CONF_SHOW_NAME, "")
            ): selector.TextSelector()
        }
    )


def _candidate_selector(
    candidates: list[ShowSearchCandidate],
) -> selector.SelectSelector:
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=[
                selector.SelectOptionDict(
                    value=str(candidate.tvmaze_id), label=candidate.label
                )
                for candidate in candidates
            ],
            mode=selector.SelectSelectorMode.DROPDOWN,
        )
    )


def _candidate_schema(candidates: list[ShowSearchCandidate]) -> vol.Schema:
    return vol.Schema(
        {vol.Required(CONF_CANDIDATE_ID): _candidate_selector(candidates)}
    )


def _show_choice_schema(shows: tuple[ConfiguredShow, ...]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_SHOW_ID): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(
                            value=str(show.tvmaze_id), label=show.label
                        )
                        for show in sorted(
                            shows,
                            key=lambda show: (
                                show.canonical_name.casefold(),
                                show.tvmaze_id,
                            ),
                        )
                    ],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )
        }
    )


def _poll_interval_schema(values: dict[str, Any] | None, current: int) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_POLL_INTERVAL,
                default=(values or {}).get(CONF_POLL_INTERVAL, current),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=MIN_POLL_INTERVAL_HOURS,
                    max=MAX_POLL_INTERVAL_HOURS,
                    step=24,
                    mode=selector.NumberSelectorMode.BOX,
                    unit_of_measurement="hours",
                )
            )
        }
    )


def _normalise_names(raw: str) -> tuple[list[str], str | None]:
    names = [name for line in raw.splitlines() if (name := line.strip())]
    if not names:
        return [], "no_shows"
    if len(names) > MAX_SHOWS:
        return [], "too_many_shows"
    return names, None


async def _async_search_candidates(
    hass: Any, query: str
) -> tuple[list[ShowSearchCandidate], str | None]:
    client = TVMazeClient(async_get_clientsession(hass), request_pacer(hass))
    try:
        candidates = await client.async_search_shows(query)
    except TVMazeError as err:
        _LOGGER.warning("Failed to resolve TV show title %r: %s", query, err)
        return [], "cannot_connect"
    if not candidates:
        _LOGGER.info("TVmaze returned no result for title %r", query)
        return [], "show_not_found"
    return candidates, None


def _automatic_candidate(
    query: str, candidates: list[ShowSearchCandidate]
) -> ShowSearchCandidate | None:
    if len(candidates) == 1:
        return candidates[0]
    exact = [
        candidate
        for candidate in candidates
        if candidate.name.casefold() == query.casefold()
    ]
    return exact[0] if len(exact) == 1 else None


def _candidate_by_id(
    candidates: list[ShowSearchCandidate], tvmaze_id: int
) -> ShowSearchCandidate | None:
    return next(
        (candidate for candidate in candidates if candidate.tvmaze_id == tvmaze_id),
        None,
    )


def _entry_shows(entry: ConfigEntry) -> tuple[ConfiguredShow, ...]:
    raw = entry.options.get(CONF_SHOWS, entry.data.get(CONF_SHOWS, []))
    return tuple(ConfiguredShow.from_dict(item) for item in raw)


def _entry_poll_interval(entry: ConfigEntry) -> int:
    return int(entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL_HOURS))


def _poll_interval_error(interval: float) -> str | None:
    if interval < MIN_POLL_INTERVAL_HOURS:
        return "poll_interval_too_short"
    if interval > MAX_POLL_INTERVAL_HOURS:
        return "poll_interval_too_long"
    if interval % 24:
        return "poll_interval_invalid_step"
    return None
