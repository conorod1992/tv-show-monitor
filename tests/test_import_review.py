"""Setup, edition review, and explicit consent for changes in identity."""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.data_entry_flow import (
    EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE,
    FlowResultType,
)
from homeassistant.helpers.data_entry_flow import FlowManagerIndexView
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tv_show_monitor.api import TVMazeClient, TVMazeError
from custom_components.tv_show_monitor.const import CONF_SHOWS, DOMAIN
from tests.test_config_flow import candidate


async def setup(hass, titles):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}, data={"show_names": "\n".join(titles)}
    )


async def finish_search(hass, result):
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["progress_action"] == "search_titles"
    await hass.async_block_till_done()
    return await hass.config_entries.flow.async_configure(result["flow_id"])


async def test_aborting_during_import_stops_title_requests(hass):
    pending = asyncio.Event()
    cancelled = asyncio.Event()

    async def lookup(query):
        if query == "First":
            return [candidate(1, query)]
        pending.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    updates = []
    hass.bus.async_listen(
        EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE,
        lambda event: updates.append(event.data["progress"]),
    )
    with patch.object(TVMazeClient, "async_search_shows", side_effect=lookup) as search:
        result = await setup(hass, ["First", "Second", "Third"])
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        await asyncio.wait_for(pending.wait(), 2)
        hass.config_entries.flow.async_abort(result["flow_id"])
        await asyncio.wait_for(cancelled.wait(), 2)
        await hass.async_block_till_done()
    assert updates == [1 / 3]
    assert search.await_count == 2
    assert not hass.config_entries.async_entries(DOMAIN)


def configure(hass, shows):
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_SHOWS: [show.as_dict() for show in shows]}
    )
    entry.add_to_hass(hass)
    return entry


async def options(hass, entry, step):
    manager = hass.config_entries.options
    menu = await manager.async_init(entry.entry_id)
    return await manager.async_configure(menu["flow_id"], {"next_step_id": step})


async def test_bulk_review_preserves_editions_and_only_rechecks_edited_row(hass):
    titles = [f"Show {n}" for n in range(1, 18)] + ["The Office", "The Office", "Dr Wh"]

    async def lookup(query):
        if query == "The Office":
            return [
                candidate(526, query, premiered="2005"),
                candidate(2993, query, premiered="2001", country="UK"),
            ]
        if query == "Dr Wh":
            return []
        return [
            candidate(90 if query == "Doctor Who" else int(query.split()[1]), query)
        ]

    with patch.object(TVMazeClient, "async_search_shows", side_effect=lookup) as search:
        review = await finish_search(hass, await setup(hass, titles))
        manager = hass.config_entries.flow
        assert review["step_id"] == "review"
        assert review["description_placeholders"]["pending"] == "3"
        field = FlowManagerIndexView(manager)._prepare_result_json(review)[
            "data_schema"
        ][0]
        assert len(field["selector"]["select"]["options"]) == 20
        flow_id = review["flow_id"]
        for index, choice in ((17, "526"), (18, "2993")):
            form = await manager.async_configure(flow_id, {"edit_row": str(index)})
            assert form["step_id"] == "edit_import"
            if index == 18:
                duplicate = await manager.async_configure(
                    flow_id, {"show_name": "The Office", "candidate_id": "526"}
                )
                assert duplicate["errors"]["base"] == "duplicate_resolved_show"
            review = await manager.async_configure(
                flow_id, {"show_name": "The Office", "candidate_id": choice}
            )
        form = await manager.async_configure(flow_id, {})
        assert form["errors"]["base"] == "show_not_found"
        review = await manager.async_configure(flow_id, {"show_name": "Doctor Who"})
        summary = review["description_placeholders"]
        assert summary["pending"] == "0"
        assert "2001" in summary["matches"] and "2005" in summary["matches"]
        assert "Test Network" in summary["matches"]
        assert not hass.config_entries.async_entries(DOMAIN)
        result = await manager.async_configure(flow_id, {})
        assert result["type"] == "create_entry"
        assert [show["tvmaze_id"] for show in result["data"]["shows"]] == [
            *range(1, 18),
            526,
            2993,
            90,
        ]
        assert search.await_count == 20


