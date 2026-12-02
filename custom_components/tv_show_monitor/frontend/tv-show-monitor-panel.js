const DOMAIN = "tv_show_monitor";

class TVShowMonitorPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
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

  set hass(value) {
    this._hass = value;
    if (!this._initialized) this._renderShell();
    if (this._showStatesChanged(value)) this._renderContent();
    this._syncAdminControls();
    this._connectSchedule();
  }

  connectedCallback() {
    this._connectSchedule();
  }

  disconnectedCallback() {
    this._scheduleStop?.();
    this._scheduleStop = null;
    this._scheduleConnection = null;
    clearInterval(this._scheduleClock);
  }

  _connectSchedule() {
    const connection = this._hass?.connection;
    if (!this.isConnected || !connection?.subscribeMessage || this._scheduleConnection === connection) return;
    this._scheduleStop?.();
    this._scheduleConnection = connection;
    this._scheduleData = null;
    this._scheduleUnavailable = false;
    clearInterval(this._scheduleClock);
    this._scheduleModule ??= import("./schedule-client.js");
    this._scheduleModule.then((ui) => {
      if (!this.isConnected || this._scheduleConnection !== connection) return;
      this._ui = ui;
      this._scheduleStop = ui.observeSchedule(connection, (value) => {
        this._scheduleUnavailable = value.available === false;
        if (value.available) this._scheduleData = value;
        this._renderContent();
      });
      this._scheduleClock = setInterval(() => {
        if (!document.hidden && this._scheduleData) this._renderContent();
      }, 60_000);
    }).catch(() => {
      if (this._scheduleConnection !== connection) return;
      this._scheduleUnavailable = true;
      this._renderContent();
    });
  }

  _showStatesChanged(hass) {
    const current = new Map(
      Object.entries(hass.states || {}).filter(([, state]) =>
        state.attributes?.tv_show_monitor_entity === true
      )
    );
    const date = this._dateKey(new Date());
    const locale = hass.locale?.language || navigator.language;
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
  }

  _renderShell() {
    this.shadowRoot.innerHTML = `
      <style>${this._styles()}</style>
      <div class="page">
        <header>
          <div class="header-copy">
            <h1>TV Show Monitor</h1>
          </div>
          <div class="header-actions">
            <button id="refresh-schedule" class="manage-button" type="button" hidden>Refresh schedule</button>
            <button id="manage-shows" class="manage-button" type="button" hidden>Manage shows</button>
          </div>
        </header>
        <p id="refresh-feedback" role="status" hidden></p>
        <dl id="schedule-summary" class="schedule-summary" hidden></dl>
        <div class="viewer-controls" role="group" aria-label="Filter monitored shows">
          <label class="visually-hidden" for="viewer-search">Search monitored shows</label>
          <input id="viewer-search" type="search" autocomplete="off" placeholder="Search followed shows…" aria-label="Search monitored shows">
          <div class="viewer-filter-buttons">
            <button type="button" data-view-filter="all" aria-pressed="true">All</button>
            <button type="button" data-view-filter="next7" aria-pressed="false">Next 7 days</button>
            <button type="button" data-view-filter="unscheduled" aria-pressed="false">Not scheduled</button>
          </div>
        </div>
        <div id="content"></div>
      </div>
      <div id="dialog-host"></div>
      <dialog id="show-detail-dialog" aria-labelledby="show-detail-title"></dialog>
    `;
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
    if (this.isConnected && this._hass.connection?.subscribeMessage && !this._scheduleUnavailable) {
      this.shadowRoot.querySelector("#content").innerHTML = '<p class="empty" role="status">Loading episode schedules…</p>';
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

    const visibleShows = shows.filter((show) => this._viewerIncludes(show));
    const today = visibleShows.filter((show) => show.group === "today");
    const upcoming = visibleShows.filter((show) => show.group === "upcoming");
    const recent = visibleShows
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
      ${this._scheduleUnavailable ? '<p class="schedule-warning">The expanded schedule is unavailable. Showing any dates available from the sensors.</p>' : ""}
      ${shows.length === 0 ? this._emptyState() : ""}
      ${shows.length > 0 && visibleShows.length === 0 ? '<div class="empty">No shows match these filters.</div>' : ""}
      ${this._section("Today", today)}
      ${this._section("Coming up", upcoming)}
      ${this._section("Recent", recent)}
      ${this._section("No episode scheduled", unscheduled)}
      ${this._section("Ended", ended)}
      ${updating ? `<div class="viewer-updating" aria-live="polite"><span>Updating shows…</span></div>` : ""}
    `;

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
    if (this._viewerFilter === "unscheduled") return show.group === "unscheduled";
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
    feedback.textContent = "Refreshing TVmaze schedules…";
    try {
      await this._hass.callWS({ type: `${DOMAIN}/refresh` });
      feedback.textContent = "Schedule refresh requested.";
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
    const byId = new Map(shows.map((show) => [show.id, show]));
    const episodes = shows.flatMap((show) => show.episodes.map((episode) => ({ show, episode })));
    const byEpisode = (a, b) => ui.compareEpisodes(a.episode, b.episode);
    const matches = (show) => show.name.toLocaleLowerCase().includes(query);
    const thisWeek = ({ episode }) => {
      const days = ui.dayDifference(today, episode.date);
      return days >= 0 && days < 7;
    };
    const visible = episodes.filter(({ show }) => matches(show));
    const active = this.shadowRoot.activeElement?.dataset.focusKey;
    const summary = this.shadowRoot.querySelector("#schedule-summary");
    const allUnavailable = shows.length > 0 && shows.every((show) => show.freshness === "unavailable");
    const metrics = [
      [allUnavailable ? "—" : episodes.filter(({ episode }) => episode.date === today).length, "Episodes today"],
      [allUnavailable ? "—" : episodes.filter(thisWeek).length, "Episodes this week"],
      [shows.length, "Followed shows"],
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
        ({ show, entries }) => this._scheduleTile(show, entries, name, now, today, locale, zone),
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
    const unscheduled = shows.filter((show) => matches(show) && !show.episodes.some(
      (episode) => episode.date === today || !ui.isAired(episode, today, now),
    )).sort((a, b) => a.name.localeCompare(b.name));
    const statusGroups = new Map([
      ["Schedule unavailable", (show) => show.freshness === "unavailable"],
      ["In development", (show) => show.status === "In Development"],
      ["Status undetermined", (show) => !show.status || show.status === "To Be Determined"],
      ["Ended", (show) => show.status === "Ended"],
      ["Awaiting a schedule", () => true],
    ].map(([label, test]) => [label, { test, groups: [] }]));
    for (const show of unscheduled) {
      const category = Array.from(statusGroups.values()).find(({ test }) => test(show));
      category.groups.push({ show, entries: [] });
    }
    const hasStale = this._scheduleUnavailable || shows.some((show) => show.freshness !== "fresh" || show.truncated);
    const content = this.shadowRoot.querySelector("#content");
    const relevant = filter === "next7" ? visible.filter(thisWeek) : visible;
    const timing = filter === "unscheduled" ? "" : [
      section("Today", grouped(relevant.filter(({ episode }) => episode.date === today).sort(byEpisode))),
      section("Upcoming", grouped(relevant.filter(({ episode }) => episode.date > today).sort(byEpisode))),
      filter === "next7" ? "" : section("Recently aired", grouped(visible.filter(
        ({ episode }) => episode.date < today && ui.dayDifference(episode.date, today) < 7,
      ).sort((a, b) => byEpisode(b, a)))),
    ].join("");
    const lifecycle = filter === "next7" ? "" : Array.from(statusGroups, ([name, { groups }]) => section(name, groups)).join("");
    content.innerHTML = `
      ${hasStale ? '<p class="schedule-warning">Some schedules are unavailable, incomplete or cached. Counts use the known dates.</p>' : ""}
      ${timing}${lifecycle}
      ${omitted ? '<button id="more-schedule" type="button">Show more</button>' : ""}
      ${!shows.length ? this._emptyState() : !timing && !lifecycle ? '<p class="empty">No episodes or shows match these filters.</p>' : ""}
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

  _scheduleTile(show, episodes, group, now, today, locale, zone) {
    const ui = this._ui;
    const image = ui.safeHttps(show.image);
    const channel = show.web_channel || show.network;
    const freshness = ui.freshnessLabel(show.freshness);
    const episodeList = episodes.slice(0, 3).map((episode) => {
      const relative = ui.countdown(episode, now, today, locale);
      const premiere = episode.number === 1 && episode.type === "regular";
      return `<li><strong>${ui.escapeHtml(ui.episodeLabel(episode))}</strong>
        <span>${ui.escapeHtml(ui.formatEpisodeTime(episode, locale, zone))}${episode.runtime ? ` · ${ui.escapeHtml(episode.runtime)} min` : ""}</span>
        ${premiere ? '<span class="episode-tag">Season opener (episode 1)</span>' : ""}
        ${relative ? `<span>${ui.escapeHtml(relative)}</span>` : ui.isAired(episode, today, now) ? "<span>Aired</span>" : ""}
      </li>`;
    }).join("");
    return `<article class="card schedule-tile">
      <div class="poster-wrap">${image ? `<img class="poster" src="${ui.escapeHtml(image)}" alt="" loading="lazy">` : '<div class="poster placeholder" aria-hidden="true">TV</div>'}</div>
      <div class="content">
        <button class="show-link" type="button" data-show-details="${show.id}" data-focus-key="${group}:${show.id}"
          aria-label="Open ${ui.escapeHtml(show.name)} details">${ui.escapeHtml(show.name)}</button>
        ${channel ? `<div class="detail">${ui.escapeHtml(channel)}</div>` : ""}
        ${episodeList ? `<ul class="episode-lines">${episodeList}</ul>` : ""}
        ${episodes.length > 3 ? `<div class="detail">+${episodes.length - 3} episodes in show details</div>` : ""}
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
      <button id="close-show-detail" type="button" autofocus>Close</button>
    </div>
    <p id="show-summary" role="status">Loading description…</p>
    <p id="show-detail-freshness" class="muted" role="status"></p>
    <div id="show-detail-schedule"></div>
    <div class="show-detail-actions">
      ${link ? `<a href="${ui.escapeHtml(link)}" target="_blank" rel="noopener noreferrer">TVmaze</a>` : ""}
      ${this._hass.states?.[show.entity_id] ? '<button id="show-entity-info" type="button">Home Assistant entity</button>' : ""}
      ${this._hass.user?.is_admin === true ? '<button id="show-detail-manage" type="button">Manage shows</button>' : ""}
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
      .then(({ summary: text }) => { summary.textContent = text || "No description available."; })
      .catch(() => { summary.textContent = "Description unavailable."; });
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
    let markup = '<p class="muted">Episode dates will return when the schedule is available.</p>';
    let freshnessText = "Schedule unavailable";
    if (show) {
      const { time_zone: zone } = snapshot;
      const locale = this._hass.locale?.language || navigator.language;
      const ui = this._ui;
      const now = new Date();
      const today = ui.dateKey(now, zone);
      const stamp = Date.parse(show.last_successful_update);
      const checked = Number.isFinite(stamp) ? new Intl.DateTimeFormat(locale, {
        timeZone: zone, dateStyle: "medium", timeStyle: "short",
      }).format(stamp) : "Unavailable";
      freshnessText = `${ui.freshnessLabel(show.freshness) || "Verified schedule"} · Last successful check ${checked}`;
      detail.entityId = show.entity_id;
      dialog.querySelector("#show-detail-title").textContent = show.name;
      dialog.querySelector("#show-detail-status").textContent =
        [show.status, show.web_channel || show.network].filter(Boolean).join(" · ") || "Status undetermined";
      const numbers = [...new Set(show.episodes.map((episode) => episode.season).filter(Number.isInteger))].sort((a, b) => a - b);
      seasons.hidden = !numbers.length;
      seasons.textContent = numbers.length ? `Seasons in this schedule ${numbers.join(", ")}` : "";
      const upcoming = show.episodes.filter((episode) => !ui.isAired(episode, today, now));
      const recent = show.episodes.filter((episode) => ui.isAired(episode, today, now)).reverse();
      markup = this._detailEpisodeList("Upcoming episodes", upcoming, locale, zone) +
        this._detailEpisodeList("Recently aired episodes", recent, locale, zone);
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

  _detailEpisodeList(label, episodes, locale, zone) {
    const ui = this._ui;
    return `<section><h3>${label}</h3>
      ${episodes.length ? `<ul class="detail-episodes">${episodes.map((episode) => {
        const url = ui.safeHttps(episode.url);
        const title = ui.escapeHtml(ui.episodeLabel(episode));
        const link = url ? `<a href="${ui.escapeHtml(url)}" data-detail-episode-id="${ui.escapeHtml(episode.id)}"
          target="_blank" rel="noopener noreferrer">${title}</a>` : title;
        return `<li><div>${link}</div>
          <span>${ui.escapeHtml(ui.formatEpisodeTime(episode, locale, zone))}${episode.runtime ? ` · ${ui.escapeHtml(episode.runtime)} min` : ""}</span></li>`;
      }).join("")}</ul>` : '<p class="muted">No known episodes in this window.</p>'}</section>`;
  }

  async _openManage() {
    if (this._hass?.user?.is_admin !== true) return;
    this._manageOpen = true;
    const generation = ++this._manageGeneration;
    this._manageData = null;
    this._manageBusy = true;
    this._manageError = "";
    this._manageWarning = "";
    this._searchQuery = "";
    this._searchResults = null;
    this._pendingRemoveId = null;
    this._changeMatchId = null;
    this._manageScrollTop = 0;
    this._renderManage();

    try {
      const result = await this._hass.callWS({ type: `${DOMAIN}/config` });
      if (generation !== this._manageGeneration) return;
      this._manageData = result;
    } catch (error) {
      if (generation === this._manageGeneration) this._manageError = this._errorText(error);
    } finally {
      if (generation === this._manageGeneration) {
        this._manageBusy = false;
        if (this._manageOpen) this._renderManage();
      }
    }
  }

  _closeManage() {
    // Invalidate any pending config/search/add/remove result before it can
    // replace the state of a subsequently reopened dialog.
    this._manageGeneration++;
    this._searchGeneration++;
    this._manageOpen = false;
    this._manageData = null;
    this._manageBusy = false;
    this._manageError = "";
    this._manageWarning = "";
    this._searchResults = null;
    this._pendingRemoveId = null;
    this._changeMatchId = null;
    this._pendingAction = null;
    this._cancelShowMutation();
    this._manageScrollTop = 0;
    const host = this.shadowRoot.querySelector("#dialog-host");
    if (host) host.innerHTML = "";
  }

  _renderManage() {
    const host = this.shadowRoot.querySelector("#dialog-host");
    if (!host || !this._manageOpen) return;

    const previousBody = host.querySelector(".dialog-body");
    if (previousBody) this._manageScrollTop = previousBody.scrollTop;

    host.innerHTML = `
      <div class="dialog-backdrop" id="manage-backdrop">
        <div class="manage-dialog" role="dialog" aria-modal="true" aria-labelledby="manage-title">
          <div class="dialog-header">
            <div>
              <h2 id="manage-title">Manage shows</h2>
              <p>Add, remove or correct show matches without leaving the viewer.</p>
            </div>
            <button id="close-manage" class="icon-button" type="button" aria-label="Close">×</button>
          </div>
          <div class="dialog-body">
            ${this._manageError ? `<div class="notice error">${this._escape(this._manageError)}</div>` : ""}
            ${this._manageWarning ? `<div class="notice warning">${this._escape(this._manageWarning)}</div>` : ""}
            ${this._manageData ? this._manageBody() : `<div class="loading">${this._manageBusy ? "Loading followed shows…" : "Unable to load followed shows."}</div>`}
          </div>
        </div>
      </div>
    `;

    const backdrop = host.querySelector("#manage-backdrop");
    const dialogBody = host.querySelector(".dialog-body");
    if (dialogBody) dialogBody.scrollTop = this._manageScrollTop;
    host.querySelector("#close-manage").addEventListener("click", () => this._closeManage());
    backdrop.addEventListener("click", (event) => {
      if (event.target === backdrop) this._closeManage();
    });
    backdrop.addEventListener("keydown", (event) => {
      if (event.key === "Escape") this._closeManage();
    });

    const searchForm = host.querySelector("#show-search-form");
    if (searchForm) searchForm.addEventListener("submit", (event) => this._searchShows(event));
    const searchInput = host.querySelector("#show-search");
    if (searchInput) searchInput.addEventListener("input", () => {
      this._searchQuery = searchInput.value;
    });

    host.querySelectorAll("[data-remove-id]").forEach((button) => {
      button.addEventListener("click", () => {
        this._pendingRemoveId = Number(button.dataset.removeId);
        this._manageError = "";
        this._renderManage();
      });
    });
    host.querySelectorAll("[data-cancel-remove]").forEach((button) => {
      button.addEventListener("click", () => {
        this._pendingRemoveId = null;
        this._renderManage();
      });
    });
    host.querySelectorAll("[data-confirm-remove]").forEach((button) => {
      button.addEventListener("click", () => this._removeShow(Number(button.dataset.confirmRemove)));
    });
    host.querySelectorAll("[data-add-id]").forEach((button) => {
      button.addEventListener("click", () => {
        if (this._changeMatchId !== null) this._changeShowMatch(Number(button.dataset.addId));
        else this._addShow(Number(button.dataset.addId));
      });
    });
    host.querySelectorAll("[data-change-match-id]").forEach((button) => {
      button.addEventListener("click", () => {
        const id = Number(button.dataset.changeMatchId);
        const show = this._manageData?.shows?.find((item) => Number(item.tvmaze_id) === id);
        if (!show) return;
        this._changeMatchId = id;
        this._pendingRemoveId = null;
        this._searchQuery = show.entered_name || show.canonical_name;
        this._searchResults = null;
        this._manageError = "";
        this._renderManage();
        this.shadowRoot.querySelector("#show-search")?.focus?.();
      });
    });
    host.querySelector("#cancel-change-match")?.addEventListener("click", () => {
      this._changeMatchId = null;
      this._searchQuery = "";
      this._searchResults = null;
      this._manageError = "";
      this._renderManage();
    });
  }

  _manageBody() {
    const data = this._manageData;
    const shows = [...(data.shows || [])].sort((a, b) =>
      a.canonical_name.localeCompare(b.canonical_name, undefined, { sensitivity: "base", numeric: true }) || Number(a.tvmaze_id) - Number(b.tvmaze_id)
    );
    const atLimit = shows.length >= data.max_shows;
    return `
      <section class="manage-section">
        <div class="manage-section-heading">
          <h3>Followed shows</h3>
          <span>${shows.length} / ${data.max_shows}</span>
        </div>
        ${shows.length ? `<div class="manage-list">${shows.map((show) => this._manageShowRow(show)).join("")}</div>` : `<div class="inline-empty">No shows are currently being monitored.</div>`}
      </section>
      <section class="manage-section">
        <div class="manage-section-heading">
          <h3>${this._changeMatchId !== null ? "Change TVmaze match" : "Add a show"}</h3>
          ${this._changeMatchId !== null ? `<button id="cancel-change-match" type="button" class="text-button" ${this._manageBusy ? "disabled" : ""}>Cancel</button>` : ""}
        </div>
        ${this._changeMatchId !== null ? `<div class="helper">Choose a new TVmaze result for ${this._escape(shows.find((show) => Number(show.tvmaze_id) === this._changeMatchId)?.canonical_name || "this show")}.</div>` : ""}
        <form id="show-search-form" class="search-form">
          <input id="show-search" type="search" maxlength="100" autocomplete="off" placeholder="Search TVmaze by show title" value="${this._escapeAttr(this._searchQuery)}" ${this._manageBusy || (atLimit && this._changeMatchId === null) ? "disabled" : ""}>
          <button class="primary-button" type="submit" ${this._manageBusy || (atLimit && this._changeMatchId === null) ? "disabled" : ""}>${this._manageBusy ? "Working…" : "Search"}</button>
        </form>
        ${atLimit && this._changeMatchId === null ? `<div class="helper">You have reached the ${data.max_shows}-show limit.</div>` : ""}
        ${this._searchResults === null ? "" : this._searchResultsMarkup()}
      </section>
    `;
  }

  _manageShowRow(show) {
    const confirming = this._pendingRemoveId === Number(show.tvmaze_id);
    const entered = show.entered_name && show.entered_name !== show.canonical_name
      ? `<span class="row-meta">Matched from “${this._escape(show.entered_name)}”</span>`
      : "";
    if (confirming) {
      return `
        <div class="manage-row confirm-row">
          <div class="row-copy">
            <strong>Remove ${this._escape(show.canonical_name)}?</strong>
            <span class="row-meta">Its TV Show Monitor sensor and device will be removed on reload.</span>
          </div>
          <div class="row-actions">
            <button class="secondary-button" type="button" data-cancel-remove ${this._manageBusy ? "disabled" : ""}>Cancel</button>
            <button class="danger-button" type="button" data-confirm-remove="${this._escapeAttr(show.tvmaze_id)}" ${this._manageBusy ? "disabled" : ""}>${this._pendingAction?.type === "remove" && this._pendingAction.id === Number(show.tvmaze_id) ? "Removing…" : "Remove"}</button>
          </div>
        </div>
      `;
    }
    return `
      <div class="manage-row">
        <div class="row-copy">
          <strong>${this._escape(show.canonical_name)}</strong>
          ${entered}
        </div>
        <div class="row-actions">
          <button class="text-button" type="button" data-change-match-id="${this._escapeAttr(show.tvmaze_id)}" ${this._manageBusy ? "disabled" : ""}>Change match</button>
          <button class="text-button danger-text" type="button" data-remove-id="${this._escapeAttr(show.tvmaze_id)}" ${this._manageBusy ? "disabled" : ""}>Remove</button>
        </div>
      </div>
    `;
  }

  _searchResultsMarkup() {
    if (!this._searchResults.length) {
      return `<div class="inline-empty search-empty">No matching TVmaze shows found.</div>`;
    }
    return `<div class="search-results">${this._searchResults.map((candidate) => this._candidateRow(candidate)).join("")}</div>`;
  }

  _candidateRow(candidate) {
    const details = [
      candidate.premiered ? String(candidate.premiered).slice(0, 4) : null,
      candidate.country,
      candidate.network,
      candidate.status,
    ].filter(Boolean).join(" · ");
    const alreadyAdded = candidate.already_added === true;
    const isCurrent = this._changeMatchId !== null &&
      Number(candidate.tvmaze_id) === this._changeMatchId;
    const unavailable = alreadyAdded || this._manageBusy;
    const actionLabel = isCurrent ? "Current" : alreadyAdded ? "Already followed" :
      this._pendingAction?.id === Number(candidate.tvmaze_id) ?
        (this._changeMatchId !== null ? "Changing…" : "Adding…") :
        this._changeMatchId !== null ? "Use match" : "Add";
    return `
      <div class="candidate-row">
        <div class="row-copy">
          <strong>${this._escape(candidate.name)}</strong>
          ${details ? `<span class="row-meta">${this._escape(details)}</span>` : ""}
        </div>
        <button class="${alreadyAdded ? "secondary-button" : "primary-button"}" type="button" data-add-id="${this._escapeAttr(candidate.tvmaze_id)}" ${unavailable ? "disabled" : ""}>${actionLabel}</button>
      </div>
    `;
  }

  async _searchShows(event) {
    event.preventDefault();
    const input = this.shadowRoot.querySelector("#show-search");
    const query = input?.value?.trim() || "";
    if (!query || this._manageBusy) return;

    this._searchQuery = query;
    const generation = this._manageGeneration;
    const searchGeneration = ++this._searchGeneration;
    this._manageBusy = true;
    this._manageError = "";
    this._manageWarning = "";
    this._searchResults = null;
    this._renderManage();
    try {
      const result = await this._hass.callWS({ type: `${DOMAIN}/search`, query });
      if (generation !== this._manageGeneration || searchGeneration !== this._searchGeneration) return;
      this._searchQuery = result.query;
      this._searchResults = result.candidates || [];
    } catch (error) {
      if (generation === this._manageGeneration && searchGeneration === this._searchGeneration) {
        this._manageError = this._errorText(error);
        this._searchResults = [];
      }
    } finally {
      if (generation === this._manageGeneration && searchGeneration === this._searchGeneration) {
        this._manageBusy = false;
        if (this._manageOpen) this._renderManage();
      }
    }
  }

  async _addShow(tvmazeId) {
    if (this._manageBusy || !this._searchQuery) return;
    const currentCount = this._manageData?.shows?.length ?? this._lastStableShows?.length ?? 0;
    this._beginShowMutation(currentCount + 1);
    this._pendingAction = { type: "add", id: tvmazeId };
    const generation = this._manageGeneration;
    this._manageBusy = true;
    this._manageError = "";
    this._manageWarning = "";
    this._renderManage();
    try {
      const result = await this._hass.callWS({
        type: `${DOMAIN}/add`,
        query: this._searchQuery,
        tvmaze_id: tvmazeId,
      });
      if (generation !== this._manageGeneration) return;
      this._manageData = result;
      this._searchQuery = "";
      this._searchResults = null;
      this._pendingRemoveId = null;
      if (result.reloaded === false) {
        this._cancelShowMutation();
        this._manageWarning = "The show was saved, but Home Assistant could not reload TV Show Monitor. Reload the integration manually to apply the change.";
      } else {
        this._showMutationExpectedCount = null;
        this._showMutationNewId = null;
        this._renderContent();
      }
    } catch (error) {
      if (generation === this._manageGeneration) {
        this._cancelShowMutation();
        this._manageError = this._errorText(error);
      }
    } finally {
      if (generation === this._manageGeneration) {
        this._pendingAction = null;
        this._manageBusy = false;
        if (this._manageOpen) this._renderManage();
      }
    }
  }

  async _removeShow(tvmazeId) {
    if (this._manageBusy) return;
    const currentCount = this._manageData?.shows?.length ?? this._lastStableShows?.length ?? 0;
    this._beginShowMutation(currentCount - 1);
    this._pendingAction = { type: "remove", id: tvmazeId };
    const generation = this._manageGeneration;
    this._manageBusy = true;
    this._manageError = "";
    this._manageWarning = "";
    this._renderManage();
    try {
      const result = await this._hass.callWS({ type: `${DOMAIN}/remove`, tvmaze_id: tvmazeId });
      if (generation !== this._manageGeneration) return;
      this._manageData = result;
      this._pendingRemoveId = null;
      this._searchResults = null;
      if (result.reloaded === false) {
        this._cancelShowMutation();
        this._manageWarning = "The removal was saved, but Home Assistant could not reload TV Show Monitor. Reload the integration manually to apply the change.";
      } else {
        this._showMutationExpectedCount = null;
        this._showMutationNewId = null;
        this._renderContent();
      }
    } catch (error) {
      if (generation === this._manageGeneration) {
        this._cancelShowMutation();
        this._manageError = this._errorText(error);
      }
    } finally {
      if (generation === this._manageGeneration) {
        this._pendingAction = null;
        this._manageBusy = false;
        if (this._manageOpen) this._renderManage();
      }
    }
  }

  async _changeShowMatch(tvmazeId) {
    if (this._manageBusy || this._changeMatchId === null || !this._searchQuery) return;
    const oldId = this._changeMatchId;
    const currentCount = this._manageData?.shows?.length ?? this._lastStableShows?.length ?? 0;
    this._beginShowMutation(currentCount, tvmazeId);
    this._pendingAction = { type: "change", id: tvmazeId };
    const generation = this._manageGeneration;
    this._manageBusy = true;
    this._manageError = "";
    this._manageWarning = "";
    this._renderManage();
    try {
      const result = await this._hass.callWS({
        type: `${DOMAIN}/change_match`,
        old_tvmaze_id: oldId,
        tvmaze_id: tvmazeId,
        query: this._searchQuery,
      });
      if (generation !== this._manageGeneration) return;
      this._manageData = result;
      this._changeMatchId = null;
      this._searchQuery = "";
      this._searchResults = null;
      if (result.reloaded === false) {
        this._cancelShowMutation();
        this._manageWarning = "The new match was saved, but Home Assistant could not reload TV Show Monitor. Reload the integration manually to apply the change.";
      } else {
        this._showMutationExpectedCount = null;
        this._showMutationNewId = null;
        this._renderContent();
      }
    } catch (error) {
      if (generation === this._manageGeneration) {
        this._cancelShowMutation();
        this._manageError = this._errorText(error);
      }
    } finally {
      if (generation === this._manageGeneration) {
        this._pendingAction = null;
        this._manageBusy = false;
        if (this._manageOpen) this._renderManage();
      }
    }
  }

  _errorText(error) {
    if (typeof error?.message === "string" && error.message) return error.message;
    if (typeof error?.code === "string" && error.code) return error.code.replaceAll("_", " ");
    return "Something went wrong while updating TV Show Monitor.";
  }

  _showFromState(entityId, state) {
    const attr = state.attributes || {};
    const airing = this._airingDate(attr);
    const now = new Date();
    const localDate = airing ? this._dateKey(airing) : attr.air_date || null;
    const todayKey = this._dateKey(now);
    const hasEpisode = attr.next_episode_found === true;
    let group = "unscheduled";

    if (hasEpisode && localDate === todayKey) {
      group = "today";
    } else if (hasEpisode && airing && airing < now) {
      group = "recent";
    } else if (hasEpisode && localDate && localDate < todayKey) {
      group = "recent";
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
      name: attr.show_name || state.attributes.friendly_name || entityId,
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
    if (attr.previous_episode_id === undefined || !attr.previous_air_stamp) return null;

    const airing = this._dateFromStamp(attr.previous_air_stamp);
    if (!airing) return null;

    const dayDifference = this._dayDifference(this._dateKey(new Date()), this._dateKey(airing));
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
      ? [episodeCode, episodeName].filter(Boolean).join(" · ") || (recentEpisode ? "Previous episode" : "Next episode")
      : this._noEpisodeText(attr.show_status, show.state.state);
    const whenAttr = recentEpisode
      ? { air_date: attr.previous_air_date, air_time: attr.previous_air_time }
      : attr;
    const when = hasEpisode ? this._friendlyAiring(airing, whenAttr) : "";
    const finalEpisode = show.group === "ended" && attr.final_episode_code
      ? `Last listed episode: ${attr.final_episode_code}${attr.final_episode_name ? ` · ${attr.final_episode_name}` : ""}`
      : "";
    const runtime = recentEpisode ? null : attr.runtime;
    const freshness = this._freshnessWarning(show);

    return `
      <article class="card" data-entity-id="${this._escapeAttr(show.entityId)}" tabindex="0" role="button" aria-label="Open ${this._escapeAttr(show.name)} details">
        <div class="poster-wrap">
          ${picture ? `<img class="poster" src="${this._escapeAttr(picture)}" alt="" loading="lazy">` : `<div class="poster placeholder">TV</div>`}
        </div>
        <div class="content">
          <div class="show-name">${this._escape(show.name)}</div>
          <div class="episode">${this._escape(titleLine)}</div>
          ${when ? `<div class="detail">${when}</div>` : ""}
          ${channel ? `<div class="detail">${this._escape(channel)}</div>` : ""}
          ${finalEpisode ? `<div class="detail muted">${this._escape(finalEpisode)}</div>` : ""}
          ${runtime ? `<div class="detail muted">${this._escape(String(runtime))} min</div>` : ""}
          ${freshness ? `<div class="detail stale-warning" role="status">${this._escape(freshness)}</div>` : ""}
        </div>
      </article>
    `;
  }

  _freshnessWarning(show) {
    const attr = show.attr;
    if (attr.last_attempt_successful === false) {
      if (show.state.state === "unavailable" || show.state.state === "unknown") {
        return "Latest update failed; schedule is not yet available.";
      }
      return "Latest update failed; showing the last known schedule.";
    }
    // A successful check without a fresh schedule is normal for ended shows.
    if (attr.show_status === "Ended" && !show.hasEpisode) return "";
    const timestamp = Date.parse(attr.last_successful_update);
    if (!Number.isFinite(timestamp)) return "";
    const interval = Number(attr.poll_interval_hours);
    if (!Number.isFinite(interval) || interval <= 0) return "";
    const hours = (Date.now() - timestamp) / 3600000;
    if (hours > Math.max(48, interval * 2 + 1)) {
      return "Schedule may be outdated; the last successful check was overdue.";
    }
    return "";
  }

  _friendlyAiring(airing, attr) {
    if (!airing) {
      return this._escape([attr.air_date, attr.air_time].filter(Boolean).join(" · "));
    }

    const time = this._dateFormatter("time").format(airing);
    const todayKey = this._dateKey(new Date());
    const airingKey = this._dateKey(airing);
    const dayDifference = this._dayDifference(todayKey, airingKey);

    if (dayDifference === 0) {
      const suffix = airing <= new Date() ? `Aired at ${this._escape(time)}` : this._escape(time);
      return `<strong>Today</strong> · ${suffix}`;
    }
    if (dayDifference === 1) {
      return `<strong>Tomorrow</strong> · ${this._escape(time)}`;
    }
    if (dayDifference === -1) {
      return `<strong>Yesterday</strong> · ${this._escape(time)}`;
    }
    if (dayDifference < -1) {
      return `Aired ${Math.abs(dayDifference)} days ago · ${this._escape(time)}`;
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
    const key = `${kind}:${locale}:${zone || "local"}`;
    if (!this._dateFormatters.has(key)) {
      const options = zone ? { timeZone: zone } : {};
      if (kind === "key") Object.assign(options, { year: "numeric", month: "2-digit", day: "2-digit" });
      else if (kind === "time") Object.assign(options, { hour: "numeric", minute: "2-digit" });
      else Object.assign(options, { weekday: "short", day: "numeric", month: "short" });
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
    if (state === "unavailable" || state === "unknown") return "Schedule unavailable";
    if (status === "Ended" || state === "Ended") return "No more episodes scheduled";
    if (status === "In Development") return "In development";
    if (status === "To Be Determined") return "Schedule to be confirmed";
    return "No upcoming episode yet";
  }

  _dateFromStamp(stamp) {
    if (!stamp) return null;
    const value = new Date(stamp);
    return Number.isNaN(value.getTime()) ? null : value;
  }

  _airingDate(attr) {
    if (attr.air_time === "" || attr.air_time === null) return null;
    return this._dateFromStamp(attr.air_stamp);
  }

  _sortValue(show) {
    if (show.airing) return show.airing.getTime();
    if (show.group === "unscheduled") return Number.MAX_SAFE_INTEGER - 1;
    return Number.MAX_SAFE_INTEGER;
  }

  _emptyState() {
    const guidance = this._hass?.user?.is_admin === true
      ? "Use Manage shows to add one."
      : "Ask a Home Assistant administrator to add a show.";
    return `<div class="empty"><strong>No shows yet.</strong><span>${this._escape(guidance)}</span></div>`;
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
      :host { display: block; min-height: 100%; background: var(--primary-background-color); color: var(--primary-text-color); }
      [hidden] { display: none !important; }
      .header-actions, .show-detail-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
      .schedule-summary { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin: 0 0 22px; }
      .schedule-summary div { padding: clamp(8px, 2vw, 18px); border: 1px solid var(--divider-color);
        border-radius: 12px; background: var(--card-background-color); display: flex; flex-direction: column-reverse; gap: 4px; }
      .schedule-summary dt { color: var(--secondary-text-color); overflow-wrap: anywhere; }
      .schedule-summary dd { margin: 0; font-size: clamp(1.35rem, 3vw, 2rem); font-variant-numeric: tabular-nums; font-weight: 650; }
      .schedule-warning { border-inline-start: 3px solid var(--primary-color); padding-inline-start: 10px; color: var(--primary-text-color); }
      .card.schedule-tile { cursor: default; }
      .schedule-tile .content { min-width: 0; }
      .schedule-tile .show-link { color: var(--primary-text-color); font: inherit; font-weight: 700;
        background: none; border: 0; text-align: start; padding: 4px 0; min-height: 32px;
        cursor: pointer; text-decoration: underline; text-underline-offset: 3px; overflow-wrap: anywhere; }
      .episode-lines, .detail-episodes { list-style: none; padding: 0; margin: 8px 0; }
      .episode-lines li, .detail-episodes li { display: grid; gap: 3px; padding: 7px 0; border-top: 1px solid var(--divider-color); }
      .episode-lines span, .detail-episodes span { font-size: .9em; color: var(--secondary-text-color); }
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
      .show-detail-header p { margin: 7px 0; color: var(--secondary-text-color); }
      .show-detail-actions a, .detail-episodes a { color: var(--link-text-color, var(--primary-color)); }
      #show-detail-dialog button, #more-schedule { font: inherit; color: var(--primary-text-color); background: var(--card-background-color);
        border: 1px solid var(--divider-color); border-radius: 8px; min-height: 40px; padding: 6px 12px; cursor: pointer; }
      .show-link:focus-visible, #show-detail-dialog :is(button, a):focus-visible, #more-schedule:focus-visible {
        outline: 2px solid var(--primary-color); outline-offset: 2px; }
      * { box-sizing: border-box; }
      button, input { font: inherit; }
      button { color: inherit; }
      .page { max-width: 1100px; margin: 0 auto; padding: 24px 20px 48px; }
      .visually-hidden { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0; }
      .viewer-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; }
      #viewer-search { flex: 1 1 230px; min-width: 0; height: 40px; padding: 0 12px; border: 1px solid var(--divider-color); border-radius: 9px; background: var(--card-background-color); color: var(--primary-text-color); }
      #viewer-search:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
      .viewer-filter-buttons { display: flex; flex-wrap: wrap; gap: 6px; }
      .viewer-filter-buttons button { border: 1px solid var(--divider-color); border-radius: 9px; padding: 9px 12px; cursor: pointer; background: var(--card-background-color); }
      .viewer-filter-buttons button[aria-pressed="true"] { border-color: var(--primary-color); background: var(--secondary-background-color); font-weight: 600; }
      .viewer-filter-buttons button:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
      .stale-warning { margin-top: 4px; color: var(--warning-color, var(--primary-text-color)); font-size: 12px; }
      #content { position: relative; }
      header { margin-bottom: 28px; display: flex; align-items: flex-start; justify-content: space-between; gap: 20px; }
      .header-copy { min-width: 0; }
      h1 { margin: 0 0 6px; font-size: 28px; font-weight: 500; }
      header p { margin: 0; color: var(--secondary-text-color); font-size: 15px; }
      .manage-button, .primary-button, .secondary-button, .danger-button, .text-button, .icon-button { border: 0; cursor: pointer; }
      .manage-button { flex: 0 0 auto; min-height: 40px; padding: 9px 14px; border-radius: 10px;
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
      .placeholder { display: grid; place-items: center; color: var(--secondary-text-color); font-size: 20px; }
      .content { padding: 14px 16px; min-width: 0; display: flex; flex-direction: column; gap: 5px; }
      .show-name { font-size: 18px; font-weight: 600; line-height: 1.25; }
      .episode { font-size: 14px; line-height: 1.35; margin-bottom: 3px; }
      .detail { font-size: 14px; color: var(--primary-text-color); line-height: 1.35; }
      .muted { color: var(--secondary-text-color); }
      .empty { display: flex; flex-direction: column; gap: 4px; padding: 20px; border-radius: 12px; background: var(--card-background-color); }
      .empty span { color: var(--secondary-text-color); }
      .viewer-updating { position: absolute; inset: 0; z-index: 2; display: flex; align-items: flex-start; justify-content: flex-end; padding: 8px; border-radius: 12px; background: rgba(0, 0, 0, .06); pointer-events: none; }
      .viewer-updating span { padding: 7px 10px; border-radius: 999px; background: var(--card-background-color); box-shadow: var(--ha-card-box-shadow, 0 2px 6px rgba(0,0,0,.12)); color: var(--secondary-text-color); font-size: 13px; font-weight: 600; }
      .dialog-backdrop { position: fixed; inset: 0; z-index: 1000; display: grid; place-items: center; padding: 20px; background: rgba(0, 0, 0, .48); }
      .manage-dialog { width: min(680px, 100%); max-height: min(760px, calc(100vh - 40px)); display: flex; flex-direction: column; overflow: hidden; border-radius: 16px; background: var(--card-background-color); box-shadow: 0 18px 60px rgba(0,0,0,.28); }
      .dialog-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; padding: 20px 22px 16px; border-bottom: 1px solid var(--divider-color); }
      .dialog-header h2 { margin: 0 0 4px; font-size: 22px; font-weight: 600; }
      .dialog-header p { margin: 0; color: var(--secondary-text-color); font-size: 14px; }
      .icon-button { width: 36px; height: 36px; border-radius: 50%; background: transparent; font-size: 26px; line-height: 1; }
      .icon-button:hover { background: var(--secondary-background-color); }
      .dialog-body { min-height: 120px; padding: 20px 22px 24px; overflow-y: auto; }
      .loading, .inline-empty, .helper { color: var(--secondary-text-color); font-size: 14px; }
      .manage-section + .manage-section { margin-top: 24px; padding-top: 22px; border-top: 1px solid var(--divider-color); }
      .manage-section h3 { margin: 0 0 12px; font-size: 16px; font-weight: 600; }
      .manage-section-heading { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; }
      .manage-section-heading span { color: var(--secondary-text-color); font-size: 13px; }
      .manage-list, .search-results { display: flex; flex-direction: column; gap: 8px; }
      .manage-row, .candidate-row { display: flex; align-items: center; justify-content: space-between; gap: 14px; min-height: 54px; padding: 10px 12px; border: 1px solid var(--divider-color); border-radius: 11px; }
      .confirm-row { align-items: flex-start; background: var(--secondary-background-color); }
      .row-copy { min-width: 0; display: flex; flex-direction: column; gap: 3px; }
      .row-copy strong { font-size: 14px; line-height: 1.3; }
      .row-meta { color: var(--secondary-text-color); font-size: 13px; line-height: 1.35; }
      .row-actions { display: flex; gap: 8px; flex: 0 0 auto; flex-wrap: wrap; }
      .search-form { display: flex; gap: 8px; }
      .search-form input { min-width: 0; flex: 1 1 auto; height: 40px; padding: 0 11px; border: 1px solid var(--divider-color); border-radius: 9px; background: var(--primary-background-color); color: var(--primary-text-color); outline: none; }
      .search-form input:focus { border-color: var(--primary-color); box-shadow: 0 0 0 1px var(--primary-color); }
      .primary-button, .secondary-button, .danger-button { flex: 0 0 auto; min-height: 38px; padding: 8px 13px; border-radius: 9px; font-weight: 600; }
      .primary-button { background: var(--secondary-background-color); color: var(--primary-text-color); border: 1px solid var(--divider-color); }
      .secondary-button { background: var(--secondary-background-color); }
      .danger-button { background: var(--error-color); color: #fff; }
      .text-button { padding: 7px 4px; background: transparent; font-weight: 600; }
      .danger-text { color: var(--error-color); }
      button:disabled, input:disabled { opacity: .55; cursor: default; }
      .search-results, .search-empty, .helper { margin-top: 12px; }
      .notice { margin-bottom: 16px; padding: 10px 12px; border-radius: 9px; font-size: 14px; line-height: 1.4; background: var(--secondary-background-color); }
      .error { color: var(--error-color); }
      .warning { color: var(--warning-color, var(--primary-text-color)); }
      @media (max-width: 520px) {
        .page { padding: 18px 12px 36px; }
        header { align-items: stretch; flex-direction: column; gap: 14px; }
        .manage-button { align-self: flex-start; }
        .grid { grid-template-columns: 1fr; }
        .card { min-height: 135px; }
        .poster-wrap { width: 90px; flex-basis: 90px; }
        .poster { min-height: 135px; }
        .dialog-backdrop { padding: 0; place-items: end center; }
        .manage-dialog { width: 100%; max-height: 92vh; border-radius: 16px 16px 0 0; }
        .dialog-header, .dialog-body { padding-left: 16px; padding-right: 16px; }
        .manage-row, .candidate-row { align-items: flex-start; }
      .manage-row { flex-wrap: wrap; }
        .confirm-row { flex-direction: column; }
        .search-form { flex-direction: column; }
        .search-form .primary-button { align-self: flex-end; }
      }
    `;
  }
}

if (!customElements.get("tv-show-monitor-panel")) {
  customElements.define("tv-show-monitor-panel", TVShowMonitorPanel);
}
