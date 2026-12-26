import * as ui from "./schedule-client.js";

const DOMAIN = "tv_show_monitor";

class TVShowMonitorPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._ui = ui;
    this._searchState = "idle";
    this._submittedSearch = null;
    this._pendingChange = null;
    this._initialized = false;
    this._manageOpen = false;
    this._viewerQuery = "";
    this._viewerFilter = "all";
    this._manageData = null;
    this._manageBusy = false;
    this._manageError = "";
    this._manageWarning = "";
    this._searchQuery = "";
    this._searchResults = null;
    this._pendingRemoveId = null;
    this._changeMatchId = null;
    this._manageScrollTop = 0;
    this._lastStableShows = null;
    this._showMutationExpectedCount = null;
    this._showMutationNewId = null;
    this._manageGeneration = 0;
    this._searchGeneration = 0;
    this._pendingAction = null;
    this._dateFormatters = new Map();
    this._renderedStates = null;
    this._renderedDate = null;
    this._renderedLocale = null;
    this._renderedTimeZone = null;
    this._scheduleData = null;
    this._scheduleUnavailable = false;
    this._scheduleLimit = 45;
    this._showDetail = null;
  }

  _t(key, values) {
    return ui.translate(this._hass, key, values);
  }

  _label(key, values) {
    return ui.escapeHtml(this._t(key, values));
  }

  set hass(value) {
    const previous = this._hass;
    this._hass = value;
    if (!this._initialized) this._renderShell();
    if (!previous || ui.language(previous) !== ui.language(value) ||
        previous.locale?.time_format !== value.locale?.time_format) {
      this._localizeShell();
      if (this._manageOpen) this._renderManage();
    }
    this._connectSchedule();
    if (this._showStatesChanged(value)) this._renderContent();
    this._syncAdminControls();
  }

  connectedCallback() {
    this._connectSchedule();
  }

  disconnectedCallback() {
    this._scheduleStop?.();
    this._scheduleStop = null;
    this._scheduleConnection = null;
    this._scheduleData = null;
    this._lastStableShows = null;
    if (this._manageOpen) this._closeManage();
    this.shadowRoot.querySelector("#show-detail-dialog")?.close();
    clearInterval(this._scheduleClock);
  }

  _connectSchedule() {
    const connection = this._hass?.connection;
    if (!this.isConnected || this._scheduleConnection === connection) return;
    this._scheduleStop?.();
    if (this._scheduleConnection) {
      if (this._manageOpen) this._closeManage();
      this.shadowRoot.querySelector("#show-detail-dialog")?.close();
      this._lastStableShows = null;
      this._showMutationExpectedCount = null;
    }
    this._scheduleConnection = connection;
    this._scheduleData = null;
    this._scheduleUnavailable = false;
    this._retryable = false;
    clearInterval(this._scheduleClock);
    this._renderContent();
    if (!connection?.subscribeMessage) return;
    this._scheduleStop = ui.observeSchedule(connection, (value) => {
      this._scheduleUnavailable = value.available === false;
      this._retryable = value.retryable === true;
      this._scheduleData = value.available ? value : null;
      if (value.available) this._syncManagedShows(value.shows);
      this._renderContent();
      this._syncAdminControls();
    });
    this._scheduleClock = setInterval(() => {
      if (!document.hidden && this._scheduleData) this._renderContent();
    }, 60_000);
  }

  _localizeShell() {
    this.dir = ui.textDirection(this._hass);
    this.lang = ui.language(this._hass);
    for (const element of this.shadowRoot.querySelectorAll?.("[data-message]") || []) {
      element.textContent = this._t(element.dataset.message);
    }
    const search = this.shadowRoot.querySelector?.("#viewer-search");
    if (search) {
      search.placeholder = this._t("searchHint");
      search.setAttribute("aria-label", this._t("searchLibrary"));
      this.shadowRoot.querySelector(".viewer-controls").setAttribute("aria-label", this._t("filter"));
      this.shadowRoot.querySelector("#menu-button").setAttribute("aria-label", this._t("menu"));
    }
  }

  _showStatesChanged(hass) {
    const current = new Map(
      Object.entries(hass.states || {}).filter(([, state]) =>
        state.attributes?.tv_show_monitor_entity === true
      )
    );
    const date = this._dateKey(new Date());
    const locale = `${ui.language(hass)}:${hass.locale?.time_format}`;
    const zone = this._timeZone();
    const changed = this._renderedStates === null ||
      this._renderedDate !== date ||
      this._renderedLocale !== locale ||
      this._renderedTimeZone !== zone ||
      current.size !== this._renderedStates.size ||
      [...current].some(([id, state]) => this._renderedStates.get(id) !== state);
    if (changed) {
      this._renderedStates = current;
      this._renderedDate = date;
      this._renderedLocale = locale;
      this._renderedTimeZone = zone;
    }
    return changed;
  }

  get hass() {
    return this._hass;
  }

  set panel(value) {
    this._panel = value;
  }

  set narrow(value) {
    this._narrow = value;
    this.toggleAttribute("narrow", Boolean(value));
  }

  _renderShell() {
    this.shadowRoot.innerHTML = `
      <style>${this._styles()}</style>
      <div class="page">
        <header>
          <div class="header-copy">
            <button type="button" id="menu-button">
              <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M3 6h18M3 12h18M3 18h18"/></svg>
            </button>
            <h1>TV Show Monitor</h1>
          </div>
          <div class="header-actions">
            <button id="refresh-schedule" class="manage-button" type="button" hidden data-message="refresh"></button>
            <button id="manage-shows" class="manage-button" type="button" hidden data-message="manage"></button>
          </div>
        </header>
        <p id="refresh-feedback" role="status" hidden></p>
        <dl id="schedule-summary" class="schedule-summary" hidden></dl>
        <div class="viewer-controls" role="group">
          <label class="visually-hidden" for="viewer-search" data-message="searchLibrary"></label>
          <input id="viewer-search" type="search" autocomplete="off">
          <div class="viewer-filter-buttons">
            <button type="button" data-view-filter="all" aria-pressed="true" data-message="all"></button>
            <button type="button" data-view-filter="next7" aria-pressed="false" data-message="week"></button>
            <button type="button" data-view-filter="unscheduled" aria-pressed="false" data-message="unscheduled"></button>
          </div>
        </div>
        <div id="content"></div>
      </div>
      <dialog id="dialog-host" class="manage-dialog" aria-labelledby="manage-title"></dialog>
      <dialog id="show-detail-dialog" aria-labelledby="show-detail-title"></dialog>
    `;
    this.shadowRoot.querySelector("#menu-button").addEventListener("click", () => {
      this.dispatchEvent(new CustomEvent("hass-toggle-menu", { bubbles: true, composed: true }));
    });
    const host = this.shadowRoot.querySelector("#dialog-host");
    host.addEventListener("cancel", (event) => {
      event.preventDefault();
      this._closeManage();
    });
    host.addEventListener("keydown", (event) => this._trapManageFocus(event));
    this.shadowRoot.querySelector("#manage-shows").addEventListener("click", () => this._openManage());
    this.shadowRoot.querySelector("#refresh-schedule").addEventListener("click", () => this._refreshSchedule());
    this.shadowRoot.querySelector("#viewer-search").addEventListener("input", (event) => {
      this._viewerQuery = event.target.value;
      this._scheduleLimit = 45;
      this._renderContent();
    });
    this.shadowRoot.querySelectorAll("[data-view-filter]").forEach((button) => {
      button.addEventListener("click", () => {
        this._viewerFilter = button.dataset.viewFilter;
        this._scheduleLimit = 45;
        this.shadowRoot.querySelectorAll("[data-view-filter]").forEach((option) => {
          option.setAttribute("aria-pressed", String(option === button));
        });
        this._renderContent();
      });
    });
    this._initialized = true;
  }

  _renderContent() {
    if (!this._hass || !this._initialized) return;
    this._updateShowDetails();
    if (this._scheduleData) {
      this._renderScheduleContent();
      return;
    }
    const summary = this.shadowRoot.querySelector("#schedule-summary");
    if (summary) {
      summary.hidden = true;
      summary.innerHTML = "";
    }
    if (this.isConnected && this._hass.connection?.subscribeMessage && !this._scheduleUnavailable) {
      this.shadowRoot.querySelector("#content").innerHTML = `<p class="empty" role="status">${this._label("loading")}</p>`;
      return;
    }

    let shows = Object.entries(this._hass.states)
      .filter(([, state]) => state.attributes?.tv_show_monitor_entity === true)
      .map(([entityId, state]) => this._showFromState(entityId, state));

    shows.sort((a, b) => this._sortValue(a) - this._sortValue(b) || a.name.localeCompare(b.name));

    let updating = false;
    if (this._showMutationExpectedCount !== null) {
      if (shows.length === this._showMutationExpectedCount &&
          (this._showMutationNewId === null || shows.some((show) => Number(show.attr.tvmaze_show_id) === this._showMutationNewId))) {
        this._showMutationExpectedCount = null;
        this._showMutationNewId = null;
        this._lastStableShows = shows;
      } else {
        updating = true;
        if (this._lastStableShows !== null) shows = this._lastStableShows;
      }
    } else {
      this._lastStableShows = shows;
    }

    const visibleShows = shows.filter((show) => this._viewerIncludes(show)).map((show) =>
      this._viewerFilter === "unscheduled" && show.group === "recent"
        ? { ...show, group: show.attr.show_status === "Ended" ? "ended" : "unscheduled", hasEpisode: false }
        : show);
    const today = visibleShows.filter((show) => show.group === "today");
    const upcoming = visibleShows.filter((show) => show.group === "upcoming");
    const recent = this._viewerFilter === "unscheduled" ? [] : visibleShows
      .flatMap((show) => [this._recentNextFromShow(show), this._recentFromShow(show)])
      .filter((show) => show !== null)
      .filter((show, index, array) => array.findIndex((other) =>
        other.entityId === show.entityId &&
        (other.recentEpisode ? other.attr.previous_episode_id : other.attr.episode_id) ===
        (show.recentEpisode ? show.attr.previous_episode_id : show.attr.episode_id)
      ) === index)
      .sort((a, b) => (b.airing?.getTime() ?? 0) - (a.airing?.getTime() ?? 0) || a.name.localeCompare(b.name));
    const unscheduled = visibleShows.filter((show) => show.group === "unscheduled");
    const ended = visibleShows.filter((show) => show.group === "ended");

    const content = this.shadowRoot.querySelector("#content");
    content.innerHTML = `
      ${this._scheduleUnavailable ? `<p class="schedule-warning" role="status">${this._label("fallback")}</p>` : ""}
      ${this._retryable ? `<button type="button" class="manage-button" id="retry-schedule">${this._label("retry")}</button>` : ""}
      ${shows.length === 0 && !this._scheduleUnavailable ? this._emptyState() : ""}
      ${shows.length > 0 && visibleShows.length === 0 ? `<div class="empty">${this._label("noMatches")}</div>` : ""}
      ${this._section(this._t("today"), today)}
      ${this._section(this._t("comingUp"), upcoming)}
      ${this._section(this._t("recent"), recent)}
      ${this._section(this._t("nothing"), unscheduled)}
      ${this._section(this._t("ended"), ended)}
      ${updating ? `<div class="viewer-updating" aria-live="polite"><span>${this._label("updating")}</span></div>` : ""}
    `;

    content.querySelector?.("#retry-schedule")?.addEventListener("click", () => ui.retrySchedule(this._scheduleConnection));
    content.querySelectorAll("[data-entity-id]").forEach((element) => {
      const openDetails = () => {
        this.dispatchEvent(
          new CustomEvent("hass-more-info", {
            bubbles: true,
            composed: true,
            detail: { entityId: element.dataset.entityId },
          })
        );
      };

      element.addEventListener("click", openDetails);
      element.addEventListener("keydown", (event) => {
        if (event.key !== "Enter" && event.key !== " ") return;
        event.preventDefault();
        openDetails();
      });
    });
  }

  _viewerIncludes(show) {
    if (this._viewerQuery.trim() && !show.name.toLocaleLowerCase().includes(this._viewerQuery.trim().toLocaleLowerCase())) {
      return false;
    }
    if (this._viewerFilter === "unscheduled") return ["unscheduled", "recent", "ended"].includes(show.group);
    if (this._viewerFilter !== "next7") return true;
    if (show.group !== "today" && show.group !== "upcoming") return false;
    const key = show.airing ? this._dateKey(show.airing) : show.attr.air_date;
    if (typeof key !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(key)) return false;
    const days = this._dayDifference(this._dateKey(new Date()), key);
    return days >= 0 && days < 7;
  }

  _beginShowMutation(expectedCount, newTvmazeId = null) {
    this._showMutationExpectedCount = Math.max(0, expectedCount);
    this._showMutationNewId = newTvmazeId;
    this._renderContent();
  }

  _cancelShowMutation() {
    this._showMutationExpectedCount = null;
    this._showMutationNewId = null;
    this._renderContent();
  }

  _syncAdminControls() {
    if (!this._initialized) return;
    const isAdmin = this._hass?.user?.is_admin === true;
    this.shadowRoot.querySelector("#manage-shows").hidden = !isAdmin;
    const refresh = this.shadowRoot.querySelector("#refresh-schedule");
    if (refresh) refresh.hidden = !isAdmin || !this._scheduleData;
    if (!isAdmin && this._manageOpen) this._closeManage();
  }

  async _refreshSchedule() {
    if (this._hass?.user?.is_admin !== true) return;
    const button = this.shadowRoot.querySelector("#refresh-schedule");
    const feedback = this.shadowRoot.querySelector("#refresh-feedback");
    button.disabled = true;
    feedback.hidden = false;
    feedback.textContent = this._t("refreshing");
    try {
      await this._hass.callWS({ type: `${DOMAIN}/refresh` });
      feedback.textContent = this._t("refreshed");
    } catch (error) {
      feedback.textContent = this._errorText(error);
    } finally {
      button.disabled = false;
    }
  }

  _renderScheduleContent() {
    const { shows, time_zone: zone } = this._scheduleData;
    const ui = this._ui;
    const locale = this._hass.locale?.language || navigator.language;
    const now = new Date();
    const today = ui.dateKey(now, zone);
    const query = this._viewerQuery.trim().toLocaleLowerCase();
    const filter = this._viewerFilter;
    const names = ui.displayNames(shows);
    const byId = new Map(shows.map((show) => [show.id, show]));
    const episodes = shows.flatMap((show) => show.episodes.map((episode) => ({ show, episode })));
    const byEpisode = ui.compareEpisodes;
    const matches = (show) => ui.showLabel(show).toLocaleLowerCase().includes(query);
    const thisWeek = ({ episode }) => {
      const days = ui.dayDifference(today, episode.date);
      return days >= 0 && days < 7;
    };
    const visible = episodes.filter(({ show }) => matches(show));
    const upcoming = (episode) => ui.eligible(episode) && !ui.isAired(episode, today, now);
    const active = this.shadowRoot.activeElement?.dataset.focusKey;
    const summary = this.shadowRoot.querySelector("#schedule-summary");
    const allUnavailable = shows.length > 0 && shows.every((show) => show.freshness === "unavailable");
    const metrics = [
      [allUnavailable ? "—" : episodes.filter(({ episode }) => episode.date === today).length, this._t("todayCount")],
      [allUnavailable ? "—" : episodes.filter(thisWeek).length, this._t("weekCount")],
      [shows.length, this._t("following")],
    ].map(([value, name]) => `<div><dt>${name}</dt><dd>${value}</dd></div>`).join("");
    if (summary.innerHTML !== metrics) summary.innerHTML = metrics;
    summary.hidden = false;

    let remaining = this._scheduleLimit;
    let omitted = false;
    const section = (name, groups) => {
      if (!groups.length) return "";
      const shown = groups.slice(0, remaining);
      remaining -= shown.length;
      omitted ||= shown.length < groups.length;
      if (!shown.length) return "";
      return `<section class="viewer-section"><h2>${name}</h2><div class="grid">${shown.map(
        ({ show, entries }) => this._scheduleTile(show, entries, name, now, today, locale, zone, names.get(show.id)),
      ).join("")}</div></section>`;
    };
    const grouped = (items) => {
      const groups = new Map();
      for (const { show, episode } of items) {
        if (!groups.has(show.id)) groups.set(show.id, { show, entries: [] });
        groups.get(show.id).entries.push(episode);
      }
      return Array.from(groups.values());
    };
    const unscheduled = shows.filter((show) => matches(show) && !show.episodes.some(upcoming))
      .sort((a, b) => a.name.localeCompare(b.name) || a.id - b.id);
    const statusGroups = new Map([
      [this._t("unavailable"), (show) => show.freshness === "unavailable"],
      [this._t("development"), (show) => show.status === "In Development"],
      [this._t("unknownStatus"), (show) => !show.status || show.status === "To Be Determined"],
      [this._t("ended"), (show) => show.status === "Ended"],
      [this._t("awaiting"), () => true],
    ].map(([label, test]) => [label, { test, groups: [] }]));
    for (const show of unscheduled) {
      const category = Array.from(statusGroups.values()).find(({ test }) => test(show));
      category.groups.push({ show, entries: [] });
    }
    const hasStale = this._scheduleUnavailable || shows.some((show) => show.freshness !== "fresh" || show.truncated);
    const content = this.shadowRoot.querySelector("#content");
    const relevant = visible.filter((entry) => upcoming(entry.episode) && (filter !== "next7" || thisWeek(entry)));
    const timing = filter === "unscheduled" ? "" : [
      section(this._t("today"), grouped(relevant.filter(({ episode }) => episode.date === today).sort(byEpisode))),
      section(this._t("upcoming"), grouped(relevant.filter(({ episode }) => episode.date > today).sort(byEpisode))),
      filter === "next7" ? "" : section(this._t("recentlyAired"), grouped(visible.filter(
        ({ episode }) => episode.confirmed !== false && ui.isAired(episode, today, now) && ui.dayDifference(episode.date, today) < 7,
      ).sort((a, b) => byEpisode(b, a)))),
    ].join("");
    const lifecycle = filter === "next7" ? "" : Array.from(statusGroups, ([name, { groups }]) => section(name, groups)).join("");
    content.innerHTML = `
      ${hasStale ? `<p class="schedule-warning">${this._label("uncertain")} ${this._label("counts")}</p>` : ""}
      ${timing}${lifecycle}
      ${omitted ? `<button id="more-schedule" type="button">${this._label("more")}</button>` : ""}
      ${!shows.length ? this._emptyState() : !timing && !lifecycle ? `<p class="empty">${this._label("noMatches")}</p>` : ""}
    `;
    content.querySelectorAll("[data-show-details]").forEach((button) => {
      button.addEventListener("click", () => this._openShowDetails(byId.get(Number(button.dataset.showDetails)), button));
    });
    content.querySelector("#more-schedule")?.addEventListener("click", () => {
      this._scheduleLimit += 45;
      this._renderContent();
      content.querySelector("#more-schedule")?.focus({ preventScroll: true });
    });
    if (active) Array.from(content.querySelectorAll("[data-focus-key]")).find(
      (button) => button.dataset.focusKey === active,
    )?.focus({ preventScroll: true });
    this._syncAdminControls();
  }

  _scheduleTile(show, episodes, group, now, today, locale, zone, name) {
    const ui = this._ui;
    const image = ui.safeHttps(show.image);
    const channel = show.web_channel || show.network;
    const freshness = ui.freshnessLabel(show.freshness, this._hass);
    const episodeList = episodes.slice(0, 3).map((episode) => {
      const relative = ui.countdown(episode, now, today, locale);
      const premiere = episode.number === 1 && episode.type === "regular";
      return `<li><strong>${ui.escapeHtml(ui.episodeLabel(episode, this._hass))}</strong>
        <span>${ui.escapeHtml(ui.formatEpisodeTime(episode, this._hass, zone, today))}${episode.runtime ? ` · ${this._label("minute", { count: episode.runtime })}` : ""}</span>
        ${premiere ? `<span class="episode-tag">${this._label("premiere")}</span>` : ""}
        ${relative ? `<span>${ui.escapeHtml(relative)}</span>` : ui.isAired(episode, today, now) ? `<span>${this._label("aired")}</span>` : ""}
      </li>`;
    }).join("");
    return `<article class="card schedule-tile">
      <div class="poster-wrap">${image ? `<img class="poster" src="${ui.escapeHtml(image)}" alt="" loading="lazy">` : '<div class="poster placeholder" aria-hidden="true">TV</div>'}</div>
      <div class="content">
        <button class="show-link" type="button" data-show-details="${show.id}" data-focus-key="${ui.escapeHtml(group)}:${show.id}"
          aria-label="${this._label("openDetails", { name })}">${ui.escapeHtml(name)}</button>
        ${channel ? `<div class="detail">${ui.escapeHtml(channel)}</div>` : ""}
        ${episodeList ? `<ul class="episode-lines">${episodeList}</ul>` : ""}
        ${episodes.length > 3 ? `<div class="detail">${this._label("extraEpisodes", { count: episodes.length - 3 })}</div>` : ""}
        ${show.truncated ? `<div class="detail">${this._label("partial")}</div>` : ""}
        ${freshness ? `<div class="detail stale-warning">${ui.escapeHtml(freshness)}</div>` : ""}
      </div>
    </article>`;
  }

  _openShowDetails(show, opener) {
    if (!show) return;
    const ui = this._ui;
    const dialog = this.shadowRoot.querySelector("#show-detail-dialog");
    const image = ui.safeHttps(show.image);
    const link = ui.safeHttps(show.url);
    const detail = { showId: show.id, entityId: show.entity_id, markup: null };
    this._showDetail = detail;
    dialog.innerHTML = `<div class="show-detail-header">
      ${image ? `<img src="${ui.escapeHtml(image)}" alt="">` : ""}
      <div><h2 id="show-detail-title">${ui.escapeHtml(show.name)}</h2>
        <p id="show-detail-status"></p>
        <p id="show-detail-seasons" hidden></p>
      </div>
      <button id="close-show-detail" type="button" autofocus data-message="close">${this._label("close")}</button>
    </div>
    <p id="show-summary" role="status">${this._label("loadingDescription")}</p>
    <p id="show-detail-freshness" class="muted" role="status"></p>
    <section id="show-reminder" class="notice" role="status"></section>
    <div id="show-detail-schedule"></div>
    <div class="show-detail-actions">
      ${link ? `<a href="${ui.escapeHtml(link)}" target="_blank" rel="noopener noreferrer">TVmaze</a>` : ""}
      <button id="show-entity-info" type="button" data-message="entity">${this._label("entity")}</button>
      ${this._hass.user?.is_admin === true ? `<button id="show-detail-manage" type="button" data-message="manage">${this._label("manage")}</button>` : ""}
    </div>`;
    dialog.querySelector("#close-show-detail").onclick = () => dialog.close();
    dialog.querySelector("#show-entity-info")?.addEventListener("click", () => {
      dialog.close();
      ui.openEntityInfo(this, detail.entityId);
    });
    dialog.querySelector("#show-detail-manage")?.addEventListener("click", () => {
      dialog.close();
      this._openManage();
    });
    dialog.addEventListener("close", () => {
      if (this._showDetail !== detail) return;
      this._showDetail = null;
      if (!this._manageOpen) {
        const target = opener.isConnected ? opener : Array.from(this.shadowRoot.querySelectorAll("[data-focus-key]")).find(
          (button) => button.dataset.focusKey === opener.dataset.focusKey,
        ) || this.shadowRoot.querySelector("#viewer-search");
        target?.focus();
      }
    }, { once: true });
    dialog.showModal();
    this._updateShowDetails();
    const summary = dialog.querySelector("#show-summary");
    this._hass.callWS({ type: `${DOMAIN}/show_details`, show_id: show.id })
      .then(({ summary: text }) => { summary.textContent = text || this._t("noDescription"); })
      .catch(() => { summary.textContent = this._t("descriptionError"); });
  }

  _updateShowDetails() {
    const detail = this._showDetail;
    if (!detail) return;
    const dialog = this.shadowRoot.querySelector("#show-detail-dialog");
    if (!dialog.open) return;
    const snapshot = this._scheduleUnavailable ? null : this._scheduleData;
    const show = snapshot?.shows.find(({ id }) => id === detail.showId);
    if (snapshot && !show) {
      dialog.close();
      return;
    }

    const scrollTop = dialog.scrollTop;
    const episodeId = this.shadowRoot.activeElement?.dataset.detailEpisodeId;
    const freshness = dialog.querySelector("#show-detail-freshness");
    const seasons = dialog.querySelector("#show-detail-seasons");
    let markup = `<p class="muted">${this._label("returnDates")}</p>`;
    let freshnessText = this._t("unavailable");
    const info = dialog.querySelector("#show-entity-info");
    info.hidden = !show || !this._hass.states?.[show.entity_id];
    const reminder = dialog.querySelector("#show-reminder");
    reminder.hidden = !show;
    const manage = dialog.querySelector("#show-detail-manage");
    if (manage) manage.hidden = this._hass.user?.is_admin !== true;
    if (show) {
      const { time_zone: zone } = snapshot;
      const locale = this._hass.locale?.language || navigator.language;
      const ui = this._ui;
      const now = new Date();
      const today = ui.dateKey(now, zone);
      const stamp = Date.parse(show.last_successful_update);
      const full = new Intl.DateTimeFormat(locale, {
        timeZone: zone, dateStyle: "medium", timeStyle: "short", ...ui.clockOptions(this._hass),
      });
      const checked = Number.isFinite(stamp) ? full.format(stamp) : this._t("unknown");
      freshnessText = [
        ui.freshnessLabel(show.freshness, this._hass) || this._t("fresh"),
        show.truncated && this._t("partial"),
        this._t("checked", { time: checked }),
      ].filter(Boolean).join(" · ");
      const lines = this._reminderLines(show, full);
      if (reminder.textContent !== lines.join("")) {
        reminder.replaceChildren(...lines.map((text, index) => {
          const line = document.createElement(index ? "p" : "strong");
          line.textContent = text;
          return line;
        }));
      }
      detail.entityId = show.entity_id;
      dialog.querySelector("#show-detail-title").textContent = ui.displayNames(snapshot.shows).get(show.id);
      dialog.querySelector("#show-detail-status").textContent =
        [this._showStatus(show.status), show.web_channel || show.network].filter(Boolean).join(" · ");
      const numbers = [...new Set(show.episodes.map((episode) => episode.season).filter(Number.isInteger))].sort((a, b) => a - b);
      seasons.hidden = !numbers.length;
      seasons.textContent = numbers.length ? this._t("seasons", { numbers: numbers.join(", ") }) : "";
      const upcoming = show.episodes.filter((episode) => ui.eligible(episode) && !ui.isAired(episode, today, now));
      const recent = show.episodes.filter((episode) => episode.confirmed !== false && ui.isAired(episode, today, now)).reverse();
      const unconfirmed = show.episodes.filter((episode) => episode.confirmed === false || (!ui.eligible(episode) && !ui.isAired(episode, today, now)));
      markup = this._detailEpisodeList(this._t("coming"), upcoming, today, zone) +
        this._detailEpisodeList(this._t("recentEpisodes"), recent, today, zone) +
        (unconfirmed.length ? this._detailEpisodeList(this._t("unconfirmed"), unconfirmed, today, zone) : "");
    } else {
      seasons.hidden = true;
    }
    if (freshness.textContent !== freshnessText) freshness.textContent = freshnessText;
    if (detail.markup !== markup) {
      const schedule = dialog.querySelector("#show-detail-schedule");
      schedule.innerHTML = markup;
      detail.markup = markup;
      if (episodeId) {
        const target = schedule.querySelector(`[data-detail-episode-id="${CSS.escape(episodeId)}"]`) ||
          dialog.querySelector("#close-show-detail");
        target.focus({ preventScroll: true });
      }
    }
    dialog.scrollTop = scrollTop;
  }

  _showStatus(status) {
    const key = {
      "In Development": "development", "Running": "running",
      "To Be Determined": "unknownStatus", "Ended": "ended",
    }[status];
    return key ? this._t(key) : status || this._t("unknownStatus");
  }

  _reminderLines(show, formatter) {
    const reminder = show.reminder;
    const parts = [this._t("reminder")];
    if (reminder?.status === "scheduled") {
      const next = show.episodes.find((episode) => episode.id === reminder.episode_id);
      parts.push(this._t("scheduled", {
        time: formatter.format(new Date(reminder.at)), episode: ui.episodeLabel(next || {}, this._hass),
      }));
      if (reminder.requires_refresh) parts.push(this._t("requiresRefresh"));
    } else if (["disabled", "date_only", "not_scheduled", "leads_passed"].includes(reminder?.status)) {
      parts.push(this._t(reminder.status));
    } else {
      parts.push(this._t(reminder ? "reminderStale" : "reminderUnknown"));
    }
    parts.push(this._t("eventHint"));
    return parts;
  }

  _detailEpisodeList(label, episodes, today, zone) {
    const ui = this._ui;
    return `<section><h3>${label}</h3>
      ${episodes.length ? `<ul class="detail-episodes">${episodes.map((episode) => {
        const url = ui.safeHttps(episode.url);
        const title = ui.escapeHtml(ui.episodeLabel(episode, this._hass));
        const link = url ? `<a href="${ui.escapeHtml(url)}" data-detail-episode-id="${ui.escapeHtml(episode.id)}"
          target="_blank" rel="noopener noreferrer">${title}</a>` : title;
        return `<li><div>${link}</div>
          <span>${ui.escapeHtml(ui.formatEpisodeTime(episode, this._hass, zone, today))}${episode.runtime ? ` · ${this._label("minute", { count: episode.runtime })}` : ""}</span></li>`;
      }).join("")}</ul>` : `<p class="muted">${this._label("noKnown")}</p>`}</section>`;
  }

  async _openManage() {
    if (this._hass?.user?.is_admin !== true) return;
    if (!this._manageOpen) {
      this._manageOpener = this.shadowRoot.activeElement;
      this._manageScrollTop = 0;
    }
    this._manageOpen = true;
    const generation = ++this._manageGeneration;
    this._manageData = null;
    this._manageBusy = true;
    this._manageError = "";
    this._manageWarning = "";
    this._resetSearch();
    this._pendingRemoveId = null;
    this._renderManage("#close-manage");
    try {
      const result = await this._hass.callWS({ type: `${DOMAIN}/config` });
      if (generation === this._manageGeneration) this._manageData = result;
    } catch (error) {
      if (generation === this._manageGeneration) this._manageError = this._t("loadError");
    } finally {
      if (generation === this._manageGeneration) {
        this._manageBusy = false;
        this._renderManage(this._manageError ? "#retry-config" : "#show-search");
      }
    }
  }

  _closeManage() {
    this._manageGeneration++;
    this._manageOpen = false;
    this._manageData = null;
    this._manageBusy = false;
    this._manageError = "";
    this._manageWarning = "";
    this._pendingRemoveId = null;
    this._pendingAction = null;
    this._resetSearch();
    this._cancelShowMutation();
    this._manageScrollTop = 0;
    const host = this.shadowRoot.querySelector("#dialog-host");
    if (host) {
      if (host.open) host.close();
      host.innerHTML = "";
    }
    const opener = this._manageOpener?.isConnected && !this._manageOpener.closest?.("dialog:not([open])")
      ? this._manageOpener : this.shadowRoot.querySelector("#manage-shows");
    opener?.focus?.({ preventScroll: true });
    this._manageOpener = null;
  }

  _trapManageFocus(event) {
    if (event.key !== "Tab") return;
    const targets = Array.from(event.currentTarget.querySelectorAll(
      "button:not([disabled]), input:not([disabled]), a[href]",
    )).filter((node) => node.getClientRects().length);
    const active = this.shadowRoot.activeElement;
    if (!targets.length || (active !== targets[event.shiftKey ? 0 : targets.length - 1] && targets.includes(active))) return;
    event.preventDefault();
    targets[event.shiftKey ? targets.length - 1 : 0].focus();
  }

  _resetSearch(query = "", target = null) {
    this._searchGeneration++;
    this._searchQuery = query;
    this._changeMatchId = target;
    this._searchResults = null;
    this._searchState = "idle";
    this._submittedSearch = null;
    this._pendingChange = null;
  }

  _syncManagedShows(shows) {
    const ids = new Set(shows.map((show) => show.id));
    const previous = this._visibleIds;
    this._visibleIds = ids;
    if (!this._manageOpen || !this._manageData || this._manageBusy || !previous) return;
    if (ids.size === previous.size && [...ids].every((id) => previous.has(id))) return;
    // Another administrator may have removed the current target during a search.
    this._resetSearch(this._searchQuery);
    this._pendingRemoveId = null;
    this._manageWarning = "";
    const generation = ++this._manageGeneration;
    this._manageBusy = true;
    this._renderManage();
    this._hass.callWS({ type: `${DOMAIN}/config` }).then((result) => {
      if (generation === this._manageGeneration) this._manageData = result;
    }).catch(() => {
      if (generation !== this._manageGeneration) return;
      this._manageData = null;
      this._manageError = this._t("loadError");
    }).finally(() => {
      if (generation !== this._manageGeneration) return;
      this._manageBusy = false;
      this._renderManage(this._manageError ? "#retry-config" : "#show-search");
    });
  }

  _renderManage(focus) {
    const host = this.shadowRoot.querySelector("#dialog-host");
    if (!host || !this._manageOpen) return;
    const previousBody = host.querySelector(".dialog-body");
    if (previousBody) this._manageScrollTop = previousBody.scrollTop;
    const active = this.shadowRoot.activeElement;
    const priorId = active?.id && active !== host ? active.id : null;
    const priorPosition = active?.selectionStart;
    const error = this._manageError;
    const warning = this._manageWarning;
    host.innerHTML = `
      <div class="dialog-header">
        <div><h2 id="manage-title">${this._label("manage")}</h2><p>${this._label("manageHint")}</p></div>
        <button id="close-manage" class="icon-button" type="button" aria-label="${this._label("close")}">×</button>
      </div>
      <div class="dialog-body">
        ${error || warning ? `<div tabindex="-1" id="manage-message" role="alert" class="notice ${error ? "error" : "warning"}">${this._escape(error || warning)}</div>` : ""}
        ${this._manageData ? this._manageBody() : this._manageBusy
          ? `<div class="loading" role="status">${this._label("loadingShows")}</div>`
          : `<button type="button" id="retry-config" class="primary-button">${this._label("retry")}</button>`}
      </div>`;
    host.querySelector("#close-manage").addEventListener("click", () => this._closeManage());
    host.querySelector("#retry-config")?.addEventListener("click", () => this._openManage());
    const searchForm = host.querySelector("#show-search-form");
    if (searchForm) searchForm.addEventListener("submit", (event) => this._searchShows(event));
    const searchInput = host.querySelector("#show-search");
    if (searchInput) searchInput.addEventListener("input", () => {
      this._searchQuery = searchInput.value;
      // Keep the actual input in place for IME composition and caret movement.
      this._resetSearch(this._searchQuery, this._changeMatchId);
      const results = host.querySelector("#search-results");
      if (results) results.innerHTML = "";
      const button = host.querySelector("#submit-search");
      if (button) {
        button.disabled = !this._searchQuery.trim();
        button.textContent = this._t("search");
      }
    });
    host.querySelector("#retry-search")?.addEventListener("click", (event) => this._searchShows(event));
    host.querySelectorAll("[data-remove-id]").forEach((button) => {
      button.addEventListener("click", () => {
        this._pendingRemoveId = Number(button.dataset.removeId);
        this._resetSearch();
        this._manageError = "";
        this._renderManage("[data-cancel-remove]");
      });
    });
    host.querySelector("[data-cancel-remove]")?.addEventListener("click", () => {
      const id = this._pendingRemoveId;
      this._pendingRemoveId = null;
      this._renderManage(`[data-remove-id="${id}"]`);
    });
    host.querySelectorAll("[data-confirm-remove]").forEach((button) => {
      button.addEventListener("click", () => this._removeShow(Number(button.dataset.confirmRemove)));
    });
    host.querySelectorAll("[data-add-id]").forEach((button) => {
      button.addEventListener("click", () => {
        const id = Number(button.dataset.addId);
        if (this._changeMatchId !== null) this._changeShowMatch(id);
        else this._addShow(id);
      });
    });
    host.querySelectorAll("[data-change-match-id]").forEach((button) => {
      button.addEventListener("click", () => {
        const id = Number(button.dataset.changeMatchId);
        const show = this._managedShow(id);
        if (!show) return;
        this._pendingRemoveId = null;
        this._resetSearch(show.entered_name || show.canonical_name, id);
        this._manageError = "";
        this._renderManage("#show-search");
        host.querySelector("#show-search")?.select();
      });
    });
    host.querySelector("#cancel-change-match")?.addEventListener("click", () => {
      const id = this._changeMatchId;
      this._resetSearch();
      this._manageError = "";
      this._renderManage(`[data-change-match-id="${id}"]`);
    });
    host.querySelector("#cancel-replacement")?.addEventListener("click", () => {
      const id = this._pendingChange;
      this._pendingChange = null;
      this._renderManage(`[data-add-id="${id}"]`);
    });
    host.querySelector("#confirm-replacement")?.addEventListener("click", () => {
      this._changeShowMatch(this._pendingChange, true);
    });

    if (!host.open) host.showModal?.();
    const body = host.querySelector(".dialog-body");
    if (body) body.scrollTop = this._manageScrollTop;
    const preferred = focus ? host.querySelector(focus) : priorId && host.querySelector(`#${priorId}`);
    const target = preferred && !preferred.disabled ? preferred : host.querySelector("#close-manage");
    target?.focus?.({ preventScroll: true });
    if (target === searchInput && priorId === "show-search" && priorPosition != null) {
      searchInput.setSelectionRange?.(priorPosition, priorPosition);
    }
    if (focus) target?.scrollIntoView?.({ block: "nearest" });
  }

  _managedShow(id) {
    return this._manageData?.shows.find((show) => show.tvmaze_id === id);
  }

  _manageBody() {
    const { shows, max_shows: limit } = this._manageData;
    const changing = this._managedShow(this._changeMatchId);
    const atLimit = shows.length >= limit && !changing;
    const disabled = this._manageBusy ? "disabled" : "";
    const pending = this._searchState === "pending";
    return `
      <section class="manage-section">
        <div class="manage-section-heading">
          <h3>${this._label(changing ? "match" : "addTitle")}</h3>
          ${changing ? `<button id="cancel-change-match" type="button" class="text-button" ${disabled}>${this._label("cancel")}</button>` : ""}
        </div>
        ${changing ? `<div class="helper">${this._label("chooseFor", { show: ui.showLabel(changing) })}</div>` : ""}
        ${atLimit ? `<div class="helper">${this._label("atLimit", { count: limit })}</div>` : `
          <form id="show-search-form" class="search-form">
            <input id="show-search" type="search" maxlength="100" autocomplete="off" aria-label="${this._label("find")}"
              aria-controls="search-results" placeholder="${this._label("find")}" value="${this._escapeAttr(this._searchQuery)}" ${disabled}>
            <button id="submit-search" class="primary-button" type="submit"
              ${disabled || pending || !this._searchQuery.trim() ? "disabled" : ""}>${this._label("search")}</button>
          </form>
          <div id="search-results">${this._searchResultsMarkup()}</div>`}
      </section>
      <section class="manage-section">
        <div class="manage-section-heading">
          <h3>${this._label("following")}</h3>
          <span>${shows.length} / ${limit}</span>
        </div>
        ${shows.length ? `<div class="manage-list">${shows.map((show) => this._manageShowRow(show)).join("")}</div>` :
          `<div class="inline-empty">${this._label("noneFollowed")}</div>`}
      </section>`;
  }

  _referenceList(show) {
    return show.references?.length ? `<span class="row-meta">${this._label("references")} · ${this._escape(show.references.join(", "))}</span>` : "";
  }

  _manageShowRow(show) {
    const name = this._escape(ui.showLabel(show));
    const id = this._escapeAttr(show.tvmaze_id);
    const disabled = this._manageBusy ? "disabled" : "";
    if (show.tvmaze_id === this._pendingRemoveId) {
      return `<div class="manage-row confirm-row">
        <div id="remove-description" class="row-copy">
          <strong>${this._label("removeAsk", { show: ui.showLabel(show) })}</strong>
          <span class="row-meta">${this._label("removeHint")}</span>${this._referenceList(show)}
        </div>
        <div class="row-actions">
          <button type="button" class="secondary-button" data-cancel-remove aria-describedby="remove-description" ${disabled}>${this._label("cancel")}</button>
          <button type="button" class="danger-button" data-confirm-remove="${id}" aria-describedby="remove-description"
            aria-label="${this._label("remove")} ${name}" ${disabled}>${this._label(this._pendingAction?.type === "remove" ? "removing" : "remove")}</button>
        </div>
      </div>`;
    }
    const entered = show.entered_name && show.entered_name !== show.canonical_name;
    return `<div class="manage-row">
      <div class="row-copy">
        <strong>${name}</strong>
        ${entered ? `<span class="row-meta">${this._label("from", { title: show.entered_name })}</span>` : ""}
      </div>
      <div class="row-actions">
        <button type="button" class="text-button" data-change-match-id="${id}" aria-label="${this._label("change")} ${name}" ${disabled}>${this._label("change")}</button>
        <button type="button" class="text-button danger-text" data-remove-id="${id}" aria-label="${this._label("remove")} ${name}" ${disabled}>${this._label("remove")}</button>
      </div>
    </div>`;
  }

  _searchResultsMarkup() {
    if (this._searchState === "pending") return `<p role="status">${this._label("searching")}</p>`;
    if (this._searchState === "failed") return `<div class="search-failure">
      <p class="notice error" role="alert" id="search-error">${this._label("failedSearch")}</p>
      <button id="retry-search" class="secondary-button" aria-describedby="search-error" type="button">${this._label("retry")}</button>
    </div>`;
    if (this._searchResults === null) return "";
    if (!this._searchResults.length) {
      return `<p class="inline-empty search-empty" role="status">${this._label("noResults")}</p>`;
    }
    const current = this._managedShow(this._changeMatchId);
    const next = this._searchResults.find((item) => item.tvmaze_id === this._pendingChange);
    if (current && next) {
      const comparison = this._label("replace", { old: ui.showLabel(current), next: ui.showLabel(next) });
      const disabled = this._manageBusy ? "disabled" : "";
      return `<div class="manage-row confirm-row">
        <div id="replacement-description" class="row-copy">
          <strong>${comparison}</strong><span class="row-meta">${this._label("impact")}</span>
          ${this._referenceList(current)}
        </div>
        <div class="row-actions">
          <button id="cancel-replacement" type="button" class="secondary-button" aria-describedby="replacement-description" ${disabled}>${this._label("cancel")}</button>
          <button id="confirm-replacement" type="button" class="danger-button" aria-describedby="replacement-description"
            aria-label="${this._label("confirm")} · ${comparison}" ${disabled}>${this._label(this._manageBusy ? "saving" : "confirm")}</button>
        </div>
      </div>`;
    }
    return `<div class="search-results">
      <div role="status" class="helper">${this._label("results", { count: this._searchResults.length })}</div>
      ${this._searchResults.map((item) => this._candidateRow(item)).join("")}
    </div>`;
  }

  _candidateRow(candidate) {
    const id = candidate.tvmaze_id;
    const current = id === this._changeMatchId;
    const followed = candidate.already_added === true || Boolean(this._managedShow(id));
    const label = current ? "current" : followed ? "added" :
      this._pendingAction?.id === id ? "adding" : this._changeMatchId !== null ? "use" : "add";
    const name = this._escape(ui.showLabel(candidate));
    return `<div class="candidate-row">
      <div class="row-copy"><strong>${name}</strong>
        ${candidate.status ? `<span class="row-meta">${this._escape(this._showStatus(candidate.status))}</span>` : ""}
      </div>
      <button class="${followed ? "secondary-button" : "primary-button"}" type="button"
        data-add-id="${this._escapeAttr(id)}" aria-label="${this._label(label)} ${name}"
        ${followed || this._manageBusy || current ? "disabled" : ""}>${this._label(label)}</button>
    </div>`;
  }

  async _searchShows(event) {
    event.preventDefault();
    const query = this.shadowRoot.querySelector("#show-search")?.value.trim();
    if (!query || this._manageBusy || this._searchState === "pending") return;
    this._resetSearch(query, this._changeMatchId);
    this._pendingRemoveId = null;
    this._manageError = "";
    this._manageWarning = "";
    const generation = this._searchGeneration;
    this._searchState = "pending";
    this._renderManage("#show-search");
    try {
      const result = await this._hass.callWS({ type: `${DOMAIN}/search`, query });
      if (generation !== this._searchGeneration) return;
      if (result.query !== query || !Array.isArray(result.candidates)) throw new Error("Invalid search response");
      this._submittedSearch = { query, target: this._changeMatchId };
      this._searchState = "complete";
      this._searchResults = result.candidates;
    } catch {
      if (generation !== this._searchGeneration) return;
      this._searchState = "failed";
    }
    const focus = this._searchState === "failed" ? "#retry-search"
      : this._searchResults?.some((item) => !item.already_added) ? "[data-add-id]:not([disabled])" : "#show-search";
    this._renderManage(focus);
  }

  _selectedCandidate(id) {
    const search = this._submittedSearch;
    return !this._manageBusy && search && this._searchQuery.trim() === search.query &&
      this._changeMatchId === search.target && !this._managedShow(id) &&
      this._searchResults?.some((item) => item.tvmaze_id === id && !item.already_added);
  }

  async _addShow(tvmazeId) {
    if (this._changeMatchId !== null || !this._selectedCandidate(tvmazeId)) return;
    await this._saveChange("add", {
      type: `${DOMAIN}/add`, query: this._submittedSearch.query, tvmaze_id: tvmazeId,
    });
  }

  async _removeShow(tvmazeId) {
    if (this._manageBusy || this._pendingRemoveId !== tvmazeId || !this._managedShow(tvmazeId)) return;
    await this._saveChange("remove", { type: `${DOMAIN}/remove`, tvmaze_id: tvmazeId });
  }

  async _changeShowMatch(tvmazeId, confirmed = false) {
    if (!this._managedShow(this._changeMatchId) || !this._selectedCandidate(tvmazeId)) return;
    if (!confirmed || this._pendingChange !== tvmazeId) {
      this._pendingChange = tvmazeId;
      this._renderManage("#cancel-replacement");
      return;
    }
    await this._saveChange("change", {
      type: `${DOMAIN}/change_match`, old_tvmaze_id: this._changeMatchId,
      tvmaze_id: tvmazeId, query: this._submittedSearch.query, confirm_device_change: true,
    });
  }

  async _saveChange(type, request) {
    const generation = this._manageGeneration;
    const id = request.tvmaze_id;
    const shows = this._manageData.shows;
    const index = shows.findIndex((show) => show.tvmaze_id === id);
    this._manageBusy = true;
    this._pendingAction = { type, id };
    this._manageError = "";
    this._manageWarning = "";
    this._beginShowMutation(shows.length + (type === "remove" ? -1 : type === "add" ? 1 : 0), type === "change" ? id : null);
    this._renderManage();
    let focus = "#show-search";
    try {
      const result = await this._hass.callWS(request);
      if (generation !== this._manageGeneration) return;
      this._manageData = result;
      this._pendingRemoveId = null;
      this._resetSearch();
      if (result.reloaded === false) this._manageWarning = this._t("reloadFailed");
      if (type === "remove" && result.shows.length) {
        const next = result.shows[Math.min(index, result.shows.length - 1)];
        focus = `[data-remove-id="${next.tvmaze_id}"]`;
      } else if (type === "change" || result.shows.length >= result.max_shows) {
        focus = `[data-change-match-id="${id}"]`;
      }
    } catch (error) {
      if (generation !== this._manageGeneration) return;
      this._manageError = this._errorText(error, "saveFailed");
      if (["unknown_show", "invalid_selection", "duplicate_show"].includes(error?.code)) {
        this._resetSearch(this._searchQuery);
        this._pendingRemoveId = null;
        if (error.code === "unknown_show") {
          this._manageData = null;
          this._manageError = this._t("changed");
        }
      }
    } finally {
      if (generation === this._manageGeneration) {
        this._pendingAction = null;
        this._manageBusy = false;
        this._cancelShowMutation();
        this._renderManage(this._manageError || this._manageWarning ? "#manage-message" : focus);
      }
    }
  }

  _errorText(error, fallback = "requestError") {
    return this._t(["cannot_connect", "invalid_selection", "duplicate_show"].includes(error?.code) ? error.code : fallback);
  }

  _showFromState(entityId, state) {
    const attr = state.attributes || {};
    const airing = this._airingDate(attr);
    const now = new Date();
    const localDate = airing ? this._dateKey(airing) : attr.air_date || null;
    const todayKey = this._dateKey(now);
    const hasEpisode = attr.next_episode_found === true;
    let group = "unscheduled";

    if (hasEpisode && ((airing && airing <= now) || (localDate && localDate < todayKey))) {
      group = "recent";
    } else if (hasEpisode && localDate === todayKey) {
      group = "today";
    } else if (hasEpisode) {
      group = "upcoming";
    } else if (state.state === "Ended" || attr.show_status === "Ended") {
      group = "ended";
    }

    return {
      entityId,
      state,
      attr,
      airing,
      group,
      name: attr.show_label || attr.show_name || state.attributes.friendly_name || entityId,
      hasEpisode,
      recentEpisode: false,
    };
  }

  _recentNextFromShow(show) {
    if (show.group !== "recent") return null;
    const localDate = show.airing ? this._dateKey(show.airing) : show.attr.air_date;
    const dayDifference = this._dayDifference(this._dateKey(new Date()), localDate);
    return dayDifference === 0 || dayDifference === -1 ? show : null;
  }

  _recentFromShow(show) {
    const { attr } = show;
    if (attr.previous_episode_id == null) return null;
    const airing = this._airingDate({ air_stamp: attr.previous_air_stamp, air_time: attr.previous_air_time });
    const date = airing ? this._dateKey(airing) : attr.previous_air_date;
    if (!date) return null;
    const dayDifference = this._dayDifference(this._dateKey(new Date()), date);
    if (dayDifference !== 0 && dayDifference !== -1) return null;

    return {
      ...show,
      airing,
      group: "recent",
      hasEpisode: true,
      recentEpisode: true,
    };
  }

  _section(title, shows) {
    if (!shows.length) return "";
    return `
      <section class="viewer-section">
        <h2>${this._escape(title)}</h2>
        <div class="grid">${shows.map((show) => this._card(show)).join("")}</div>
      </section>
    `;
  }

  _card(show) {
    const { attr, airing, hasEpisode, recentEpisode } = show;
    const picture = this._safeUrl(attr.entity_picture);
    const channel = attr.web_channel || attr.network;
    const episodeCode = recentEpisode ? attr.previous_episode_code || "" : attr.episode_code || "";
    const episodeName = recentEpisode ? attr.previous_episode_name || "" : attr.episode_name || "";
    const titleLine = hasEpisode
      ? [episodeCode, episodeName].filter(Boolean).join(" · ") || this._t(recentEpisode ? "previous" : "next")
      : this._noEpisodeText(attr.show_status, show.state.state);
    const whenAttr = recentEpisode
      ? { air_date: attr.previous_air_date, air_time: attr.previous_air_time }
      : attr;
    const when = hasEpisode ? this._friendlyAiring(airing, whenAttr) : "";
    const finalEpisode = show.group === "ended" && attr.final_episode_code
      ? `${this._t("lastListed")} · ${attr.final_episode_code}${attr.final_episode_name ? ` · ${attr.final_episode_name}` : ""}`
      : "";
    const runtime = recentEpisode ? null : attr.runtime;
    const freshness = this._freshnessWarning(show);

    return `
      <article class="card" data-entity-id="${this._escapeAttr(show.entityId)}" tabindex="0" role="button" aria-label="${this._label("openDetails", { name: show.name })}">
        <div class="poster-wrap">
          ${picture ? `<img class="poster" src="${this._escapeAttr(picture)}" alt="" loading="lazy">` : `<div class="poster placeholder">TV</div>`}
        </div>
        <div class="content">
          <div class="show-name">${this._escape(show.name)}</div>
          <div class="episode">${this._escape(titleLine)}</div>
          ${when ? `<div class="detail">${when}</div>` : ""}
          ${channel ? `<div class="detail">${this._escape(channel)}</div>` : ""}
          ${finalEpisode ? `<div class="detail muted">${this._escape(finalEpisode)}</div>` : ""}
          ${runtime ? `<div class="detail muted">${this._label("minute", { count: runtime })}</div>` : ""}
          ${freshness ? `<div class="detail stale-warning" role="status">${this._escape(freshness)}</div>` : ""}
        </div>
      </article>
    `;
  }

  _freshnessWarning(show) {
    const attr = show.attr;
    if (attr.last_attempt_successful === false) {
      if (show.state.state === "unavailable" || show.state.state === "unknown") {
        return this._t("notYet");
      }
      return this._t("checkFailed");
    }
    const timestamp = Date.parse(attr.last_successful_update);
    if (!Number.isFinite(timestamp)) return "";
    const interval = Number(attr.poll_interval_hours);
    if (!Number.isFinite(interval) || interval <= 0) return "";
    const hours = (Date.now() - timestamp) / 3600000;
    const period = attr.show_status === "Ended" && !show.hasEpisode ? 30 * 24 : interval;
    if (hours >= period + 1) {
      return this._t("overdue");
    }
    return "";
  }

  _friendlyAiring(airing, attr) {
    if (!airing) {
      return this._escape([attr.air_date, this._t("timeTbd")].filter(Boolean).join(" · "));
    }

    const time = this._dateFormatter("time").format(airing);
    const todayKey = this._dateKey(new Date());
    const airingKey = this._dateKey(airing);
    const dayDifference = this._dayDifference(todayKey, airingKey);

    if (dayDifference === 0) {
      const suffix = airing <= new Date() ? this._label("airedAt", { time }) : this._escape(time);
      return `<strong>${this._label("today")}</strong> · ${suffix}`;
    }
    if (dayDifference === 1) {
      return `<strong>${this._label("tomorrow")}</strong> · ${this._escape(time)}`;
    }
    if (dayDifference === -1) {
      return `<strong>${this._label("yesterday")}</strong> · ${this._escape(time)}`;
    }
    if (dayDifference < -1) {
      return `${new Intl.RelativeTimeFormat(ui.language(this._hass)).format(dayDifference, "day")} · ${this._escape(time)}`;
    }

    const date = this._dateFormatter("shortDate").format(airing);
    return `${this._escape(date)} · ${this._escape(time)}`;
  }

  _timeZone() {
    return this._hass?.config?.time_zone || undefined;
  }

  _dateFormatter(kind) {
    const zone = this._timeZone();
    const locale = kind === "key" ? "en-CA" : (this._hass?.locale?.language || navigator.language);
    const key = `${kind}:${locale}:${zone || "local"}:${this._hass?.locale?.time_format}`;
    if (!this._dateFormatters.has(key)) {
      const options = zone ? { timeZone: zone } : {};
      if (kind === "key") Object.assign(options, { year: "numeric", month: "2-digit", day: "2-digit" });
      else if (kind === "time") Object.assign(options, { hour: "numeric", minute: "2-digit", ...ui.clockOptions(this._hass) });
      else Object.assign(options, { weekday: "short", day: "numeric", month: "short", year: "numeric" });
      this._dateFormatters.set(key, new Intl.DateTimeFormat(locale, options));
    }
    return this._dateFormatters.get(key);
  }

  _dateKey(value) {
    const parts = Object.fromEntries(
      this._dateFormatter("key").formatToParts(value).map((part) => [part.type, part.value])
    );
    return `${parts.year}-${parts.month}-${parts.day}`;
  }

  _dayDifference(fromKey, toKey) {
    const [fromYear, fromMonth, fromDay] = fromKey.split("-").map(Number);
    const [toYear, toMonth, toDay] = toKey.split("-").map(Number);
    const fromDate = Date.UTC(fromYear, fromMonth - 1, fromDay);
    const toDate = Date.UTC(toYear, toMonth - 1, toDay);
    return Math.round((toDate - fromDate) / 86400000);
  }

  _noEpisodeText(status, state) {
    if (state === "unavailable" || state === "unknown") return this._t("unavailable");
    if (status === "Ended" || state === "Ended") return this._t("noMore");
    if (status === "In Development") return this._t("development");
    if (status === "To Be Determined") return this._t("tbd");
    return this._t("noUpcoming");
  }

  _dateFromStamp(stamp) {
    if (!stamp) return null;
    const value = new Date(stamp);
    return Number.isNaN(value.getTime()) ? null : value;
  }

  _airingDate(attr) {
    if (attr.airtime_confirmed === false || !attr.air_time) return null;
    return this._dateFromStamp(attr.air_stamp);
  }

  _sortValue(show) {
    if (show.airing) return show.airing.getTime();
    if (show.group === "unscheduled") return Number.MAX_SAFE_INTEGER - 1;
    return Number.MAX_SAFE_INTEGER;
  }

  _emptyState() {
    const guidance = this._t(this._hass?.user?.is_admin === true ? "useManage" : "askAdmin");
    return `<div class="empty"><strong>${this._label("noShows")}</strong><span>${this._escape(guidance)}</span></div>`;
  }

  _safeUrl(value) {
    if (!value) return null;
    try {
      const url = new URL(value, window.location.origin);
      return ["http:", "https:"].includes(url.protocol) ? url.href : null;
    } catch (_err) {
      return null;
    }
  }

  _escape(value) {
    return String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#039;");
  }

  _escapeAttr(value) {
    return this._escape(value);
  }

  _styles() {
    return `
      :host { --tv-monitor-muted: color-mix(in srgb, var(--primary-text-color) 82%, var(--card-background-color)); display: block; min-height: 100%; background: var(--primary-background-color); color: var(--primary-text-color); }
      [hidden] { display: none !important; }
      .header-actions, .show-detail-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
      .schedule-summary { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin: 0 0 22px; }
      .schedule-summary div { padding: clamp(8px, 2vw, 18px); border: 1px solid var(--divider-color);
        border-radius: 12px; background: var(--card-background-color); display: flex; flex-direction: column-reverse; justify-content: flex-end; gap: 4px; }
      .schedule-summary dt { color: var(--tv-monitor-muted); overflow-wrap: anywhere; }
      .schedule-summary dd { margin: 0; font-size: clamp(1.35rem, 3vw, 2rem); font-variant-numeric: tabular-nums; font-weight: 650; }
      .schedule-warning { border-inline-start: 3px solid var(--primary-color); padding-inline-start: 10px; color: var(--primary-text-color); }
      .card.schedule-tile { cursor: default; }
      .schedule-tile .content { min-width: 0; }
      .schedule-tile .show-link { color: var(--primary-text-color); font: inherit; font-weight: 700;
        background: none; border: 0; text-align: start; padding: 4px 0; min-height: 32px;
        cursor: pointer; text-decoration: underline; text-underline-offset: 3px; overflow-wrap: anywhere; }
      .episode-lines, .detail-episodes { list-style: none; padding: 0; margin: 8px 0; }
      .episode-lines li, .detail-episodes li { display: grid; gap: 3px; padding: 7px 0; border-top: 1px solid var(--divider-color); }
      .episode-lines span, .detail-episodes span { font-size: .9em; color: var(--tv-monitor-muted); }
      .episode-lines .episode-tag { color: var(--primary-text-color); font-weight: 600; }
      #show-detail-dialog { box-sizing: border-box; max-width: min(680px, calc(100vw - 24px));
        width: 100%; max-height: 88vh; overflow-y: auto; overflow-wrap: anywhere; color: var(--primary-text-color);
        background: var(--card-background-color); border: 1px solid var(--divider-color);
        border-radius: 16px; padding: clamp(14px, 3vw, 24px); }
      #show-detail-dialog::backdrop { background: rgb(0 0 0 / 55%); }
      .show-detail-header { display: grid; grid-template-columns: auto 1fr auto; gap: 12px; align-items: start; }
      .show-detail-header img { width: clamp(40px, 15vw, 84px); border-radius: 6px; grid-row: span 2; }
      .show-detail-header div { grid-column: 2; }
      .show-detail-header h2 { margin: 0; }
      .show-detail-header p { margin: 7px 0; color: var(--tv-monitor-muted); }
      .show-detail-actions a, .detail-episodes a { color: var(--primary-text-color); text-decoration: underline; text-underline-offset: 3px; }
      #show-reminder { color: var(--primary-text-color); border-inline-start: 3px solid var(--primary-color); }
      #show-reminder p { margin: 4px 0 0; }
      :is(button,input,a):focus-visible { outline: 2px solid currentColor; outline-offset: 2px; }
      #show-detail-dialog button, #more-schedule { font: inherit; color: var(--primary-text-color); background: var(--card-background-color);
        border: 1px solid var(--divider-color); border-radius: 8px; min-height: 40px; padding: 6px 12px; cursor: pointer; }
      .show-link:focus-visible, #show-detail-dialog :is(button, a):focus-visible, #more-schedule:focus-visible {
        outline: 2px solid var(--primary-color); outline-offset: 2px; }
      * { box-sizing: border-box; }
      button, input { font: inherit; }
      button { color: inherit; overflow-wrap: anywhere; max-width: 100%; }
      .page { max-width: 1100px; margin: 0 auto; padding: 24px 20px 48px; }
      .visually-hidden { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0; }
      .viewer-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; }
      #viewer-search { flex: 1 1 230px; min-width: 0; height: 40px; padding: 0 12px; border: 1px solid var(--divider-color); border-radius: 9px; background: var(--card-background-color); color: var(--primary-text-color); }
      #viewer-search:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
      .viewer-filter-buttons { display: flex; flex-wrap: wrap; gap: 6px; }
      .viewer-filter-buttons button { border: 1px solid var(--divider-color); border-radius: 9px; padding: 9px 12px; cursor: pointer; background: var(--card-background-color); }
      .viewer-filter-buttons button[aria-pressed="true"] { border-color: var(--primary-color); background: var(--secondary-background-color); font-weight: 600; }
      .viewer-filter-buttons button:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
      .stale-warning { margin-top: 4px; color: var(--primary-text-color); font-size: 12px; }
      #content { position: relative; }
      header { margin-bottom: 28px; display: flex; align-items: flex-start; justify-content: space-between; gap: 20px; }
      .header-copy { min-width: 0; display: flex; align-items: center; gap: 8px; overflow-wrap: anywhere; }
      #menu-button { display: none; align-items: center; justify-content: center; border: 0; border-radius: 50%;
        width: 44px; height: 44px; flex: none; color: var(--primary-text-color); background: transparent; cursor: pointer; }
      #menu-button:hover { background: var(--secondary-background-color); }
      :host([narrow]) #menu-button { display: inline-flex; }
      h1 { margin: 0 0 6px; font-size: 28px; font-weight: 500; }
      header p { margin: 0; color: var(--tv-monitor-muted); font-size: 15px; }
      .manage-button, .primary-button, .secondary-button, .danger-button, .text-button, .icon-button { border: 0; cursor: pointer; }
      .manage-button { flex: 0 1 auto; min-height: 40px; padding: 9px 14px; border-radius: 10px;
        background: var(--card-background-color); color: var(--primary-text-color); border: 1px solid var(--divider-color); font-weight: 600; }
      .manage-button:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
      .manage-button[hidden] { display: none; }
      .viewer-section { margin-top: 28px; }
      .viewer-section h2 { font-size: 18px; font-weight: 500; margin: 0 0 12px; }
      .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 12px; }
      .card { display: flex; min-height: 150px; overflow: hidden; border-radius: 14px; background: var(--card-background-color); box-shadow: var(--ha-card-box-shadow, 0 2px 6px rgba(0,0,0,.12)); cursor: pointer; outline: none; }
      .card:focus-visible { box-shadow: 0 0 0 2px var(--primary-color); }
      .poster-wrap { width: 100px; flex: 0 0 100px; background: var(--secondary-background-color); }
      .poster { width: 100%; height: 100%; min-height: 150px; object-fit: cover; display: block; }
      .placeholder { display: grid; place-items: center; color: var(--tv-monitor-muted); font-size: 20px; }
      .content { padding: 14px 16px; min-width: 0; display: flex; flex-direction: column; gap: 5px; }
      .show-name { font-size: 18px; font-weight: 600; line-height: 1.25; }
      .episode { font-size: 14px; line-height: 1.35; margin-bottom: 3px; }
      .detail { font-size: 14px; color: var(--primary-text-color); line-height: 1.35; }
      .muted { color: var(--tv-monitor-muted); }
      .empty { display: flex; flex-direction: column; gap: 4px; padding: 20px; border-radius: 12px; background: var(--card-background-color); }
      .empty span { color: var(--tv-monitor-muted); }
      .viewer-updating { position: absolute; inset: 0; z-index: 2; display: flex; align-items: flex-start; justify-content: flex-end; padding: 8px; border-radius: 12px; background: rgba(0, 0, 0, .06); pointer-events: none; }
      .viewer-updating span { padding: 7px 10px; border-radius: 999px; background: var(--card-background-color); box-shadow: var(--ha-card-box-shadow, 0 2px 6px rgba(0,0,0,.12)); color: var(--tv-monitor-muted); font-size: 13px; font-weight: 600; }
      .manage-dialog { width: min(680px, calc(100vw - 32px)); max-width: 100%; max-height: min(790px, calc(100dvh - 40px));
        overflow: hidden; overflow-wrap: anywhere; border: 1px solid var(--divider-color); border-radius: 16px;
        padding: 0; color: var(--primary-text-color); background: var(--card-background-color); box-shadow: 0 18px 60px rgba(0,0,0,.28); }
      .manage-dialog[open] { display: flex; flex-direction: column; }
      .manage-dialog::backdrop { background: rgb(0 0 0 / 55%); }
      .manage-dialog :focus-visible { outline: 2px solid var(--primary-text-color); outline-offset: 2px; }
      .dialog-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; padding: 20px 22px 16px; border-bottom: 1px solid var(--divider-color); }
      .dialog-header h2 { margin: 0 0 4px; font-size: 22px; font-weight: 600; }
      .dialog-header p { margin: 0; color: var(--tv-monitor-muted); font-size: 14px; }
      .icon-button { flex: none; width: 44px; height: 44px; border-radius: 50%; background: transparent; font-size: 26px; line-height: 1; }
      .icon-button:hover { background: var(--secondary-background-color); }
      .dialog-body { min-height: 0; overscroll-behavior: contain; scroll-padding: 14px; padding: 20px 22px 24px; overflow-y: auto; }
      .loading, .inline-empty, .helper { color: var(--tv-monitor-muted); font-size: 14px; }
      .manage-section + .manage-section { margin-top: 24px; padding-top: 22px; border-top: 1px solid var(--divider-color); }
      .manage-section h3 { margin: 0 0 12px; font-size: 16px; font-weight: 600; }
      .manage-section-heading { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; }
      .manage-section-heading span { color: var(--tv-monitor-muted); font-size: 13px; }
      .manage-list, .search-results { display: flex; flex-direction: column; gap: 8px; }
      .manage-row, .candidate-row { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 14px; min-height: 54px; padding: 10px 12px; border: 1px solid var(--divider-color); border-radius: 11px; }
      .confirm-row { align-items: flex-start; margin-top: 12px; background: var(--secondary-background-color); }
      .row-copy { flex: 1 1 230px; min-width: 0; display: flex; flex-direction: column; gap: 3px; }
      .row-copy strong { font-size: 14px; line-height: 1.3; }
      .row-meta { color: var(--tv-monitor-muted); font-size: 13px; line-height: 1.35; }
      .row-actions { display: flex; gap: 12px; max-width: 100%; flex: 0 1 auto; flex-wrap: wrap; }
      .search-form { display: flex; gap: 8px; margin-block: 10px 0; }
      .search-form input { min-width: 0; flex: 1 1 auto; height: 40px; padding: 0 11px; border: 1px solid var(--divider-color); border-radius: 9px; background: var(--primary-background-color); color: var(--primary-text-color); outline: none; }
      .search-form input:focus { border-color: var(--primary-color); box-shadow: 0 0 0 1px var(--primary-color); }
      .primary-button, .secondary-button, .danger-button { flex: 0 0 auto; min-height: 38px; padding: 8px 13px; border-radius: 9px; font-weight: 600; }
      .primary-button { background: var(--secondary-background-color); color: var(--primary-text-color); border: 1px solid var(--divider-color); }
      .secondary-button { background: var(--secondary-background-color); }
      .danger-button { background: #a5202b; color: white; }
      .text-button { padding: 7px 4px; min-height: 40px; background: transparent; font-weight: 600; }
      .danger-text { color: var(--primary-text-color); text-decoration: underline 2px var(--error-color, #a5202b); text-underline-offset: 4px; }
      button:disabled, input:disabled { opacity: .55; cursor: default; }
      .search-results, .search-empty, .helper { margin-top: 12px; }
      .notice { margin-bottom: 16px; padding: 10px 12px; border-radius: 9px; font-size: 14px; line-height: 1.4; background: var(--secondary-background-color); }
      .notice { color: var(--primary-text-color); }
      .error { border-inline-start: 4px solid var(--error-color, #a5202b); }
      .warning { border-inline-start: 4px solid var(--warning-color, orange); }
      @media (max-height: 440px) { .dialog-header p { display: none; } }
      @media (max-width: 870px) { #menu-button { display: inline-flex; } }
      @media (max-width: 520px) {
        .page { padding: 18px 12px 36px; }
        header { align-items: stretch; flex-direction: column; gap: 14px; }
        .manage-button { align-self: flex-start; }
        .grid { grid-template-columns: 1fr; }
        .card { min-height: 135px; }
        .poster-wrap { width: 90px; flex-basis: 90px; }
        .poster { min-height: 135px; }
        .manage-dialog { width: 100%; max-height: 94dvh; margin-block: auto 0; border-radius: 16px 16px 0 0; }
        .dialog-body { padding-bottom: max(24px, env(safe-area-inset-bottom)); }
        .show-detail-header { grid-template-columns: auto minmax(0, 1fr); gap: 8px; }
        .show-detail-header div { grid-column: 2; }
        #close-show-detail { grid-column: 1 / -1; justify-self: end; grid-row: 1; }
        .show-detail-header img { grid-row: 2; }
        .show-detail-header div { grid-row: 2; }
        .dialog-header, .dialog-body { padding-left: 16px; padding-right: 16px; }
        .manage-row, .candidate-row { align-items: flex-start; }
        .confirm-row { flex-direction: column; }
        .manage-row .row-copy, .candidate-row .row-copy { flex: 1 1 auto; }
        .search-form { flex-direction: column; }
        .search-form .primary-button { align-self: flex-end; }
      }
    `;
  }
}

if (!customElements.get("tv-show-monitor-panel")) {
  customElements.define("tv-show-monitor-panel", TVShowMonitorPanel);
}
