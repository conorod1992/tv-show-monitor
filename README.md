# TV Show Monitor

TV Show Monitor is a UI-configured Home Assistant custom integration that checks
[TVmaze](https://www.tvmaze.com/) for the next scheduled episode of each show you
follow. It creates one sensor and one Home Assistant device per TV show.

## Installation

### HACS

1. Open HACS, select **Integrations**, then open the three-dot menu.
2. Choose **Custom repositories**.
3. Add `https://github.com/conorod1992/tv-show-monitor` as an **Integration**.
4. Search for **TV Show Monitor**, install it, and restart Home Assistant.

### Manual

Copy `custom_components/tv_show_monitor` into the `custom_components` directory
inside your Home Assistant configuration directory, then restart Home Assistant.

## Setup and title matching

Go to **Settings → Devices & services → Add integration**, search for **TV Show
Monitor**, and enter one show per line. Whitespace and blank lines are ignored;
exact duplicate entries are removed case-insensitively. Up to 50 shows are allowed.

During setup, every entered title is searched using TVmaze's show-search API. A
single result, or one clear exact-title result among differently named results, is
selected automatically. If TVmaze returns multiple plausible same-title matches,
TV Show Monitor asks you to choose and shows useful metadata such as premiere year,
country, network or web channel, and status. Setup is rejected in full if any title
cannot be resolved or two titles resolve to the same show. Routine polling uses the
saved TVmaze ID, not the title.

Open the integration's **Configure** dialog to manage shows through dedicated
**Add show**, **Remove show**, and **Change TVmaze match** flows. Adding a show only
searches the new title; removing a show performs no title lookup. Changing a match
lets you search again and explicitly select the correct TVmaze result. Polling
interval changes are handled separately and never rematch shows. The final followed
show may be removed; when the list is empty, Configure only offers actions that are
valid for an empty monitor.

## TV Show Monitor viewer

Open **TV Show Monitor** at `/tv-show-monitor` in your Home Assistant to see today's
episodes, the next seven local calendar dates, and your followed-show count.
The overview groups episodes into **Today**, **Upcoming**, and **Recently
aired**. It also distinguishes shows awaiting a schedule, in development,
with an undetermined status, or ended. Use the show-name search or the
**Next 7 days** and **Not scheduled** filters.

The viewer groups multiple episodes under the same show within each section.
Cards show artwork, the episode code and name, the network or streaming
service, runtime, the local airing time and a countdown when available.
Cached, unavailable and incomplete schedules have text labels. Administrators
can request a coordinated update with **Refresh schedule**.

Select a show name to open its details. The dialog includes the TVmaze
description when available, upcoming and recent episodes, seasons represented
in the cache, schedule freshness and the last successful check. It links to
TVmaze and the standard Home Assistant entity details. The integration uses
the show description from its ordinary refresh and reads the cache when you
open the dialog. Episode dates and freshness update while the dialog is open.
Episode one can be identified as a season opener. Season
lengths and finales require information beyond the cached episode listings.

Home Assistant administrators also see a **Manage shows** button in the viewer. It
opens a dedicated dialog that lists the current followed shows, lets you remove a
show with confirmation, **change an existing TVmaze match**, and searches TVmaze
for shows to add. Rematching searches and validates the replacement result before
replacing the existing show; unsuccessful searches do not remove the current match. Search results show
useful disambiguation details such as premiere year, country, network and status,
and already-followed results are clearly disabled. Add/remove changes are written to
the integration's normal config-entry options and applied through the same reload
path used by the Configure flow, so entity/device cleanup and normal lifecycle
handling remain consistent. Non-administrator users keep read-only access to the
viewer and do not see the management control.

The management dialog is kept separate from the programme-card rendering. Normal
Home Assistant state updates can therefore refresh episode cards without closing an
in-progress search or removal confirmation.

The viewer is available as a Home Assistant panel, but it is **hidden from the
sidebar by default** to avoid adding clutter. Users who want quick access can choose
to show it in their sidebar.

## Lovelace dashboard card

After TV Show Monitor is set up, edit a dashboard, select **Add card**, and
search for **TV Show Monitor** under **By card**. The integration loads the
card module automatically.
After installing or upgrading the integration, reload the Home Assistant page
before opening the card picker. Automatically loaded card and viewer assets
use release-specific URLs so the browser fetches the new files after an upgrade.
The visual editor lets you choose a title, 1–180 days, up to 25 episode rows,
specific followed shows, artwork, recent episodes, compact spacing and whether
to show the viewer link.
Leave the show selection empty to include all followed shows you can read.
Enable **One episode per show** to keep only the earliest upcoming episode
for each show in the date range. The card applies this before the row limit.
Recent episodes use the spare rows after the upcoming list.

The card uses the same schedule cache as the viewer. Select an episode to
open the show's Home Assistant entity or use **Open TV Show Monitor** for
show details. Dashboards configured in YAML can use the same card type.

```yaml
type: custom:tv-show-monitor-card
title: This week's TV
days: 7
max_episodes: 8
one_episode_per_show: true
artwork: true
recent: true
compact: false
show_viewer_link: true
# Optional list of TVmaze show IDs
# show_ids: [216]
```

In an installation that manages dashboard resources explicitly, the module
URL is `/tv_show_monitor_frontend/tv-show-monitor-card.js`, with resource type
**JavaScript module**. The normal integration setup requires no resource entry.

## Sensor states

Each entity is naturally named from the canonical TVmaze title, for example
`sensor.severance_next_episode`.

- A scheduled episode: its TVmaze air date in ISO format, such as `2026-10-12`.
- A `Running` show with no scheduled episode: `No next episode scheduled`.
- An `Ended` show with no scheduled episode: `Ended`.
- An `In Development` show with no scheduled episode: `In Development`.
- A `To Be Determined` show with no scheduled episode: `To Be Determined`.
- A successful check with no episode and no recognised lifecycle status: `No next episode found`.
- No successful check yet: unavailable.

The sensor state intentionally remains simple and stable whenever an actual next
episode exists. Richer programme and schedule information is exposed as attributes.
When TVmaze provides show artwork, the sensor also uses the show's poster as its Home
Assistant entity picture. The smaller TVmaze image is preferred to keep dashboard
image loads lightweight, with the original image used only as a fallback.

Template example:

```jinja2
{{ states('sensor.severance_next_episode') }}
```

### Integration schedule sensors

The **TV Show Monitor** device has a native timestamp for the next known exact
airing, counts for today and the next seven days, a followed-show count, and a
count of shows without fresh verified schedule data. The next show's name,
recently aired count, and shows awaiting a schedule can be enabled on the device.

- Today and the seven-day window include episodes that have already aired today.
  The seven-day window runs from today through six days from today in Home
  Assistant's timezone. Simultaneous episodes count individually.
- Recent means episodes known to have aired today or on the preceding six local
  dates. An episode with a date but no reliable time counts as aired once that
  local date has passed.
- The next timestamp and next show represent the earliest eligible future airtime.
  Stale dates can still appear in the viewer and date counts. An episode whose
  schedule was contradicted, or whose show is unavailable, cannot supply the
  next-airing timestamp. Same-time ties use the lowest TVmaze show ID.
- A show awaits a schedule if TVmaze lists it as running and its verified list
  contains no upcoming date. Episode counts include usable cached dates after a
  failed refresh and can be partial. Check the outdated count or diagnostics
  for coverage. A count is unknown if shows exist and none has usable data.

The existing per-show sensor still reports the TVmaze next episode and its
published date. The expanded schedule uses the absolute timestamp to calculate
Home Assistant-local dates when available. It keeps up to 128 upcoming and
64 recent episodes per show, including specials, outside Recorder attributes.
The expanded cache advances locally at airtime and midnight. The per-show
sensor gets its next pointer from the next successful TVmaze refresh.

## Attributes

When available, each sensor exposes:

- TVmaze show ID, show name and current show status;
- ended date for ended shows;
- current network and/or web channel;
- TVmaze's normal schedule days and time;
- next episode ID/name, season, episode number and `S02E04`-style code;
- next air date/time, ISO air stamp, `next_airing`, runtime and episode URL;
- `days_until`, calculated from Home Assistant's current local date;
- previous episode ID/name, season, episode number/code and air date/time;
- show URL, configured polling interval and refresh diagnostics.

For an ended show with no next episode, the previous episode is also exposed through
`final_episode_*` attributes so dashboards and automations can identify the final
known episode directly.

A valid no-episode result includes `next_episode_found: false`. Every result reports
the latest attempt and whether it succeeded; a failed attempt also exposes a short,
safe `last_error`. Last-good lifecycle metadata, artwork, previous episode and next
episode data are preserved through transient refresh failures and Home Assistant
restarts.

## Visual automations

In the automation editor, add **Episode starts airing**, **New episodes
scheduled**, or **Show status changed**. Under **By target**, select the
**TV Show Monitor** device or its **Events** entity to watch the whole
integration. Use the optional **Shows** picker to narrow the trigger to
one or more followed show devices. On Home Assistant 2026.6, enable
**Purpose-specific triggers and conditions** under **Settings → System → Labs**
for the visual picker and the built-in Event received trigger.

- **Notify when a followed show ends or is cancelled.** Add **Show status
  changed**, leave **Shows** empty, choose **Ended (includes cancellations)**
  under **New status**, and add a notification action. TVmaze groups
  cancellations and planned endings into the same status.
- **Listen for more than one type of event.** Add **Event received**, target
  **TV Show Monitor Events**, and select the event types you want, such as
  **Episode starts airing** and **New episodes scheduled**. The entity also
  shows the last occurrence in Home Assistant.

Both interfaces provide `event_type`, `occurred_at`, `show_name`, and
`tvmaze_show_id`. The named triggers put these fields directly under
`trigger`. Event received exposes them through `trigger.to_state.attributes`.
Airing adds `episode_id`, `episode_name`, `episode_code`, season, episode number,
published date and time, and `air_stamp`. New schedules provide those episode
details as a grouped `episodes` list. Status changes provide `old_status`
and `new_status`.

The airing trigger uses the existing local scheduler and accepts up to two
minutes of dispatch delay. It reports scheduled airtime, which does not
confirm streaming availability. Setup and reload refreshes establish the
baseline without replaying occurrences. New-schedule notifications require
two comparable verified schedules. A published date is enough to count as
scheduled, and changes to a known episode's time do not count as additions.

## Home Assistant events

### Episode today

`tv_show_monitor_episode_today` fires once when a monitored episode's airing date is
today in Home Assistant's local time. If a new episode is first discovered during
the day, the event can still fire on that refresh rather than waiting for another
midnight.

### Episode airing

`tv_show_monitor_episode_airing` fires at the known airing time. The integration
schedules this locally from TVmaze's absolute air timestamp, so it does not depend on
the normal 24-hour polling interval happening at exactly the right moment.

Both episode events include:

- `tvmaze_show_id` and `show_name`;
- episode ID, name, season, number and episode code;
- air date, air time and air stamp;
- runtime;
- network and web channel when known.

Delivery markers are persisted so normal refreshes and Home Assistant restarts do
not repeat an event that has already fired for the same scheduled episode.
On startup, events use the schedule after the first refresh attempt. A temporary
API failure preserves uncontradicted cached dates. An episode withdrawn from the
schedule, or a show made unavailable after repeated not-found responses, stops
driving episode events. For shows already followed, an eligible airing missed
by up to six hours can still trigger. Adding a show imports its recent history
for display and queries. Exact airing events begin with subsequent airings.

### Status changed

`tv_show_monitor_status_changed` fires when TVmaze changes a known show status, for
example from `Running` to `Ended`. Event data includes `tvmaze_show_id`, `show_name`,
`old_status`, and `new_status`.

### Schedule changed

After the integration has established a successful baseline, meaningful changes to
the next-episode schedule fire a `tv_show_monitor_schedule_changed` Home Assistant
event. Initial setup does not emit an event simply because a show already has an
upcoming episode.

`change_type` is one of:

- `scheduled` — a show with no known next episode gains one;
- `schedule_cleared` — a future scheduled next episode disappears;
- `next_episode_changed` — TVmaze replaces the future next episode with a different one;
- `rescheduled` — the same episode ID has a different air date or air stamp.

Normal episode progression after an episode has aired is not treated as a schedule
correction just because TVmaze now reports the following episode as next.

Schedule-change event data includes `tvmaze_show_id`, `show_name`, old/new episode
IDs, old/new air dates and old/new air stamps.

Example event trigger:

```yaml
triggers:
  - trigger: event
    event_type: tv_show_monitor_episode_today
conditions: []
actions:
  - action: notify.notify
    data:
      title: New episode today
      message: >-
        {{ trigger.event.data.show_name }} —
        {{ trigger.event.data.episode_code }}
        {{ trigger.event.data.episode_name }}
mode: single
```

## Optional notification automation blueprints

Two importable Home Assistant automation blueprints are maintained in the
[blueprints/automation](blueprints/automation) directory:

- [Episode notification](blueprints/automation/tv_show_monitor_episode_notification.yaml):
  choose between the episode-today and exact-airing events.
- [Schedule and status alerts](blueprints/automation/tv_show_monitor_schedule_alerts.yaml):
  notify when a future schedule changes or a show status changes.

In Home Assistant, open **Settings → Automations & scenes → Blueprints → Import
blueprint**, and paste the GitHub URL of the relevant YAML file (using the **main**
branch after release). Create an automation from the imported blueprint, select a
`notify` entity, and optionally enter an exact show name to restrict notifications.
For example, the episode blueprint URL is:

`https://github.com/conorod1992/tv-show-monitor/blob/main/blueprints/automation/tv_show_monitor_episode_notification.yaml`

These blueprints are **examples to import separately**, not files that HACS
automatically installs into Home Assistant's blueprint directory. Notifications
are delivered by the selected Home Assistant notify entity; the integration
itself does not send them. Existing setups with only legacy `notify.*` actions
and no notify entity can use the event examples above instead. The airing event
is emitted at the known broadcast timestamp. Advance notifications use the
separate reminder event.

### Advance reminders

1. In **Settings → Devices & services → TV Show Monitor → Configure → Advance
   reminders**, select one or more timings from 5 minutes to 1 week.
2. Import [TV Show Monitor – Advance reminder](blueprints/automation/tv_show_monitor_advance_reminder.yaml)
   through **Settings → Automations & scenes → Blueprints → Import blueprint**.
   Paste the blueprint's GitHub URL, then create an automation and choose a
   notify entity, an optional show name, and a reminder timing.

You can also use a native event trigger on `tv_show_monitor_episode_reminder`
and filter by `tvmaze_show_id` and `lead_minutes`. The event includes the same
show, episode and timestamp fields as the airing event. Timings are elapsed
durations, so a one-day lead means 24 hours even on a clock-change weekend.
Each episode and timing fires once for a given timestamp. A rescheduled airing
can trigger a new reminder if the new deadline is still ahead. Reminders require
fresh verified schedules and exact timestamps. Missed reminders during downtime,
reload or a data outage are skipped.

TVmaze sometimes supplies an airstamp for a release with a blank airtime. TV
Show Monitor treats those releases as date-only for the schedule, airing events
and reminders. The existing per-show sensor still exposes the published TVmaze
fields. [TVmaze's airtime and release-time policy](https://www.tvmaze.com/faq/15/episodes)

## Assist and automation queries

In the settings for a conversation agent that supports Home Assistant LLM APIs,
select **TV Show Monitor** under **Control Home Assistant**. Expose the per-show
sensors you want the agent to read under **Settings → Voice assistants → Expose**.
The tool reads the cache and follows the agent's entity exposure and user
permissions. Extended OpenAI Conversation can use the tool when the installed
version supports selecting native Home Assistant APIs.

Try “What airs tonight?”, “What episodes are coming in the next 14 days?” or
“When is the next episode of Severance?” Tonight covers 18:00 to midnight in Home
Assistant's timezone and includes only episodes with exact times. Today covers
the whole local date. Recent episodes and recently ended shows use up to seven
local dates. Results distinguish exact and date-only schedules and report cache
coverage.

The same query is available as the response action
`tv_show_monitor.query_schedule` in automations, scripts and **Developer tools →
Actions**. It uses the caller's entity read permissions.

```yaml
action: tv_show_monitor.query_schedule
data:
  period: upcoming
  days: 14
  limit: 10
response_variable: schedule
```

In subsequent steps, `schedule.results` contains the rows and
`schedule.coverage` counts followed shows by freshness.

## Polling and error preservation

The default interval is 24 hours. The options flow accepts 24-hour steps from 24
to 744 hours (for example 24, 48, 72, or 168). Standard Home Assistant entity
updates request a coordinated refresh.

Shows are fetched independently with a small concurrency limit to avoid request
bursts while preventing one slow request from serialising the entire refresh.
Each due show uses two paced TVmaze requests. Show information supplies the
existing previous and next episode links. The per-show episode list includes
specials. TVmaze provides no per-show date filter, so the integration discards
older history after parsing. Both endpoints use TVmaze's one-hour cache.
Transient timeouts, rate limits, connection failures, and common server-side
failures are retried once. A failed list or a list that disagrees with the
embedded episodes leaves the expanded schedule cached and marks it stale.

Shows reported by TVmaze as `Ended` with no future episode are normally skipped once
a successful ended-state result has been stored. They are rechecked every 30 days so
a later TVmaze correction or revival can still be detected automatically. An ended
show that still has a future episode continues to use the normal configured polling
cadence.

A successful response with no future episode replaces any old next episode with the
appropriate lifecycle-aware state. A failed API request or invalid response retains
the last successful sensor value and its episode attributes, while recording failure
diagnostics. Last-good state is stored by Home Assistant and survives restarts.

## TVmaze attribution

Schedule, programme data and artwork are provided by [TVmaze](https://www.tvmaze.com/).
TV Show Monitor is not affiliated with or endorsed by TVmaze.

## Known limitations

- TVmaze only reports publicly scheduled future episodes.
- TVmaze uses `Ended` for shows that have finished; the integration does not infer a
  separate cancelled state when TVmaze does not provide one.
- Show artwork is only available when TVmaze supplies an image for that show.
- `days_until` is based on TVmaze's published air date rather than the viewer's
  personal streaming availability.
- Polling intervals use whole 24-hour steps and cannot be shorter than one day.

## Troubleshooting

- If the wrong show is matched, open **Configure → Change TVmaze match** and choose
  the correct search result.
- If a running sensor says `No next episode scheduled`, TVmaze currently has no
  scheduled next episode for it.
- If `last_attempt_successful` is false, check Home Assistant logs and wait for the
  next poll; the previous good value remains in place.
- If a new sensor is unavailable, its first fetch failed and no persisted value
  exists yet. Use **Update entity** after connectivity returns.

## Removal

Remove TV Show Monitor from **Settings → Devices & services**. Then uninstall it
through HACS (or delete `custom_components/tv_show_monitor` manually) and restart
Home Assistant. Removing individual shows from either the viewer or Configure also
removes their obsolete entity, device, repair issue and persisted cache entry during
the integration reload.

## Releasing

Repository releases are created from **Actions → Release → Run workflow**. Enter the
new `X.Y.Z` version once. The workflow verifies that the committed version still
matches the latest published release, synchronises the Home Assistant manifest,
`const.VERSION`, and `pyproject.toml`, commits that version bump to `main`, then
creates the matching `vX.Y.Z` GitHub release with generated notes. Normal development
should not pre-bump those version files; CI checks that all three remain aligned.

## Licence

[MIT](LICENSE)