async def test_bulk_retry_omit_and_cancel_are_atomic(hass):
    manager = hass.config_entries.flow
    with patch.object(
        TVMazeClient,
        "async_search_shows",
        side_effect=[
            [candidate(1, "A")],
            TVMazeError("offline"),
            [candidate(2, "B")],
            [candidate(2, "B")],
        ],
    ) as search:
        review = await finish_search(hass, await setup(hass, ["A", "B", "B again"]))
        flow_id = review["flow_id"]
        assert search.await_count == 2
        review = await finish_search(
            hass, await manager.async_configure(flow_id, {"retry_failed": True})
        )
        assert review["description_placeholders"]["pending"] == "1"
        assert search.await_count == 4
        form = await manager.async_configure(flow_id, {})
        assert form["errors"]["base"] == "duplicate_resolved_show"
        review = await manager.async_configure(
            flow_id, {"show_name": "B again", "omit": True}
        )
        assert review["description_placeholders"]["count"] == "2"
        manager.async_abort(flow_id)
        assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.parametrize("existing", [True, False])
async def test_invalid_setup_makes_no_http_requests(hass, severance, existing):
    if existing:
        configure(hass, [severance])
    with patch.object(TVMazeClient, "async_search_shows") as search:
        result = await setup(hass, [str(i) for i in range(50 if existing else 51)])
    search.assert_not_awaited()
    if existing:
        assert result["reason"] == "already_configured"
    else:
        assert result["errors"]["base"] == "too_many_shows"


async def test_legacy_and_new_edition_selectors_and_capacity(hass, severance):
    legacy = replace(severance, canonical_name="The Office")
    newer = candidate(526, "The Office", premiered="2005").as_configured_show(
        "The Office"
    )
    entry = configure(
        hass, [legacy, newer, *(replace(severance, tvmaze_id=i) for i in range(1, 49))]
    )
    manager = hass.config_entries.options
    menu = await manager.async_init(entry.entry_id)
    assert "add_show" not in menu["menu_options"]
    form = await manager.async_configure(
        menu["flow_id"], {"next_step_id": "remove_show"}
    )
    field = FlowManagerIndexView(manager)._prepare_result_json(form)["data_schema"][0]
    labels = {
        item["value"]: item["label"] for item in field["selector"]["select"]["options"]
    }
    assert labels["216"] == "The Office · TVmaze #216"
    assert (
        labels["526"] == "The Office (2005, Test Network, United States) · TVmaze #526"
    )
    result = await manager.async_configure(form["flow_id"], {"show_id": "216"})
    assert result["data"]["shows"][0] == newer.as_dict()


async def test_duplicate_add_returns_to_editable_field_and_keeps_alternatives(
    hass, severance
):
    entry = configure(hass, [severance])
    form = await options(hass, entry, "add_show")
    manager = hass.config_entries.options
    followed = candidate(216, "Severance")
    with patch.object(
        TVMazeClient,
        "async_search_shows",
        side_effect=[[followed], [followed, candidate(2, "Severance UK")]],
    ):
        duplicate = await manager.async_configure(
            form["flow_id"], {"show_name": "Severance"}
        )
        assert duplicate["step_id"] == "add_show"
        assert duplicate["errors"]["base"] == "duplicate_resolved_show"
        alternatives = await manager.async_configure(
            form["flow_id"], {"show_name": "Severance"}
        )
        assert alternatives["step_id"] == "add_select"
        field = FlowManagerIndexView(manager)._prepare_result_json(alternatives)[
            "data_schema"
        ][0]
        assert [item["value"] for item in field["selector"]["select"]["options"]] == [
            "2"
        ]


@pytest.mark.parametrize("same_id", [True, False])
async def test_rematch_same_id_or_cancel(hass, severance, same_id):
    entry = configure(hass, [severance])
    manager = hass.config_entries.options
    form = await options(hass, entry, "change_match")
    fid = form["flow_id"]
    await manager.async_configure(fid, {"show_id": "216"})
    choice = 216 if same_id else 526
    with patch.object(
        TVMazeClient,
        "async_search_shows",
        AsyncMock(return_value=[candidate(choice, "Severance")]),
    ):
        await manager.async_configure(fid, {"show_name": "Severance"})
        result = await manager.async_configure(fid, {"candidate_id": str(choice)})
        if same_id:
            assert result["type"] == "create_entry"
            assert result["data"]["shows"][0]["tvmaze_id"] == 216
            assert result["data"]["shows"][0]["network"] == "Test Network"
        else:
            assert result["step_id"] == "confirm_change"
            menu = await manager.async_configure(fid, {"confirm_device_change": False})
            assert menu["step_id"] == "init"
            assert not entry.options


async def test_fractional_poll_is_rejected_without_truncating(hass, severance):
    entry = configure(hass, [severance])
    form = await options(hass, entry, "poll_interval")
    result = await hass.config_entries.options.async_configure(
        form["flow_id"], {"poll_interval_hours": 24.9}
    )
    assert result["errors"]["poll_interval_hours"] == "poll_interval_invalid_step"
    assert not entry.options
