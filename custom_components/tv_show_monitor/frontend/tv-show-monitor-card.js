import {
  compareEpisodes, displayNames, eligible, language, retrySchedule, showLabel, textDirection, translate, dateKey, dayDifference, episodeLabel, escapeHtml,
  formatEpisodeTime, freshnessLabel, isAired, observeSchedule,
  openEntityInfo, safeHttps,
} from "./schedule-client.js";

const CARD_TYPE = "tv-show-monitor-card";
const EDITOR_TYPE = "tv-show-monitor-card-editor";
const MAX_DAYS = 180;
const MAX_EPISODES = 25;
const DEFAULTS = {
  title: "TV Show Monitor", days: 7, max_episodes: 8, show_ids: [],
  one_episode_per_show: false,
  artwork: true, recent: false, compact: false, show_viewer_link: true,
};

function boundedNumber(value, fallback, min, max) {
  const parsed = Number(value);
  return Number.isInteger(parsed) && parsed >= min && parsed <= max ? parsed : fallback;
}

function normalize(config, hass) {
  const ids = config.show_ids;
  if (Object.hasOwn(config, "show_ids") && (
    !Array.isArray(ids) || ids.length > 50 || ids.some((id) =>
      !(typeof id === "number" || (typeof id === "string" && /^[1-9]\d*$/.test(id))) ||
      !Number.isSafeInteger(Number(id)) || Number(id) <= 0
    )
  )) throw new Error(translate(hass, "badFilter"));
  return {
    type: `custom:${CARD_TYPE}`,
    title: typeof config.title === "string" ? config.title.slice(0, 100) : DEFAULTS.title,
    days: boundedNumber(config.days, DEFAULTS.days, 1, MAX_DAYS),
    max_episodes: boundedNumber(config.max_episodes, DEFAULTS.max_episodes, 1, MAX_EPISODES),
    show_ids: [...new Set((ids || []).map(Number))],
    one_episode_per_show: config.one_episode_per_show === true,
    artwork: config.artwork !== false,
    recent: config.recent === true,
    compact: config.compact === true,
    show_viewer_link: config.show_viewer_link !== false,
  };
}

const styles = `
  :host { display: block; min-width: 0; color: var(--primary-text-color); }
  ha-card { display: block; padding: 14px; container-type: inline-size; }
  h2 { font-size: 1.15rem; line-height: 1.25; font-weight: 650; margin: 0 0 8px; overflow-wrap: anywhere; }
  h3 { font-size: .95rem; margin: 12px 0 4px; }
  ul { list-style: none; margin: 0; padding: 0; }
  li + li { border-top: 1px solid var(--divider-color); }
  .episode { display: flex; gap: 9px; align-items: center; color: inherit; width: 100%;
    text-align: start; padding: 8px 2px; background: none; border: 0; font: inherit;
    cursor: pointer; min-height: 44px; }
  .episode:hover { background: var(--secondary-background-color); border-radius: 6px; }
  button:focus-visible, a:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 1px; border-radius: 5px; }
  .episode img { width: 32px; height: 45px; object-fit: cover; border-radius: 4px; flex: none; }
  .copy { display: grid; min-width: 0; gap: 3px; overflow-wrap: anywhere; flex: 1; }
  .show { font-weight: 650; }
  .sub, p { color: var(--secondary-text-color); font-size: .9em; margin: 0; }
  p { padding: 5px 0; }
  .status { border-inline-start: 2px solid var(--primary-color); padding-inline-start: 8px; }
  .compact .episode { padding-block: 4px; }
  .compact img { width: 24px; height: 34px; }
  #retry { font: inherit; background: var(--secondary-background-color); color: inherit; padding: 10px 14px; cursor: pointer; border: 1px solid currentColor; border-radius: 6px; }
  footer { margin-top: 8px; }
  footer a { color: var(--primary-text-color); text-decoration: underline; display: inline-flex; min-height: 32px; align-items: center; }
  @container (max-width: 245px) { .episode { gap: 5px; } .episode img { width: 24px; height: 34px; } }
`;

class TVShowMonitorCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `<style>${styles}</style><ha-card></ha-card>`;
    this._config = DEFAULTS;
  }

  static getStubConfig() { return { ...DEFAULTS }; }
  static getConfigElement() { return document.createElement(EDITOR_TYPE); }
  getGridOptions() { return { columns: 12, min_columns: 4, min_rows: 2 }; }
  getCardSize() { return Math.min(7, 2 + this._config.max_episodes); }

  setConfig(config) {
    try {
      this._config = normalize(config, this._hass);
      this._invalidFilter = false;
    } catch (error) {
      this._invalidFilter = true;
      this._render();
      throw error;
    }
    this._render();
  }

  set hass(value) {
    const formatChanged = language(this._hass) !== language(value) ||
      this._hass?.locale?.time_format !== value?.locale?.time_format;
    this._hass = value;
    this.dir = textDirection(value);
    if (formatChanged) this._render();
    this._connect();
  }

  connectedCallback() {
    this._render();
    this._connect();
  }

  disconnectedCallback() {
    this._stop?.();
    this._stop = null;
    this._connection = null;
    this._snapshot = null;
    this._retryable = false;
  }

  _connect() {
    const connection = this._hass?.connection;
    if (!this.isConnected || this._connection === connection) return;
    this._stop?.();
    this._connection = connection;
    this._snapshot = null;
    this._unavailable = !connection?.subscribeMessage;
    this._retryable = false;
    this._render();
    if (this._unavailable) return;
    this._stop = observeSchedule(connection, (snapshot) => {
      this._retryable = snapshot.retryable === true;
      this._unavailable = snapshot.available === false;
      this._snapshot = snapshot.available ? snapshot : null;
      this._render();
    });
  }

  _render() {
    const container = this.shadowRoot.querySelector("ha-card");
    const active = this.shadowRoot.activeElement?.dataset.focusKey;
    const config = this._config;
    const t = (key) => translate(this._hass, key);
    if (this._invalidFilter) {
      container.innerHTML = `<p role="alert">${t("badFilter")}</p>`;
      return;
    }
    const title = config.title ? `<h2>${escapeHtml(config.title)}</h2>` : "";
    if (!this._snapshot) {
      const key = this._retryable ? "reconnecting" : this._unavailable ? "offline" : "loading";
      container.innerHTML = `${title}<p role="status">${t(key)}</p>
        ${this._retryable ? `<button type="button" id="retry">${t("retry")}</button>` : ""}`;
      container.querySelector("#retry")?.addEventListener("click", () => retrySchedule(this._connection));
      return;
    }

    const zone = this._snapshot.time_zone;
    const names = displayNames(this._snapshot.shows);
    const now = new Date();
    const today = dateKey(now, zone);
    const shows = this._snapshot.shows.filter((show) => !config.show_ids.length || config.show_ids.includes(show.id));
    const entries = shows.flatMap((show) => show.episodes.map((episode) => ({ show, episode })));
    const sort = compareEpisodes;
    const scheduled = entries.filter(({ episode }) => {
      const days = dayDifference(today, episode.date);
      return eligible(episode) && days >= 0 && days < config.days && !isAired(episode, today, now);
    }).sort(sort);
    const upcoming = [];
    const seenShows = new Set();
    for (const entry of scheduled) {
      if (config.one_episode_per_show && seenShows.has(entry.show.id)) continue;
      seenShows.add(entry.show.id);
      upcoming.push(entry);
      if (upcoming.length === config.max_episodes) break;
    }
    const recent = config.recent ? entries.filter(({ episode }) => (
      episode.confirmed !== false && dayDifference(episode.date, today) < 7 && isAired(episode, today, now)
    )).sort((a, b) => sort(b, a)).slice(0, config.max_episodes - upcoming.length) : [];
    const status = this._unavailable || shows.some((show) => show.freshness !== "fresh" || show.truncated);
    const list = (items) => `<ul>${items.map(({ show, episode }) => {
      const art = config.artwork && safeHttps(show.image);
      const freshness = freshnessLabel(show.freshness, this._hass);
      return `<li><button type="button" class="episode" data-entity="${escapeHtml(show.entity_id)}"
        data-focus-key="${show.id}:${episode.id}">
        ${art ? `<img alt="" src="${escapeHtml(art)}" loading="lazy">` : ""}
        <span class="copy">
          <span class="show">${escapeHtml(names.get(show.id))}</span>
          <span>${escapeHtml(episodeLabel(episode, this._hass))}</span>
          <span class="sub">${escapeHtml(formatEpisodeTime(episode, this._hass, zone, today))}</span>
          ${freshness ? `<span class="sub">${escapeHtml(freshness)}</span>` : ""}
        </span>
      </button></li>`;
    }).join("")}</ul>`;
    const empty = !shows.length ? (config.show_ids.length ? t("noSelection") : t("noneFollowed"))
      : shows.every((show) => show.freshness === "unavailable") ? t("noneAvailable")
      : t("noneUpcoming");
    container.innerHTML = `<div class="${config.compact ? "compact" : ""}">
      ${title}${status ? `<p class="status">${t("uncertain")}</p>` : ""}
      ${upcoming.length ? list(upcoming) : `<p>${empty}</p>`}
      ${recent.length ? `<h3>${t("recentlyAired")}</h3>${list(recent)}` : ""}
      ${config.show_viewer_link ? `<footer><a href="/tv-show-monitor">${t("openViewer")}</a></footer>` : ""}
    </div>`;
    const buttons = Array.from(container.querySelectorAll(".episode"));
    for (const button of buttons) {
      button.onclick = () => {
        if (this._hass?.states?.[button.dataset.entity]) {
          openEntityInfo(this, button.dataset.entity);
        } else {
          history.pushState(null, "", "/tv-show-monitor");
          window.dispatchEvent(new CustomEvent("location-changed"));
        }
      };
    }
    if (active) buttons.find((button) => button.dataset.focusKey === active)?.focus({ preventScroll: true });
  }
}

