"use strict";
const assert = require("node:assert/strict");
const { once } = require("node:events");
const { readFile } = require("node:fs/promises");
const { createServer } = require("node:http");
const path = require("node:path");
const { after, before, test } = require("node:test");
const { chromium } = require("playwright");

const assets = path.join(__dirname, "../custom_components/tv_show_monitor/frontend");
const modules = new Set(["schedule-client.js", "tv-show-monitor-card.js", "tv-show-monitor-panel.js"]);
let browser;
let origin;
let server;

const sample = `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>TV Show Monitor browser tests</title>
<style>
  :root { color-scheme: light; font-family: system-ui; --primary-background-color: #f5f5f5;
    --primary-text-color: #161616; --secondary-text-color: #525252; --card-background-color: #fff;
    --primary-color: #285d9f; --link-text-color: #285d9f; --divider-color: #b7b7b7;
    --secondary-background-color: #ececec; --warning-color: #995000; }
  :root.dark { color-scheme: dark; --primary-background-color: #161719; --primary-text-color: #f6f6f6;
    --secondary-text-color: #c5c6c7; --card-background-color: #26272a; --divider-color: #636467;
    --primary-color: #9ac9ff; --link-text-color: #9ac9ff; --secondary-background-color: #38393a; }
  body { margin: 0; background: var(--primary-background-color); color: var(--primary-text-color); }
  #dashboard { margin: 8px; max-width: 470px; }
</style></head>
<body><main><div id="viewer"></div><div id="dashboard"></div></main>
<script type="module">
  import "/tv-show-monitor-panel.js";
  import "/tv-show-monitor-card.js";
  const episode = (id, name, date, stamp, number) => ({
    id, name, date, stamp, number, season: 2, type: "regular", runtime: 45,
    url: "https://www.tvmaze.com/episodes/" + id,
  });
  const severance = {
    id: 216, name: "Severance", entity_id: "sensor.severance_next_episode",
    url: "https://www.tvmaze.com/shows/216", network: null, web_channel: "Example Stream",
    image: "https://static.tvmaze.com/example.jpg", freshness: "fresh", status: "Running",
    last_successful_update: "2026-10-12T18:00:00Z", episodes: [
      episode(1, "Previous episode", "2026-10-11", "2026-10-11T20:00:00Z", 1),
      episode(2, "Two arrivals", "2026-10-12", "2026-10-12T20:00:00Z", 2),
      episode(3, "Three arrivals", "2026-10-12", "2026-10-12T20:00:00Z", 3),
      episode(4, "Time to be confirmed", "2026-10-15", null, 4),
    ],
  };
  const development = { id: 8, name: "Future Show", entity_id: "sensor.future_show",
    status: "In Development", freshness: "fresh", episodes: [] };
  const cached = { id: 9, name: "<img src=x onerror=alert(1)>", entity_id: "sensor.cached",
    status: "Running", freshness: "stale", episodes: [
      episode(5, "Cached episode", "2026-10-14", null, 1),
    ] };
  window.snapshot = { available: true, time_zone: "UTC", shows: [severance, development, cached] };
  const listeners = new Set();
  window.subscriptions = 0;
  window.publish = (snapshot) => { for (const receive of listeners) receive(snapshot); };
  window.lastEntity = null;
  window.calls = [];
  document.addEventListener("hass-more-info", (event) => { window.lastEntity = event.detail.entityId; });
  const params = new URLSearchParams(location.search);
  window.hass = {
    config: { time_zone: "UTC" }, locale: { language: "en-IE" },
    user: { is_admin: params.has("admin") },
    states: { "sensor.severance_next_episode": { state: "2026-10-12", attributes: {} } },
    connection: {
      async subscribeMessage(receive, message) {
        window.calls.push(message.type);
        window.subscriptions += 1;
        listeners.add(receive);
        if (!params.has("wait")) queueMicrotask(() => receive(window.snapshot));
        return () => listeners.delete(receive);
      },
    },
    async callWS(message) {
      window.calls.push(message.type);
      if (message.type.endsWith("/show_details")) return { summary: "A controlled <em>test</em> description." };
      if (message.type.endsWith("/config")) return { shows: [], show_count: 0, max_shows: 50 };
      return {};
    },
  };
  if (params.has("dark")) document.documentElement.classList.add("dark");
  if (!params.has("card")) {
    const panel = document.createElement("tv-show-monitor-panel");
    document.querySelector("#viewer").append(panel);
    panel.hass = window.hass;
  } else {
    const card = document.createElement("tv-show-monitor-card");
    const editor = card.constructor.getConfigElement();
    const config = card.constructor.getStubConfig();
    card.setConfig(config);
    editor.setConfig(config);
    document.querySelector("#dashboard").append(card, editor);
    card.hass = window.hass;
    editor.hass = window.hass;
    editor.addEventListener("config-changed", (event) => {
      window.edited = event.detail.config;
      card.setConfig(window.edited);
      editor.setConfig(window.edited);
    });
  }
</script></body></html>`;

