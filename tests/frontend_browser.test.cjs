"use strict";
const assert = require("node:assert/strict");
const { once } = require("node:events");
const { readFile } = require("node:fs/promises");
const { createServer } = require("node:http");
const path = require("node:path");
const { after, before, test } = require("node:test");
const { chromium } = require("playwright");

const assets = path.join(__dirname, "../custom_components/tv_show_monitor/frontend");
const modules = new Set(["translations.js", "schedule-client.js", "tv-show-monitor-card.js", "tv-show-monitor-panel.js"]);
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
  page.setDefaultTimeout(7500);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  t.after(async () => {
    await page.close();
    assert.deepEqual(errors, [], "uncaught errors in the browser");
  });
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

// Exercise the rendered management controls. Only provider and config replies
// are simulated. The dialog, WebSocket client and focus handling are real.
async function management(page, count = 2) {
  await page.evaluate((count) => {
    window.requests = [];
    const edition = (id, name, year) => ({
      tvmaze_id: id, canonical_name: name, entered_name: name, premiered: year, network: "Channel " + id,
      references: ["sensor.show_" + id, "automation.remind_" + id],
    });
    window.library = [edition(216, "The Office", "2005"), { tvmaze_id: 8, canonical_name: "The Office" }];
    while (window.library.length < count) {
      window.library.push(edition(1000 + window.library.length, "Programme " + window.library.length, "2024"));
    }
    const result = () => ({ shows: window.library.slice(), max_shows: 50, show_count: window.library.length, reloaded: true });
    window.hass.callWS = async (msg) => {
      window.requests.push(msg);
      if (msg.type.endsWith("/config")) return result();
      if (msg.type.endsWith("/search")) {
        if (window.failSearch) throw new Error("offline");
        const response = {
          query: msg.query, candidates: msg.query === "missing" ? [] :
            [{ tvmaze_id: 44, name: msg.query, network: "Channel 44", premiered: "2025" }],
        };
        if (window.pauseSearch) return new Promise((resolve) => { window.complete = () => resolve(response); });
        return response;
      }
      if (msg.type.endsWith("/remove")) {
        window.library = window.library.filter((show) => show.tvmaze_id !== msg.tvmaze_id);
      } else {
        const show = edition(msg.tvmaze_id, msg.query, "2025");
        if (msg.type.endsWith("/change_match")) {
          window.library = window.library.map((item) => item.tvmaze_id === msg.old_tvmaze_id ? show : item);
        } else if (msg.type.endsWith("/add")) {
          window.library.push(show);
        }
      }
      return result();
    };
  }, count);
  const panel = page.locator("tv-show-monitor-panel");
  await panel.locator("#manage-shows").click();
  const dialog = panel.locator("#dialog-host[open]");
  await dialog.locator(".manage-list").waitFor();
  return dialog;
}

const focused = (locator) => locator.evaluate((node) => node === node.getRootNode().activeElement);

