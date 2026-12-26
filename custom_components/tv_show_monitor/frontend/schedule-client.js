import { clockOptions, language, translate } from "./translations.js";
export { clockOptions, language, textDirection, translate } from "./translations.js";

// One stream per connection, shared by every mounted panel, editor and card.
const streams = new WeakMap();
const DAY = 86_400_000;
const BACKOFF = [1000, 2000, 4000, 8000, 16000];

function publish(stream, value) {
  stream.value = value;
  for (const listener of stream.listeners) listener(value);
}

function dispose(unsubscribe) {
  if (unsubscribe) Promise.resolve().then(unsubscribe).catch(() => {});
}

async function subscribe(connection, stream) {
  clearTimeout(stream.timer);
  const attempt = ++stream.generation;
  stream.status = "opening";
  const receive = (value) => {
    if (attempt !== stream.generation || stream.status === "failed") return;
    // Unavailable is a valid update from a live stream, for example on reload.
    stream.status = "live";
    stream.failures = 0;
    publish(stream, value);
  };
  try {
    const stop = await connection.subscribeMessage(receive, { type: "tv_show_monitor/subscribe_schedule" });
    if (attempt !== stream.generation) dispose(stop);
    else stream.stop = stop;
  } catch {
    if (attempt !== stream.generation) return;
    stream.status = "failed";
    const delay = BACKOFF[stream.failures++];
    if (delay != null) stream.timer = setTimeout(() => subscribe(connection, stream), delay);
    publish(stream, { available: false, retryable: true });
  }
}

export function retrySchedule(connection) {
  const stream = streams.get(connection);
  if (stream?.status !== "failed") return;
  stream.failures = 0;
  subscribe(connection, stream);
}

export function observeSchedule(connection, listener) {
  let stream = streams.get(connection);
  if (!stream) {
    stream = { listeners: new Set(), generation: 0, failures: 0, status: "idle" };
    streams.set(connection, stream);
    stream.ready = () => retrySchedule(connection);
    connection.addEventListener?.("ready", stream.ready);
  }
  stream.listeners.add(listener);
  if (stream.value !== undefined) listener(stream.value);
  if (stream.status === "idle") subscribe(connection, stream);
  return () => {
    if (!stream.listeners.delete(listener) || stream.listeners.size) return;
    streams.delete(connection);
    stream.generation++;
    clearTimeout(stream.timer);
    connection.removeEventListener?.("ready", stream.ready);
    dispose(stream.stop);
  };
}

export function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]
  ));
}

export function safeHttps(value) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" ? url.href : "";
  } catch {
    return "";
  }
}

export function dateKey(now, zone) {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit",
  }).formatToParts(now);
  return ["year", "month", "day"].map((kind) => parts.find(({ type }) => type === kind).value).join("-");
}

export function dayDifference(from, to) {
  return (Date.parse(to) - Date.parse(from)) / DAY;
}

export function episodeCode(episode) {
  if (episode.season == null || episode.number == null) return "";
  return `S${String(episode.season).padStart(2, "0")}E${String(episode.number).padStart(2, "0")}`;
}

export function episodeLabel(episode, hass) {
  return [episodeCode(episode), episode.name].filter(Boolean).join(" · ") || translate(hass, "episode");
}

export function isAired(episode, today, time) {
  return episode.stamp ? Date.parse(episode.stamp) <= time : episode.date < today;
}

export function eligible(episode) {
  return episode.eligible !== false && episode.confirmed !== false;
}

export function compareEpisodes(left, right) {
  const date = left.episode.date.localeCompare(right.episode.date);
  if (date) return date;
  const stamp = (left.episode.stamp ? Date.parse(left.episode.stamp) : Infinity) -
    (right.episode.stamp ? Date.parse(right.episode.stamp) : Infinity);
  return stamp || left.show.id - right.show.id || left.episode.id - right.episode.id;
}

// Reuse date formatters across rows, including long schedule details.
const formatters = new Map();
export function formatEpisodeTime(episode, hass, zone, today) {
  const locale = language(hass);
  const exact = Boolean(episode.stamp);
  const showYear = episode.date.slice(0, 4) !== today.slice(0, 4);
  const key = JSON.stringify([locale, zone, exact, showYear, hass?.locale?.time_format]);
  if (!formatters.has(key)) {
    if (formatters.size >= 24) formatters.clear();
    formatters.set(key, new Intl.DateTimeFormat(locale, {
      timeZone: exact ? zone : "UTC", weekday: "short", day: "numeric", month: "short",
      ...(showYear && { year: "numeric" }),
      ...(exact && { hour: "numeric", minute: "2-digit", ...clockOptions(hass) }),
    }));
  }
  const time = formatters.get(key).format(new Date(episode.stamp || `${episode.date}T00:00:00Z`));
  return exact ? time : `${time} · ${translate(hass, "timeTbd")}`;
}

export function countdown(episode, now, today, locale) {
  const days = dayDifference(today, episode.date);
  const remaining = Date.parse(episode.stamp) - now;
  const relative = new Intl.RelativeTimeFormat(locale, { numeric: "always" });
  if (remaining > 0 && remaining < 2 * 3_600_000) {
    return relative.format(Math.ceil(remaining / 60_000), "minute");
  }
  if (remaining > 0 && remaining < DAY) {
    return relative.format(Math.round(remaining / 3_600_000), "hour");
  }
  return days > 0 ? relative.format(days, "day") : "";
}

export function freshnessLabel(freshness, hass) {
  return ["stale", "unavailable", "unverified"].includes(freshness) ? translate(hass, freshness) : "";
}

export function showLabel(show) {
  if (show.label) return show.label;
  const meta = [show.premiered?.slice(0, 4), show.network, show.country].filter(Boolean);
  return `${show.canonical_name || show.name}${meta.length ? ` (${meta.join(", ")})` : ""} · TVmaze #${show.tvmaze_id ?? show.id}`;
}

export function displayNames(shows) {
  const seen = new Set();
  const duplicates = new Set();
  for (const show of shows) {
    const name = show.name.toLocaleLowerCase();
    if (seen.has(name)) duplicates.add(name);
    seen.add(name);
  }
  return new Map(shows.map((show) => [
    show.id, duplicates.has(show.name.toLocaleLowerCase()) ? showLabel(show) : show.name,
  ]));
}

export function openEntityInfo(source, entityId) {
  if (entityId) source.dispatchEvent(new CustomEvent("hass-more-info", {
    bubbles: true, composed: true, detail: { entityId },
  }));
}