before(async () => {
  server = createServer(async (req, res) => {
    const name = new URL(req.url, "http://localhost").pathname.slice(1);
    if (!name) {
      res.writeHead(200, { "content-type": "text/html; charset=utf-8" }).end(sample);
    } else if (modules.has(name)) {
      res.writeHead(200, { "content-type": "application/javascript; charset=utf-8" });
      res.end(await readFile(path.join(assets, name)));
    } else {
      res.writeHead(404).end();
    }
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  origin = `http://127.0.0.1:${server.address().port}`;
  browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined,
  });
});

after(async () => {
  await browser?.close();
  server?.close();
});

async function open(t, query, width = 375) {
  const page = await browser.newPage({ viewport: { width, height: 900 } });
  t.after(() => page.close());
  await page.route("https://static.tvmaze.com/**", (route) => route.fulfill({
    contentType: "image/svg+xml",
    body: '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="48"><rect width="32" height="48" fill="#285d9f"/></svg>',
  }));
  await page.clock.setFixedTime(new Date("2026-10-12T19:00:00Z"));
  await page.goto(`${origin}/?${query}`);
  return page;
}

async function checkAccessibility(page) {
  await page.addScriptTag({ path: require.resolve("axe-core/axe.min.js") });
  const violations = await page.evaluate(async () => (await axe.run({
    runOnly: ["aria-dialog-name", "button-name", "color-contrast", "label", "link-name"],
  })).violations.map(({ id, nodes }) => [id, nodes.map(({ target }) => target)]));
  assert.deepEqual(violations, []);
}

test("viewer groups episodes, preserves control state, and opens an accessible details dialog", async (t) => {
  const page = await open(t, "admin&dark");
  const panel = page.locator("tv-show-monitor-panel");
  await panel.getByRole("heading", { name: "Today", exact: true }).waitFor();
  assert.equal(await panel.locator("#schedule-summary dd").allTextContents().then((items) => items.join(",")), "2,4,3");
  const today = panel.locator("section").filter({ has: page.getByRole("heading", { name: "Today", exact: true }) });
  assert.equal(await today.locator(".schedule-tile").count(), 1);
  await panel.getByText("Three arrivals", { exact: false }).waitFor();
  await panel.getByRole("heading", { name: "In development" }).waitFor();
  assert.equal(await panel.locator("img[src='x']").count(), 0);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);

  const search = panel.getByRole("searchbox");
  await search.fill("Sever");
  await page.evaluate(() => {
    const panel = document.querySelector("tv-show-monitor-panel");
    panel.hass = { ...window.hass, states: { ...window.hass.states, "light.office": { state: "on" } } };
    window.publish(window.snapshot);
  });
  assert.equal(await search.inputValue(), "Sever");
  assert.equal(await search.evaluate((el) => el.getRootNode().activeElement === el), true);
  const opener = panel.getByRole("button", { name: "Open Severance details" }).first();
  await opener.focus();
  await page.keyboard.press("Enter");
  const dialog = panel.getByRole("dialog", { name: "Severance" });
  await dialog.getByText("A controlled <em>test</em> description.").waitFor();
  await dialog.getByRole("heading", { name: "Recently aired episodes" }).waitFor();
  assert.equal(await dialog.locator("em").count(), 0);
  await checkAccessibility(page);
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "hidden" });
  assert.equal(await opener.evaluate((el) => el.getRootNode().activeElement === el), true);

  await panel.getByRole("button", { name: "Refresh schedule" }).click();
  await panel.getByText("Schedule refresh requested.").waitFor();
  await panel.getByRole("button", { name: "Manage shows" }).click();
  const management = panel.getByRole("dialog", { name: "Manage shows" });
  await management.waitFor();
  const managementSearch = management.locator("#show-search");
  await managementSearch.fill("Unsubmitted title");
  await page.evaluate(() => window.publish(window.snapshot));
  assert.equal(await managementSearch.inputValue(), "Unsubmitted title");
  assert.equal(await managementSearch.evaluate((el) => el.getRootNode().activeElement === el), true);
});

