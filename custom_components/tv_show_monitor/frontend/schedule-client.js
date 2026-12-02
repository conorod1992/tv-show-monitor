// One cache subscription per Home Assistant connection, shared by open cards and the viewer.
const streams = new WeakMap();
const DAY = 86_400_000;

export function observeSchedule(connection, listener) {
  let stream = streams.get(connection);
  if (!stream) {
    stream = { listeners: new Set(), value: undefined };
    streams.set(connection, stream);
    const publish = (value) => {
      stream.value = value;
      for (const receive of stream.listeners) receive(value);
    };
    stream.unsubscribe = connection.subscribeMessage(publish, { type: "tv_show_monitor/subscribe_schedule" })
      .catch(() => publish({ available: false }));
  }
  stream.listeners.add(listener);
  if (stream.value !== undefined) listener(stream.value);
  return () => {
    stream.listeners.delete(listener);
    if (stream.listeners.size === 0) {
      streams.delete(connection);
      stream.unsubscribe.then((unsubscribe) => unsubscribe?.()).catch(() => {});
    }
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

export function episodeLabel(episode) {
  return [episodeCode(episode), episode.name].filter(Boolean).join(" · ") || "Episode";
}

export function isAired(episode, today, time) {
  return episode.stamp ? Date.parse(episode.stamp) <= time : episode.date < today;
}

export function compareEpisodes(left, right) {
  const date = left.date.localeCompare(right.date);
  if (date) return date;
  const stamp = (left.stamp ? Date.parse(left.stamp) : Infinity) -
    (right.stamp ? Date.parse(right.stamp) : Infinity);
  return stamp || left.id - right.id;
}

export function formatEpisodeTime(episode, locale, zone, formatter) {
  if (!episode.stamp) {
    const day = new Intl.DateTimeFormat(locale, {
      timeZone: "UTC", weekday: "short", day: "numeric", month: "short",
    }).format(new Date(`${episode.date}T00:00:00Z`));
    return `${day} · Time unannounced`;
  }
  formatter ??= new Intl.DateTimeFormat(locale, {
    timeZone: zone, weekday: "short", day: "numeric", month: "short",
    hour: "numeric", minute: "2-digit",
  });
  return formatter.format(new Date(episode.stamp));
}

export function countdown(episode, now, today, locale) {
  const days = dayDifference(today, episode.date);
  const remaining = Date.parse(episode.stamp) - now;
  const relative = new Intl.RelativeTimeFormat(locale, { numeric: "always" });
  if (remaining > 0 && remaining < 3_600_000) {
    return relative.format(Math.ceil(remaining / 60_000), "minute");
  }
  if (remaining > 0 && remaining < DAY) {
    return relative.format(Math.ceil(remaining / 3_600_000), "hour");
  }
  return days > 0 ? relative.format(days, "day") : "";
}

export function freshnessLabel(freshness) {
  return {
    stale: "Cached schedule may be outdated",
    unavailable: "Schedule unavailable",
    unverified: "Schedule awaiting verification",
  }[freshness] || "";
}

export function openEntityInfo(source, entityId) {
  if (entityId) source.dispatchEvent(new CustomEvent("hass-more-info", {
    bubbles: true, composed: true, detail: { entityId },
  }));
}