test("Manage traps keyboard focus and names both editions before removal", async (t) => {
  const page = await open(t, "admin");
  const dialog = await management(page);
  assert.ok(await focused(dialog.locator("#show-search")));
  const first = dialog.locator("#close-manage");
  const last = dialog.getByRole("button", { name: /Remove The Office · TVmaze #8/ });
  await first.focus();
  await page.keyboard.press("Shift+Tab");
  assert.ok(await focused(last));
  await page.keyboard.press("Tab");
  assert.ok(await focused(first));
  await dialog.getByRole("button", { name: /Remove The Office .*2005.*Channel 216.*#216/ }).click();
  const confirmation = dialog.locator(".confirm-row");
  assert.match(await confirmation.innerText(), /2005.*Channel 216.*TVmaze #216/);
  assert.match(await confirmation.innerText(), /automation.remind_216/);
  assert.ok(await focused(confirmation.locator("[data-cancel-remove]")));
  await checkAccessibility(page);
  await confirmation.locator("[data-cancel-remove]").click();
  assert.ok(await focused(dialog.locator('[data-remove-id="216"]')));
  await last.click();
  await dialog.locator('[data-confirm-remove="8"]').click();
  assert.ok(await focused(dialog.locator('[data-remove-id="216"]')));
  assert.equal(await dialog.locator(".manage-row").count(), 1);
  assert.deepEqual(await page.evaluate(() => window.library.map((s) => s.tvmaze_id)), [216]);
  await page.keyboard.press("Escape");
  assert.equal(await dialog.count(), 0);
  assert.ok(await focused(page.locator("#manage-shows")));
});

test("An offline search is distinct from an empty search and can be retried in a long library", async (t) => {
  const page = await open(t,"admin", 340);
  const dialog = await management(page, 49);
  const search = dialog.locator("#show-search");
  assert.ok((await search.boundingBox()).y < 400);
  await page.evaluate(() => { window.failSearch = true; });
  await search.fill("The Bridge");
  await search.press("Enter");
  await dialog.getByRole("alert").waitFor();
  assert.ok(await focused(dialog.locator("#retry-search")));
  assert.equal(await search.inputValue(), "The Bridge");
  assert.equal(await dialog.getByText("No matching TVmaze shows found.").count(), 0);
  await page.evaluate(() => { window.failSearch = false; });
  await dialog.locator("#retry-search").click();
  await dialog.locator("[data-add-id]").waitFor();
  assert.ok(await focused(dialog.locator("[data-add-id]")));
  await search.fill("missing");
  assert.equal(await dialog.locator("[data-add-id]").count(), 0);
  await search.press("Enter");
  await dialog.getByText("No matching TVmaze shows found.").waitFor();
  assert.equal(await dialog.getByRole("alert").count(), 0);
  await search.fill("Dark");
  await search.press("Enter");
  await dialog.locator("[data-add-id]").click();
  await dialog.getByText("You have reached the limit", { exact: false }).waitFor();
  assert.equal(await search.count(), 0);
  assert.equal(await dialog.locator(".manage-row").count(), 50);
});

test("Edited, late and deleted-target searches cannot mutate the wrong title", async (t) => {
  const page = await open(t, "admin");
  const dialog = await management(page);
  const search = dialog.locator("#show-search");
  await page.evaluate(() => { window.pauseSearch = true; });
  await search.fill("The Bridge");
  await search.press("Enter");
  await dialog.getByText("Searching TVmaze…").waitFor();
  await search.fill("Dark");
  await page.evaluate(() => { window.complete(); window.pauseSearch = false; });
  assert.equal(await dialog.locator("[data-add-id]").count(), 0);
  await search.press("Enter");
  await dialog.locator("[data-add-id]").waitFor();
  await search.fill("Different");
  assert.equal(await dialog.locator("[data-add-id]").count(), 0);
  await dialog.locator('[data-change-match-id="216"]').click();
  await search.press("Enter");
  await dialog.locator("[data-add-id]").waitFor();
  await page.evaluate(() => {
    window.library = window.library.filter((s) => s.tvmaze_id !== 216);
    window.publish({ ...window.snapshot, shows: window.snapshot.shows.slice(1) });
  });
  await dialog.getByRole("heading", { name: "Add a show" }).waitFor();
  assert.equal(await dialog.locator("[data-add-id]").count(), 0);
  assert.equal(await dialog.locator("#cancel-change-match").count(), 0);
  assert.equal(await page.evaluate(() => window.requests.filter((msg) => /\/(change_match|add)$/.test(msg.type)).length), 0);
  await dialog.locator('[data-change-match-id="8"]').click();
  await dialog.locator('[data-remove-id="8"]').click();
  await dialog.locator("[data-confirm-remove]").click();
  await dialog.getByRole("heading", { name: "Add a show" }).waitFor();
  assert.equal(await dialog.locator("#cancel-change-match").count(), 0);
});

test("Replacement requires an explicit comparison and keeps the selected edition on cancellation", async (t) => {
  const page = await open(t, "admin&dark", 360);
  const dialog = await management(page);
  await dialog.locator('[data-change-match-id="216"]').click();
  await dialog.locator("#show-search").fill("The Office");
  await dialog.locator("#submit-search").click();
  const use = dialog.getByRole("button", { name: /Use match .*2025.*#44/ });
  await use.click();
  const confirm = dialog.locator("#confirm-replacement");
  assert.match(await confirm.getAttribute("aria-label"), /#216.*#44/);
  assert.match(await dialog.locator("#replacement-description").innerText(), /sensor.show_216.*automation.remind_216/);
  assert.ok(await focused(dialog.locator("#cancel-replacement")));
  await checkAccessibility(page);
  await dialog.locator("#cancel-replacement").click();
  assert.ok(await focused(use));
  assert.equal(await page.evaluate(() => window.library[0].tvmaze_id),216);
  await use.click();
  await confirm.click();
  await dialog.locator('[data-change-match-id="44"]').waitFor();
  assert.ok(await focused(dialog.locator('[data-change-match-id="44"]')));
  const changes = await page.evaluate(() => window.requests.filter((msg) => msg.type.endsWith("/change_match")));
  assert.deepEqual(changes, [{ type:"tv_show_monitor/change_match", old_tvmaze_id:216, tvmaze_id:44,
    query:"The Office", confirm_device_change:true }]);
});

test("Card rejects bad ID lists without reverting to all readable shows", async (t) => {
  const page = await open(t, "card");
  const card = page.locator("tv-show-monitor-card");
  await card.locator(".episode").first().waitFor();
  const invalid = await card.evaluate((element) => {
    const results = [];
    for (const show_ids of ["216", 216, null, [0], [1.5], [true], [" "], ["bogus",216], Array(51).fill(216)]) {
      try { element.setConfig({ show_ids }); } catch (error) {
        results.push([error.message, element.shadowRoot.querySelectorAll(".episode").length]);
      }
    }
    return results;
  });
  assert.equal(invalid.length, 9);
  for (const [message, count] of invalid) {
    assert.match(message, /show_ids: \[216\]/);
    assert.equal(count, 0);
  }
  await card.evaluate((element) => element.setConfig({ show_ids: ["216","216"] }));
  assert.equal(await card.locator(".episode").count(), 3);
  await card.evaluate((element) => element.setConfig({ show_ids: [404] }));
  await card.getByText("No selected shows are available.").waitFor();
  await card.evaluate((element) => element.setConfig({ show_ids: [] }));
  assert.equal(await card.locator(".episode").count(), 4);
});

test("Card and editor share a retry, suppress stale snapshots and follow entity renames", async (t) => {
  const page = await open(t, "card");
  const card = page.locator("tv-show-monitor-card");
  const editor = page.locator("tv-show-monitor-card-editor");
  await card.locator(".episode").first().waitFor();
  await page.evaluate(() => {
    window.attempts = 0;
    window.stops = 0;
    const connection = { async subscribeMessage(receive) {
      window.attempts++;
      if (window.attempts === 1) throw new Error("temporary error");
      window.send = receive;
      receive(window.snapshot);
      return () => { window.stops++; };
    } };
    window.newHass = { ...window.hass, connection };
    for (const element of document.querySelectorAll("#dashboard > *")) element.hass = window.newHass;
  });
  await card.getByRole("button", { name: "Retry" }).click();
  assert.equal(await page.evaluate(() => window.attempts), 2);
  assert.equal(await editor.locator("option").count(), 3);
  await page.evaluate(() => {
    const renamed = "sensor.custom_episode_name";
    window.newHass.states = { [renamed]: { state:"2026-10-12", attributes:{} } };
    window.send({ ...window.snapshot, shows:[{ ...window.snapshot.shows[0], entity_id: renamed }] });
  });
  await card.locator(".episode").first().click();
  assert.equal(await page.evaluate(() => window.lastEntity), "sensor.custom_episode_name");
  await page.evaluate(() => window.send({ available:false }));
  assert.equal(await card.locator(".episode").count(),0);
  assert.equal(await card.locator("#retry").count(),0);
  assert.equal(await editor.locator("option").count(),0);
  await page.evaluate(() => window.send(window.snapshot));
  await card.evaluate((element) => element.remove());
  assert.equal(await page.evaluate(() => window.stops),0);
  await editor.evaluate((element) => element.remove());
  assert.equal(await page.evaluate(() => window.stops),1);
});

test("Viewer clears old counts, recovers on the same connection, and cancels abandoned retries", async (t) => {
  const page = await open(t, "");
  const summary = page.locator("#schedule-summary");
  await summary.waitFor();
  await page.evaluate(() => {
    window.attempts = 0;
    window.panel = document.querySelector("tv-show-monitor-panel");
    window.panel.hass = { ...window.hass, connection: { async subscribeMessage(receive) {
      if (++window.attempts === 1) throw new Error("interrupted");
      receive(window.snapshot);
      return () => {};
    } } };
  });
  await page.locator("#retry-schedule").waitFor();
  assert.ok(await summary.isHidden());
  assert.equal(await summary.locator("dd").count(),0);
  await summary.waitFor();
  assert.equal(await page.evaluate(() => window.attempts),2);
  await page.evaluate(() => {
    window.panel.hass = { ...window.hass, connection: { async subscribeMessage() {
      window.attempts++;
      throw new Error("no subscription");
    } } };
  });
  await page.locator("#retry-schedule").waitFor();
  await page.evaluate(() => window.panel.remove());
  await page.waitForTimeout(1150);
  assert.equal(await page.evaluate(() => window.attempts),3);
});

test("Upcoming rows exclude withdrawals and sort simultaneous episodes by show ID", async (t) => {
  const page = await open(t, "card");
  const card = page.locator("tv-show-monitor-card");
  await card.locator(".episode").first().waitFor();
  await page.evaluate(() => {
    const series = window.snapshot.shows[0];
    const [, item] = series.episodes;
    window.publish({ ...window.snapshot, shows:[
      { ...series, id: 20, name: "The Office", label:"The Office (2005) · TVmaze #20",
        episodes:[{ ...item, id:1 }] },
      { ...series, id: 10, name: "The Office", label:"The Office (2001) · TVmaze #10",
        episodes:[{ ...item,id:50 }, { ...item, id:3, name:"Withdrawn", confirmed:false,eligible:false }] },
    ] });
  });
  assert.deepEqual(await card.locator(".show").allTextContents(), ["The Office (2001) · TVmaze #10","The Office (2005) · TVmaze #20"]);
  assert.equal(await card.getByText("Withdrawn", { exact:false }).count(),0);
});

test("Details identify partial lists, withdrawn episodes, reminder eligibility and cross-year dates", async (t) => {
  const page = await open(t, "admin");
  await page.locator(".schedule-tile").first().waitFor();
  await page.evaluate(() => {
    const show = window.snapshot.shows[0];
    show.truncated = true;
    show.reminder = { status:"scheduled", at:"2026-10-12T19:31:00Z", episode_id:2, requires_refresh:true };
    show.episodes[1].stamp = "2026-10-12T20:01:00Z";
    show.episodes.push({ id:999, name:"Retained but unconfirmed", date:"2026-10-16", stamp:null, confirmed:false, eligible:false });
    show.episodes.push({ id:888, name:"Next year", date:"2027-01-02", stamp:null });
    window.publish(window.snapshot);
  });
  await page.getByText("in 61 minutes").waitFor();
  await page.getByRole("button", { name:"Open Severance details" }).first().click();
  const dialog = page.locator("#show-detail-dialog");
  assert.match(await dialog.locator("#show-detail-freshness").innerText(),/Verified schedule.*Partial list/);
  assert.match(await dialog.innerText(),/2027/);
  assert.match(await dialog.locator("#show-reminder").innerText(), /Next event.*another successful check.*automation event/s);
  const withdrawn = dialog.locator("section").filter({has:page.getByRole("heading",{name:"Unconfirmed episodes"})});
  assert.match(await withdrawn.innerText(), /Retained but unconfirmed/);
  const future = dialog.locator("section").filter({has:page.getByRole("heading",{name:"Upcoming episodes"})});
  assert.doesNotMatch(await future.innerText(), /Retained but unconfirmed/);
  await page.evaluate(() => {
    window.snapshot.shows[0].reminder = {status:"date_only"};
    window.snapshot.shows[0].entity_id = "sensor.custom_episode_name";
    window.hass.states = { "sensor.custom_episode_name": { state:"2026-10-12", attributes:{} } };
    window.publish(window.snapshot);
  });
  assert.match(await dialog.locator("#show-reminder").innerText(), /Date-only releases/);
  await dialog.locator("#show-entity-info").click();
  assert.equal(await page.evaluate(() => window.lastEntity), "sensor.custom_episode_name");
});

test("Not scheduled still includes a show after its last episode today and preserves today's total", async (t) => {
  const page = await open(t, "");
  await page.locator(".schedule-tile").first().waitFor();
  await page.evaluate(() => {
    const show = window.snapshot.shows[0];
    const episode = { ...show.episodes[1], stamp:"2026-10-12T18:00:00Z" };
    window.publish({ ...window.snapshot, shows:[
      { ...show, episodes:[episode] },
      { ...show,id:3,name:"Date only",episodes:[{...episode,id:4,stamp:null}] },
    ] });
  });
  assert.equal(await page.locator("#schedule-summary dd").first().innerText(),"2");
  await page.getByRole("button",{name:"Not scheduled"}).click();
  assert.deepEqual(await page.locator(".show-link").allTextContents(),["Severance"]);
  await page.getByRole("button",{name:"Next 7 days"}).click();
  assert.deepEqual(await page.locator(".show-link").allTextContents(),["Date only"]);
});

test("Fallback uses the published date for both missing and blank airtimes", async (t) => {
  const page = await open(t, "wait");
  await page.waitForFunction(() => window.subscriptions === 1);
  await page.evaluate(() => {
    window.hass.states = { "sensor.date_only": { state: "2026-10-15", attributes: {
      tv_show_monitor_entity:true, show_name:"Date only", next_episode_found:true,
      episode_name:"Upcoming", episode_id:2, air_date:"2026-10-15", air_stamp:"2026-10-15T01:00:00Z",
      previous_episode_id:1, previous_episode_name:"Previous", previous_air_date:"2026-10-11",
      previous_air_time:"", previous_air_stamp:"2026-10-11T01:00:00Z",
    } } };
    window.publish({ available:false });
  });
  const dates = await page.locator(".card .detail").allTextContents();
  assert.deepEqual(dates,["2026-10-15 · Time unannounced","2026-10-11 · Time unannounced"]);
});

for (const [language, direction, labels] of [
  ["de","ltr", ["Serien verwalten","TVmaze nach Serientitel durchsuchen","Voraberinnerung","Zeitraum in Tagen","TV Show Monitor öffnen"]],
  ["ar","rtl", ["إدارة المسلسلات","ابحث في TVmaze باسم المسلسل","تذكير مسبق","الفترة بالأيام","فتح TV Show Monitor"]],
]) {
  test("Management, reminder and editor labels at phone width in " + language, async (t) => {
    const page = await open(t,"admin",320);
    const panel = page.locator("tv-show-monitor-panel");
    await panel.locator(".schedule-tile").first().waitFor();
    await page.evaluate((language) => {
      document.documentElement.style.fontSize = "20px";
      window.snapshot.shows[0].reminder = {status:"disabled"};
      window.hass = { ...window.hass, locale: { language, time_format:"24" } };
      const viewer = document.querySelector("tv-show-monitor-panel");
      viewer.hass = window.hass;
      window.publish(window.snapshot);
    },language);
    assert.equal(await panel.getAttribute("dir"),direction);
    await panel.locator(".show-link").first().click();
    assert.match(await panel.locator("#show-reminder").innerText(), new RegExp(labels[2]));
    await panel.locator("#close-show-detail").click();
    await panel.getByRole("button",{ name:labels[0] }).waitFor();
    const dialog = await management(page);
    await dialog.getByRole("searchbox", { name:labels[1] }).fill("Dark");
    await dialog.locator("#submit-search").click();
    await dialog.locator("[data-add-id]").waitFor();
    assert.equal(await dialog.locator(".dialog-body").evaluate((body) => body.scrollWidth <= body.clientWidth),true);
    await checkAccessibility(page);
    await page.keyboard.press("Escape");
    assert.ok(await focused(panel.locator("#manage-shows")));
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);

    const other = await open(t, "card&dark",320);
    await other.locator(".episode").first().waitFor();
    await other.evaluate((language) => {
      for (const element of document.querySelectorAll("#dashboard > *")) {
        element.hass = { ...window.hass, locale: {language, time_format:"24"} };
      }
    }, language);
    await other.getByRole("spinbutton",{ name:labels[3] }).waitFor();
    await other.getByRole("link",{ name:labels[4] }).waitFor();
    assert.equal(await other.locator("tv-show-monitor-card").getAttribute("dir"),direction);
    assert.equal(await other.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);
    await checkAccessibility(other);
  });
}

test("Hour-cycle settings and localized singular and plural counts are respected", async (t) => {
  const page = await open(t, "card");
  const card = page.locator("tv-show-monitor-card");
  await card.locator(".episode").first().waitFor();
  const time = card.locator(".episode .sub").first();
  for (const [format,expected] of [["12",/8:00\s*pm/i],["24",/20:00/]]) {
    await card.evaluate((element, time_format) => {
      element.hass = { ...window.hass, locale: {language:"en-US", time_format} };
    },format);
    assert.match(await time.innerText(),expected);
  }
  const counts = await page.evaluate(async () => {
    const { translate } = await import("/translations.js");
    return [1,2].map((count) => translate(window.hass, "extraEpisodes", { count }));
  });
  assert.deepEqual(counts,["+1 episode in show details","+2 episodes in show details"]);
});

test("The narrow reader menu sends Home Assistant's navigation event", async (t) => {
  const page = await open(t, "", 320);
  const menu = page.getByRole("button", { name: "Open Home Assistant menu" });
  await page.evaluate(() => {
    window.toggles = 0;
    document.addEventListener("hass-toggle-menu", () => window.toggles++);
  });
  await menu.click();
  assert.equal(await page.evaluate(() => window.toggles),1);
  assert.equal(await page.locator("#manage-shows").isVisible(),false);
  await page.setViewportSize({width:1024,height:768});
  assert.equal(await menu.count(),0);
  await page.locator("tv-show-monitor-panel").evaluate((element) => { element.narrow = true; });
  assert.equal(await menu.count(),1);
});

test("A viewer and two cards share one recovering subscription across a live rename", async (t) => {
  const page = await open(t, "admin");
  const viewer = page.locator("tv-show-monitor-panel");
  await viewer.locator(".schedule-tile").first().waitFor();
  await page.evaluate(() => {
    window.retries = 0;
    window.stopCount = 0;
    window.hass = { ...window.hass, connection: { async subscribeMessage(receive) {
      if (++window.retries === 1) throw Error("offline");
      window.receive = receive;
      receive(window.snapshot);
      return () => { window.stopCount++; };
    } } };
    document.querySelector("tv-show-monitor-panel").hass = window.hass;
    for (let i = 0; i < 2; i++) {
      const card = document.createElement("tv-show-monitor-card");
      card.setConfig({ show_ids: [216] });
      document.querySelector("#dashboard").append(card);
      card.hass = window.hass;
    }
  });
  const cards = page.locator("tv-show-monitor-card");
  await cards.last().locator(".episode").first().waitFor();
  assert.equal(await page.evaluate(() => window.retries), 2);
  await viewer.locator(".show-link").first().click();
  await page.evaluate(() => {
    const entity_id = "sensor.shared_rename";
    window.hass.states = { [entity_id]: {state: "2026-10-12", attributes: {}} };
    window.receive({ ...window.snapshot, shows: [{ ...window.snapshot.shows[0], entity_id }] });
  });
  await viewer.locator("#show-entity-info").click();
  assert.equal(await page.evaluate(() => window.lastEntity), "sensor.shared_rename");
  await page.keyboard.press("Escape");
  for (const card of await cards.all()) {
    await page.evaluate(() => { window.lastEntity = null; });
    await card.locator(".episode").first().click();
    assert.equal(await page.evaluate(() => window.lastEntity), "sensor.shared_rename");
  }
  await page.evaluate(() => {
    window.hass.states = {};
    window.receive({ ...window.snapshot, shows: [] });
  });
  assert.equal(await cards.locator(".episode").count(), 0);
  assert.equal(await cards.getByText("No selected shows are available.").count(), 2);
  await page.evaluate(() => {
    document.querySelector("#viewer").replaceChildren();
    document.querySelector("#dashboard").replaceChildren();
  });
  assert.deepEqual(await page.evaluate(() => [window.retries, window.stopCount]), [2, 1]);
});

test("Countdown boundaries, local midnight and date-only announcements", async (t) => {
  const page = await open(t, "admin");
  await page.locator(".schedule-tile").first().waitFor();
  for (const locale of ["en-IE", "de", "ar"]) {
    const minutes = [59, 60, 61, 119];
    const actual = await page.evaluate(async ({ minutes, locale }) => {
      const ui = await import("/schedule-client.js");
      const now = new Date();
      return minutes.map((value) => ui.countdown({
        date: "2026-10-12", stamp: new Date(+now + value * 60000).toISOString(),
      }, now, "2026-10-12", locale));
    }, { minutes, locale });
    const relative = new Intl.RelativeTimeFormat(locale);
    assert.deepEqual(actual, minutes.map((n) => relative.format(n, "minute")));
  }
  for (const [zone, stamp] of [
    ["Pacific/Auckland", "2026-10-14T11:00:00Z"],
    ["America/Los_Angeles", "2026-10-15T07:00:00Z"],
  ]) {
    const actual = await page.evaluate(async ({zone, stamp}) => {
      const ui = await import("/schedule-client.js");
      const hass = { locale: {language: "en-IE", time_format: "24"} };
      const row = { date: "2026-10-15", stamp };
      return [row, {...row,stamp:null}].map((e) => ui.formatEpisodeTime(e, hass, zone, "2026-10-12"));
    }, {zone, stamp});
    assert.match(actual[0], /15 Oct.*\b0?0:00/);
    assert.match(actual[1], /15 Oct.*Time unannounced/);
    assert.doesNotMatch(actual[1], /\d+:\d+/);
  }
});

test("Forced colors preserve keyboard actions and focus in Manage", async (t) => {
  const page = await open(t, "admin", 320);
  await page.emulateMedia({ forcedColors: "active" });
  const dialog = await management(page);
  await page.keyboard.press("Escape");
  await page.keyboard.press("Enter");
  await dialog.locator("#show-search").waitFor();
  await page.keyboard.type("Dark");
  await page.keyboard.press("Enter");
  const add = dialog.locator("[data-add-id='44']");
  await add.waitFor();
  for (let i=0; i < 8 && !await focused(add); i++) await page.keyboard.press("Tab");
  assert.ok(await focused(add));
  assert.notEqual(await add.evaluate((el) => getComputedStyle(el).outlineStyle), "none");
  await page.keyboard.press("Enter");
  const remove = dialog.locator("[data-remove-id='44']");
  await remove.waitFor();
  for (let i=0; i < 16 && !await focused(remove); i++) await page.keyboard.press("Tab");
  assert.ok(await focused(remove));
  await page.keyboard.press("Enter");
  const cancel = dialog.locator("[data-cancel-remove]");
  for (let i=0; i < 16 && !await focused(cancel); i++) await page.keyboard.press("Tab");
  assert.ok(await focused(cancel));
  await page.keyboard.press("Enter");
  assert.equal(await remove.count(), 1);
  await page.keyboard.press("Escape");
  assert.ok(await focused(page.locator("#manage-shows")));
  assert.equal(await page.evaluate(() => window.library.length), 3);
});