test("read-only viewer distinguishes loading and unavailable and hides admin controls", async (t) => {
  const page = await open(t, "wait", 900);
  const panel = page.locator("tv-show-monitor-panel");
  await panel.getByText("Loading episode schedules…").waitFor();
  await page.waitForFunction(() => window.subscriptions === 1);
  await page.evaluate(() => window.publish({ available: false }));
  await panel.getByText("The expanded schedule is unavailable.", { exact: false }).waitFor();
  await page.evaluate(() => window.publish(window.snapshot));
  await panel.getByRole("heading", { name: "Upcoming", exact: true }).waitFor();
  assert.equal(await panel.getByRole("button", { name: "Manage shows" }).count(), 0);
  assert.equal(await panel.getByRole("button", { name: "Refresh schedule" }).count(), 0);
  await panel.getByRole("button", { name: "Open Severance details" }).first().click();
  const dialog = panel.getByRole("dialog", { name: "Severance" });
  assert.equal(await dialog.getByRole("button", { name: "Manage shows" }).count(), 0);
  await dialog.getByRole("button", { name: "Home Assistant entity" }).click();
  assert.equal(await page.evaluate(() => window.lastEntity), "sensor.severance_next_episode");
});

test("Lovelace card and visual editor share a subscription and support narrow layouts", async (t) => {
  const page = await open(t, "card", 320);
  const card = page.locator("tv-show-monitor-card");
  const editor = page.locator("tv-show-monitor-card-editor");
  await card.getByText("Cached schedule may be outdated").waitFor();
  assert.equal(await page.evaluate(() => window.subscriptions), 1);
  assert.equal(await page.evaluate(() => window.customCards[0].type), "tv-show-monitor-card");
  await editor.getByRole("textbox", { name: "Title" }).fill("This week's shows");
  await card.getByRole("heading", { name: "This week's shows" }).waitFor();
  await editor.getByRole("listbox", { name: /Shows/ }).selectOption("216");
  await editor.getByRole("checkbox", { name: "Show artwork" }).uncheck();
  await editor.getByRole("checkbox", { name: "Include recently aired" }).check();
  await editor.getByRole("checkbox", { name: "Compact presentation" }).check();
  const range = editor.getByRole("spinbutton", { name: "Date range (days)" });
  await range.fill("1");
  await range.press("Tab");
  const maximum = editor.getByRole("spinbutton", { name: "Maximum episodes" });
  await maximum.fill("3");
  await maximum.press("Tab");
  await card.getByRole("heading", { name: "Recently aired" }).waitFor();
  const edited = await page.evaluate(() => window.edited);
  assert.deepEqual(edited.show_ids, [216]);
  assert.equal(edited.artwork, false);
  assert.equal(edited.compact, true);
  assert.equal(edited.days, 1);
  assert.equal(edited.max_episodes, 3);
  assert.equal(await card.locator(".episode").count(), 3);
  assert.equal(await card.locator("img").count(), 0);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await checkAccessibility(page);
});

