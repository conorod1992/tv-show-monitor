"""Tests for TV Show Monitor frontend registration."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components import onboarding
from homeassistant.setup import async_setup_component

from custom_components.tv_show_monitor.const import VERSION
from custom_components.tv_show_monitor.frontend import (
    CARD_URL,
    PANEL_URL_PATH,
    async_register_frontend,
    async_unregister_frontend,
)


async def test_frontend_panel_starts_hidden_and_can_be_reregistered(hass):
    http = MagicMock()
    http.async_register_static_paths = AsyncMock()
    panel_state = {"exists": False}

    def panel_exists(*_args):
        return panel_state["exists"]

    def register_panel(*_args, **_kwargs):
        panel_state["exists"] = True

    def remove_panel(*_args, **_kwargs):
        panel_state["exists"] = False

    with (
        patch.object(hass, "http", http),
        patch(
            "custom_components.tv_show_monitor.frontend.frontend.add_extra_js_url"
        ) as add_card,
        patch(
            "custom_components.tv_show_monitor.frontend.frontend.remove_extra_js_url"
        ) as remove_card,
        patch(
            "custom_components.tv_show_monitor.frontend.frontend.async_panel_exists",
            side_effect=panel_exists,
        ),
        patch(
            "custom_components.tv_show_monitor.frontend.frontend.async_register_built_in_panel",
            side_effect=register_panel,
        ) as register,
        patch(
            "custom_components.tv_show_monitor.frontend.frontend.async_remove_panel",
            side_effect=remove_panel,
        ) as remove,
    ):
        await async_register_frontend(hass)
        await async_register_frontend(hass)
        async_unregister_frontend(hass)
        await async_register_frontend(hass)

    http.async_register_static_paths.assert_awaited_once()
    assert add_card.call_count == 2
    add_card.assert_called_with(hass, CARD_URL)
    remove_card.assert_called_once_with(hass, CARD_URL)
    assert register.call_count == 2
    remove.assert_called_once_with(hass, PANEL_URL_PATH, warn_if_unknown=False)
    kwargs = register.call_args.kwargs
    assert kwargs["frontend_url_path"] == PANEL_URL_PATH
    assert kwargs["sidebar_default_visible"] is False
    assert kwargs["show_in_sidebar"] is True
    assert kwargs["require_admin"] is False
    panel_url = kwargs["config"]["_panel_custom"]["module_url"]
    assert panel_url == f"/tv_show_monitor_frontend/{VERSION}/tv-show-monitor-panel.js"


async def test_frontend_does_not_remove_panel_it_did_not_register(hass):
    http = MagicMock()
    http.async_register_static_paths = AsyncMock()
    with (
        patch.object(hass, "http", http),
        patch("custom_components.tv_show_monitor.frontend.frontend.add_extra_js_url"),
        patch(
            "custom_components.tv_show_monitor.frontend.frontend.remove_extra_js_url"
        ),
        patch(
            "custom_components.tv_show_monitor.frontend.frontend.async_panel_exists",
            return_value=True,
        ),
        patch(
            "custom_components.tv_show_monitor.frontend.frontend.async_register_built_in_panel"
        ) as register,
        patch(
            "custom_components.tv_show_monitor.frontend.frontend.async_remove_panel"
        ) as remove,
    ):
        await async_register_frontend(hass)
        async_unregister_frontend(hass)

    http.async_register_static_paths.assert_awaited_once()
    register.assert_not_called()
    remove.assert_not_called()


async def test_frontend_serves_versioned_module_graph_and_legacy_urls(
    hass, hass_client_no_auth, hass_storage
):
    """Load new and stable assets through Home Assistant's actual HTTP router."""
    hass_storage[onboarding.STORAGE_KEY] = {
        "version": onboarding.STORAGE_VERSION,
        "data": {"done": list(onboarding.STEPS)},
    }
    assert await async_setup_component(hass, "frontend", {})
    await async_register_frontend(hass)
    client = await hass_client_no_auth()
    legacy_base = "/tv_show_monitor_frontend"
    release_base = f"{legacy_base}/{VERSION}"

    response = await client.get("/")
    assert response.status == 200
    assert f"{release_base}/tv-show-monitor-card.js" in await response.text()

    for module in (
        "tv-show-monitor-card.js",
        "tv-show-monitor-panel.js",
        "schedule-client.js",
    ):
        legacy = await client.get(f"{legacy_base}/{module}")
        release = await client.get(f"{release_base}/{module}")
        assert legacy.status == release.status == 200
        assert await legacy.read() == await release.read()