class TVShowMonitorCardEditor extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; color: var(--primary-text-color); }
        form { display: grid; gap: 12px; padding: 12px 0; }
        label { display: grid; gap: 5px; min-width: 0; overflow-wrap: anywhere; }
        input, select { box-sizing: border-box; color: var(--primary-text-color);
          background: var(--card-background-color); border: 1px solid var(--divider-color);
          border-radius: 6px; padding: 8px; font: inherit; width: 100%; min-width: 0; max-width: 100%; }
        input:focus-visible, select:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
        .checkbox { display: flex; align-items: center; gap: 8px; min-height: 28px; }
        input[type=checkbox] { width: auto; accent-color: var(--primary-color); }
        small { color: var(--secondary-text-color); }
        .number-error { color: var(--primary-text-color); font-weight: 600; }
      </style>
      <form>
        <label><span data-message="title"></span> <input name="title" type="text" maxlength="100"></label>
        <div>
          <label><span data-message="days"></span> <input name="days" type="number" min="1" max="${MAX_DAYS}" step="1" required aria-describedby="days-error"></label>
          <small id="days-error" class="number-error" role="status"></small>
        </div>
        <div>
          <label><span data-message="maximum"></span> <input name="max_episodes" type="number" min="1" max="${MAX_EPISODES}" step="1" required aria-describedby="max_episodes-error"></label>
          <small id="max_episodes-error" class="number-error" role="status"></small>
        </div>
        <label><span data-message="shows"></span> <select name="show_ids" multiple size="4"></select>
          <small><span data-message="allHint"></span></small></label>
        <label class="checkbox"><input type="checkbox" name="one_episode_per_show" aria-describedby="one-episode-hint"> <span data-message="one"></span></label>
        <small id="one-episode-hint"><span data-message="oneHint"></span></small>
        <label class="checkbox"><input type="checkbox" name="artwork"> <span data-message="art"></span></label>
        <label class="checkbox"><input type="checkbox" name="recent"> <span data-message="recentToggle"></span></label>
        <label class="checkbox"><input type="checkbox" name="compact"> <span data-message="compact"></span></label>
        <label class="checkbox"><input type="checkbox" name="show_viewer_link"> <span data-message="viewerLink"></span></label>
      </form>`;
    this._form = this.shadowRoot.querySelector("form");
    this._localize();
    this._config = {};
    this._settings = DEFAULTS;
    this._form.addEventListener("submit", (event) => event.preventDefault());
    this._form.addEventListener("change", (event) => this._change(event.target));
    this._form.addEventListener("input", (event) => {
      if (event.target.name === "title") this._change(event.target);
      if (event.target.type === "number") this._validateNumber(event.target);
    });
  }

  setConfig(config) {
    this._settings = normalize(config, this._hass);
    this._config = config;
    for (const name of ["title", "days", "max_episodes"]) {
      const control = this._form.elements.namedItem(name);
      if (this.shadowRoot.activeElement !== control) {
        control.value = this._settings[name];
        if (control.type === "number") this._validateNumber(control);
      }
    }
    for (const name of ["one_episode_per_show", "artwork", "recent", "compact", "show_viewer_link"]) {
      this._form.elements.namedItem(name).checked = this._settings[name];
    }
    this._renderShows();
  }

  _localize() {
    this._form.dir = textDirection(this._hass);
    for (const element of this._form.querySelectorAll("[data-message]")) {
      element.textContent = translate(this._hass, element.dataset.message);
    }
    for (const input of this._form.querySelectorAll('[aria-invalid="true"]')) this._validateNumber(input);
  }

  set hass(value) {
    const changed = language(this._hass) !== language(value);
    this._hass = value;
    if (changed) {
      this._localize();
      this._renderShows();
    }
    this._connect();
  }

  connectedCallback() { this._connect(); }

  disconnectedCallback() {
    this._stop?.();
    this._stop = null;
    this._connection = null;
  }

  _connect() {
    const connection = this._hass?.connection;
    if (!this.isConnected || this._connection === connection) return;
    this._stop?.();
    this._connection = connection;
    this._shows = [];
    this._renderShows();
    if (!connection?.subscribeMessage) return;
    this._stop = observeSchedule(connection, (value) => {
      this._shows = value.available ? value.shows : [];
      this._renderShows();
    });
  }

  _renderShows() {
    const control = this._form.elements.namedItem("show_ids");
    const options = new Map((this._shows || []).map((show) => [show.id, showLabel(show)]));
    for (const id of this._settings.show_ids) {
      if (!options.has(id)) options.set(id, translate(this._hass, "missingOption", { id }));
    }
    const choices = [...options].sort((a, b) => a[1].localeCompare(b[1]));
    const key = JSON.stringify(choices);
    if (key !== this._optionsKey) {
      this._optionsKey = key;
      control.replaceChildren(...choices.map(([id, name]) => new Option(name, String(id))));
    }
    for (const option of control.options) option.selected = this._settings.show_ids.includes(Number(option.value));
  }

  _change(control) {
    const name = control.name;
    if (!Object.hasOwn(DEFAULTS, name)) return;
    if (control.type === "number" ? !this._validateNumber(control) : !control.validity.valid) return;
    let value = control.value;
    if (control.type === "checkbox") value = control.checked;
    if (control.type === "number") value = control.valueAsNumber;
    if (name === "show_ids") value = Array.from(control.selectedOptions, ({ value }) => Number(value));
    this._settings = normalize({ ...this._settings, [name]: value });
    this._config = { ...this._config, [name]: this._settings[name] };
    this.dispatchEvent(new CustomEvent("config-changed", {
      detail: { config: this._config }, bubbles: true, composed: true,
    }));
  }

  _validateNumber(control) {
    const valid = control.validity.valid;
    this.shadowRoot.querySelector(`#${control.name}-error`).textContent =
      valid ? "" : translate(this._hass, "whole", { min: control.min, max: control.max });
    if (valid) control.removeAttribute("aria-invalid");
    else control.setAttribute("aria-invalid", "true");
    return valid;
  }
}

if (!customElements.get(CARD_TYPE)) customElements.define(CARD_TYPE, TVShowMonitorCard);
if (!customElements.get(EDITOR_TYPE)) customElements.define(EDITOR_TYPE, TVShowMonitorCardEditor);
window.customCards ??= [];
if (!window.customCards.some(({ type }) => type === CARD_TYPE)) {
  window.customCards.push({
    type: CARD_TYPE, name: "TV Show Monitor", preview: true,
    description: "Upcoming episodes for followed TV shows.",
  });
}