test("viewer keeps initial rendering bounded for a 50-show library", async (t) => {
  const page = await open(t, "", 1100);
  const panel = page.locator("tv-show-monitor-panel");
  await panel.getByRole("heading", { name: "Today", exact: true }).waitFor();
  await page.evaluate(() => {
    const show = window.snapshot.shows[0];
    window.publish({
      ...window.snapshot,
      shows: Array.from({ length: 50 }, (_, index) => ({
        ...show, id: 100 + index, name: "Sample programme " + (index + 1), image: null,
        episodes: Array.from({ length: 12 }, (_, slot) => ({
          ...show.episodes[slot % show.episodes.length], id: (100 + index) * 100 + slot,
        })),
      })),
    });
  });
  assert.equal(await panel.locator(".schedule-tile").count(), 45);
  await panel.getByRole("button", { name: "Show more" }).click();
  assert.equal(await panel.locator(".schedule-tile").count(), 90);
  await panel.getByRole("searchbox").fill("Sample programme 50");
  assert.equal(await panel.locator(".schedule-tile").count(), 3);
});

test("one episode per show keeps the earliest upcoming row before applying the limit", async (t) => {
  const page = await open(t, "card");
  const card = page.locator("tv-show-monitor-card");
  const editor = page.locator("tv-show-monitor-card-editor");
  const toggle = editor.getByRole("checkbox", { name: "One episode per show" });
  const rows = card.locator(".episode");
  const visibleEpisodes = () => rows.locator(".copy > span:nth-child(2)").allTextContents();
  await card.getByText("Cached episode", { exact: false }).waitFor();

  const maximum = editor.getByRole("spinbutton", { name: "Maximum episodes" });
  await maximum.fill("2");
  await maximum.press("Tab");
  assert.equal(await toggle.isChecked(), false);
  assert.deepEqual(await visibleEpisodes(), ["S02E02 · Two arrivals", "S02E03 · Three arrivals"]);

  await toggle.check();
  assert.equal(await page.evaluate(() => window.edited.one_episode_per_show), true);
  assert.deepEqual(await visibleEpisodes(), ["S02E02 · Two arrivals", "S02E01 · Cached episode"]);

  await editor.getByRole("listbox", { name: /Shows/ }).selectOption("216");
  await editor.getByRole("checkbox", { name: "Include recently aired" }).check();
  assert.deepEqual(await visibleEpisodes(), ["S02E02 · Two arrivals", "S02E01 · Previous episode"]);

  await toggle.uncheck();
  assert.equal(await page.evaluate(() => window.edited.one_episode_per_show), false);
  assert.deepEqual(await visibleEpisodes(), ["S02E02 · Two arrivals", "S02E03 · Three arrivals"]);
});

test("editing a card field preserves Lovelace layout, visibility and extension settings", async (t) => {
  const page = await open(t, "card");
  const editor = page.locator("tv-show-monitor-card-editor");
  const config = {
    type: "custom:tv-show-monitor-card",
    title: "TV schedule",
    grid_options: { columns: 8, rows: 4 },
    visibility: [{ condition: "state", entity: "input_boolean.show_tv", state: "on" }],
    extension_settings: { keep: ["nested", true] },
  };
  await editor.evaluate((element, source) => element.setConfig(source), config);
  await editor.getByRole("textbox", { name: "Title" }).fill("Evening schedule");
  assert.deepEqual(await page.evaluate(() => window.edited), { ...config, title: "Evening schedule" });
});