def _panel_source() -> str:
    return (
        Path(__file__).parents[1]
        / "custom_components"
        / "tv_show_monitor"
        / "frontend"
        / "tv-show-monitor-panel.js"
    ).read_text(encoding="utf-8")


def test_viewer_exposes_clear_timing_sections() -> None:
    panel = _panel_source()

    assert 'this._section(this._t("today"), today)' in panel
    assert 'this._section(this._t("comingUp"), upcoming)' in panel
    assert 'this._section(this._t("recent"), recent)' in panel
    assert '<strong>${this._label("tomorrow")}</strong>' in panel
    assert "this._hass?.config?.time_zone" in panel
    assert 'hasEpisode ? this._friendlyAiring(airing, whenAttr) : ""' in panel


def test_recent_section_uses_previous_episode_data() -> None:
    panel = _panel_source()

    assert "this._recentFromShow(show)" in panel
    assert "this._recentNextFromShow(show)" in panel
    assert "attr.previous_air_stamp" in panel
    assert "attr.previous_episode_code" in panel
    assert "attr.previous_episode_name" in panel
    assert "dayDifference !== 0 && dayDifference !== -1" in panel


def test_viewer_only_selects_integration_owned_entities() -> None:
    panel = _panel_source()

    assert "state.attributes?.tv_show_monitor_entity === true" in panel
    assert "state.attributes?.tvmaze_show_id !== undefined" not in panel


def test_viewer_cards_support_keyboard_activation() -> None:
    panel = _panel_source()

    assert 'element.addEventListener("keydown"' in panel
    assert 'event.key !== "Enter" && event.key !== " "' in panel
    assert "event.preventDefault();" in panel
    assert "openDetails();" in panel


def test_viewer_management_is_admin_only_and_uses_websocket_api() -> None:
    panel = _panel_source()

    assert 'id="manage-shows"' in panel
    assert "this._hass?.user?.is_admin === true" in panel
    assert "type: `${DOMAIN}/config`" in panel
    assert "type: `${DOMAIN}/search`" in panel
    assert "type: `${DOMAIN}/add`" in panel
    assert "type: `${DOMAIN}/remove`" in panel


def test_management_dialog_survives_normal_state_rerenders() -> None:
    panel = _panel_source()

    assert "if (!this._initialized) this._renderShell();" in panel
    assert 'const content = this.shadowRoot.querySelector("#content")' in panel
    assert 'const host = this.shadowRoot.querySelector("#dialog-host")' in panel
    assert "this.shadowRoot.innerHTML" in panel
    assert "content.innerHTML" in panel


def test_date_formatters_are_reused_across_render_updates() -> None:
    panel = _panel_source()

    assert "this._dateFormatters = new Map()" in panel
    assert 'this._dateFormatter("key").formatToParts(value)' in panel
    assert 'this._dateFormatter("time").format(airing)' in panel
    assert 'this._dateFormatter("shortDate").format(airing)' in panel
    assert (
        "this._dateFormatters.set(key, new Intl.DateTimeFormat(locale, options))"
        in panel
    )


def test_unsubmitted_search_text_survives_dialog_rebuild() -> None:
    panel = _panel_source()

    assert 'host.querySelector("#show-search")' in panel
    assert 'searchInput.addEventListener("input"' in panel
    assert "this._searchQuery = searchInput.value" in panel