test("card editor validates numeric limits and can hide the viewer link", async (t) => {
  const page = await open(t, "card");
  const card = page.locator("tv-show-monitor-card");
  const editor = page.locator("tv-show-monitor-card-editor");
  const link = card.getByRole("link", { name: "Open TV Show Monitor" });
  await link.waitFor();
  await page.evaluate(() => {
    const show = window.snapshot.shows[0];
    const distant = [179, 180].map((days) => ({
      ...show.episodes[3],
      id: 100 + days,
      name: `Episode at offset ${days}`,
      date: new Date(Date.parse("2026-10-12") + days * 86_400_000).toISOString().slice(0, 10),
    }));
    window.publish({ ...window.snapshot, shows: [{ ...show, episodes: [...show.episodes, ...distant] }] });
  });
  for (const [label, field, max] of [
    ["Date range (days)", "days", 180],
    ["Maximum episodes", "max_episodes", 25],
  ]) {
    const input = editor.getByRole("spinbutton", { name: label });
    const before = await page.evaluate(() => window.edited);
    await input.fill(String(max + 1));
    await input.press("Tab");
    await editor.getByText(`Enter a whole number from 1 to ${max}.`).waitFor();
    assert.equal(await input.getAttribute("aria-invalid"), "true");
    assert.deepEqual(await page.evaluate(() => window.edited), before);
    await input.fill(String(max));
    await input.press("Tab");
    assert.equal(await input.getAttribute("aria-invalid"), null);
    assert.equal(await page.evaluate((key) => window.edited[key], field), max);
  }
  await card.getByText("Episode at offset 179", { exact: false }).waitFor();
  assert.equal(await card.getByText("Episode at offset 180", { exact: false }).count(), 0);
  const toggle = editor.getByRole("checkbox", { name: "Show Open TV Show Monitor link" });
  assert.equal(await toggle.isChecked(), true);
  await toggle.uncheck();
  assert.equal(await link.count(), 0);
  assert.equal(await page.evaluate(() => window.edited.show_viewer_link), false);
  await toggle.check();
  await link.waitFor();
});

test("an open show dialog updates its schedule while preserving the description, focus and scroll", async (t) => {
  const page = await open(t, "admin");
  const panel = page.locator("tv-show-monitor-panel");
  const opener = panel.getByRole("button", { name: "Open Severance details" }).first();
  await opener.waitFor();
  await page.evaluate(() => {
    const show = window.snapshot.shows[0];
    window.snapshot = {
      ...window.snapshot,
      shows: [{
        ...show,
        episodes: [
          ...show.episodes,
          ...Array.from({ length: 18 }, (_, index) => ({
            ...show.episodes[3],
            id: 100 + index, name: "Later episode " + index, number: 10 + index,
            url: "https://www.tvmaze.com/episodes/" + (100 + index),
          })),
        ],
      }, ...window.snapshot.shows.slice(1)],
    };
    window.publish(window.snapshot);
  });
  await opener.click();
  const dialog = panel.getByRole("dialog", { name: "Severance" });
  const description = dialog.getByText("A controlled <em>test</em> description.");
  await description.waitFor();
  await dialog.getByText("Verified schedule", { exact: false }).waitFor();
  const retained = dialog.getByRole("link", { name: /Later episode 5$/ });
  await retained.evaluate((link) => {
    const dialog = link.closest("dialog");
    link.focus({ preventScroll: true });
    dialog.scrollTop = 180;
    window.scrollBefore = dialog.scrollTop;
    window.descriptionBefore = dialog.querySelector("#show-summary");
  });
  assert.ok(await page.evaluate(() => window.scrollBefore > 0));
  await page.evaluate(() => {
    const show = window.snapshot.shows[0];
    window.publish({
      ...window.snapshot,
      shows: [
        { ...show, freshness: "stale", episodes: show.episodes.filter(({ id }) => id !== 2) },
        ...window.snapshot.shows.slice(1),
      ],
    });
  });
  assert.equal(await dialog.getByRole("link", { name: /Two arrivals/ }).count(), 0);
  assert.equal(await dialog.getByText("Verified schedule", { exact: false }).count(), 0);
  await dialog.getByText("Cached schedule may be outdated", { exact: false }).waitFor();
  assert.equal(await retained.evaluate((link) => link.getRootNode().activeElement === link), true);
  assert.equal(await dialog.evaluate((element) => element.scrollTop), await page.evaluate(() => window.scrollBefore));
  assert.equal(await description.evaluate((element) => element === window.descriptionBefore), true);
  assert.equal(await page.evaluate(() => window.calls.filter((type) => type.endsWith("/show_details")).length), 1);
});
