# TV Show Monitor

Follow a show once and use its [TVmaze](https://www.tvmaze.com/) schedule
in the [viewer](#tv-show-monitor-viewer), [dashboard card](#lovelace-dashboard-card),
[optional calendars](#episode-calendars), [automations](#visual-automations)
and [Assist](#assist-and-automation-queries). TV Show Monitor creates a device
and a next-episode sensor for each show, plus shared schedule sensors.
It runs in Home Assistant and uses one local cache for all of these views.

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

In **Settings → Devices & services → Add integration**, search for
**TV Show Monitor**. Enter one title per line, up to 50 nonblank lines.

- For one title, a single result or one clear exact match is selected
  automatically. Choose an edition if there are several plausible matches.
- For a list, follow the search progress and **Review your shows** before
  saving. Repeat a title on two lines to follow different editions. Each
  TVmaze ID can appear only once.
- Choose a line to change its title, pick a different edition or omit it.
  Leave the line selector empty to visit the next warning. **Retry interrupted
  searches** keeps your completed choices if TVmaze was unavailable.
- When every line is checked, leave the selector empty and submit to save
  the whole list. Closing setup discards the draft.

Open **Configure** to manage the list, polling interval, reminder times and
calendars. You can remove the last show. At 50 shows, remove one before
adding another. Routine checks use the saved TVmaze IDs.

### Changing a match

Compare the premiere year, channel, country and TVmaze ID in **Change
TVmaze match**. Older entries may have only the title and ID. Keeping the same
ID keeps the device. Confirming a **different ID** removes the old sensor,
device and any selected episode calendar. Check the references shown before
confirming. Home Assistant may be unable to find every reference.

After replacement, reselect the new device under **Shows** in filtered
automations, update entity references, card `show_ids` and blueprint filters,
and opt in again to any calendar you want to share. TV Show Monitor leaves
your automations and dashboards untouched.

## TV Show Monitor viewer

Open **TV Show Monitor** at `/tv-show-monitor` in your Home Assistant to see today's
episodes, the next seven local calendar dates, and your followed-show count.
The overview groups episodes into **Today**, **Upcoming**, and **Recently
aired**. It also distinguishes shows awaiting a schedule, in development,
with an undetermined status, or ended. Use the show-name search or the
**Next 7 days** and **Not scheduled** filters. The latter shows series with
no upcoming episode. A date-only episode stays upcoming through its local
date. An exact airing moves out of the upcoming list at its start, while
the **Today** total still includes it.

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

Details show the **next advance reminder event** or why one cannot be
scheduled. An event may require another successful check before its lead
time. To receive a notification, [create an automation](#advance-reminders)
and choose a destination. A verified schedule can still be a partial list.
Withdrawn dates are labelled unconfirmed in details.

Administrators can use **Manage shows** to search, add, remove or change a
match. Already followed editions are disabled in Add. If a search fails,
retry beside the search field. Editing a title clears its old results.
Press Escape to close the dialog and return to the viewer. The current
filter stays in place through edits. Other users have read-only access
to the shows whose sensors they can read.

On small screens, use the menu button beside the title to open Home
Assistant's sidebar. The viewer, card and card editor use Home Assistant's
language and clock preferences. Labels are available in English, German
and Arabic, with English as the fallback.

The panel is **hidden from the sidebar by default**. You can choose to
show it in your sidebar.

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
In YAML, omit `show_ids` or use `[]` for this behavior. Otherwise supply
a list of up to 50 positive TVmaze IDs, such as `show_ids: [216]`.
A malformed list raises a configuration error. A valid selection is
retained even if those shows become unavailable.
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

## Episode calendars

In **Configure → Episode calendars**, select which shows to publish.
Calendars start off. Each selected show gets its own read-only calendar.
**Calendar access is separate from sensor access.** Anyone who can read
the calendar can see its episodes, so check permissions and dashboard
sharing. Clear the selection to disable calendars.

The calendar uses the cached episode list. Browsing a date range makes no
TVmaze requests. Simultaneous episodes have separate entries. Timed entries
use the reported runtime where available, with a one-hour display fallback.
A date without a confirmed time becomes an all-day entry on the published
date. Check the event description for the TVmaze ID, freshness, last
verification when available and any partial-list warning. Dates beyond
the cache may have no entries.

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

Read the published state in a template.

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
  next-airing timestamp. Same-time ties use the lowest TVmaze show ID,
  then the lowest episode ID.
- A show awaits a schedule if TVmaze lists it as running and its list is fresh,
  verified and contains no upcoming date. Counts include cached dates after
  a failed refresh and can be partial. Check the outdated count or diagnostics
  for coverage. A count is unknown if shows exist and none has usable data.

The existing per-show sensor still reports the TVmaze next episode and its
published date. The expanded schedule uses the absolute timestamp to calculate
Home Assistant-local dates when available. It keeps up to 128 upcoming and
64 recent episodes per show, including specials, outside Recorder attributes.
The expanded cache advances locally at airtime and midnight. The per-show
sensor gets its next pointer from the next successful TVmaze refresh.

## Attributes

The available attributes depend on the show's schedule.

- TVmaze ID, `show_label` with edition details, show name and status
- Ended date, current network or web channel, regular broadcast days and time
- Next episode ID, title, season, number and `S02E04`-style code
- Published date and time, raw ISO stamp, `next_airing`, `airtime_confirmed`, runtime and URL
- `days_until` from Home Assistant's local date
- Previous episode ID, title, season, number, code, date and time
- Show URL, polling interval and refresh diagnostics

TVmaze sometimes supplies a placeholder timestamp with blank airtime.
The raw per-show fields preserve that value. Check `airtime_confirmed`
before displaying a time. This flag describes the timestamp. Check freshness
separately before relying on cached data.

```jinja2
{% set sensor = 'sensor.severance_next_episode' %}
{% if state_attr(sensor, 'airtime_confirmed') %}
  {{ as_local(as_datetime(state_attr(sensor, 'next_airing'))) }}
{% else %}
  {{ states(sensor) }}
{% endif %}
```

For an ended show with no next episode, the previous episode is also exposed through
`final_episode_*` attributes so dashboards and automations can identify the final
known episode directly.

A valid no-episode result includes `next_episode_found: false`. Every result reports
the latest attempt and whether it succeeded. A failed attempt also exposes a short,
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
published date and time, and `air_stamp`. New schedules provide `episode_count`,
an `episode_preview` of up to three entries and the complete grouped `episodes` list to live
automations. Recorder omits `episodes` to keep history small. The show,
count and preview are available in recorded state. Status changes provide
`old_status` and `new_status`.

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

Both episode events include these fields.

- `tvmaze_show_id` and `show_name`
- episode ID, name, season, number and episode code
- air date, air time and air stamp
- runtime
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

Use the `change_type` field to distinguish these updates.

- `scheduled` — a show with no known next episode gains one
- `schedule_cleared` — a future scheduled next episode disappears
- `next_episode_changed` — TVmaze replaces the future next episode with a different one
- `rescheduled` — the published date or actual instant changes for the same episode.

Different offsets for the same instant identify one airing and share delivery markers.
Ordinary episode progression, including date-only releases confirmed by the
previous episode, does not count as a correction.

Schedule-change event data includes `tvmaze_show_id`, `show_name`, old/new episode
IDs, old/new air dates and old/new air stamps.

This automation queues episode notifications for the day.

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
mode: queued
max: 250
```

## Optional notification automation blueprints

Choose one of three blueprints and import its GitHub URL in **Settings →
Automations & scenes → Blueprints → Import blueprint**. Use the main branch
after release. HACS installs the integration separately.

| Blueprint | When it notifies |
| --- | --- |
| [Episode notification](blueprints/automation/tv_show_monitor_episode_notification.yaml) | A new episode is due today or starts airing at a confirmed time. |
| [Schedule and status alerts](blueprints/automation/tv_show_monitor_schedule_alerts.yaml) | A future schedule or show status changes. |
| [Advance reminder](blueprints/automation/tv_show_monitor_advance_reminder.yaml) | A selected lead time arrives. Enable [advance reminders](#advance-reminders) first. |

Create an automation from the imported blueprint and select a `notify`
entity. Use the optional numeric TVmaze ID to distinguish editions. Zero
allows any ID. If you also specify an exact name, both filters must match.
For legacy `notify.*` actions without a notify entity, adapt the event
example above.

Each blueprint queues up to **250 runs** by default, including the active
run. Set **Maximum queued runs** from 1 to 6,400 for the largest burst you expect.
When the queue fills, Home Assistant logs a warning and discards new runs.
Airing notices include the local scheduled start so you can recognise a
catch-up after downtime.

### Advance reminders

1. In **Settings → Devices & services → TV Show Monitor → Configure → Advance
   reminders**, select one or more timings from 5 minutes to 1 week.
2. Create an automation from the advance reminder blueprint. Choose a
   destination and a timing enabled in the integration. The other two
   blueprints work without advance reminders.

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
`schedule.coverage` counts followed shows by freshness. Next and upcoming
queries skip withdrawn episodes. An otherwise eligible date-only row can be
the next answer, while the timestamp sensor always needs an exact time.

## Polling and error preservation

The default is 24 hours. **Configure → Polling interval** accepts whole
24-hour steps up to 744 hours. Each show keeps its own deadline. Editing the
library fetches added and overdue shows without postponing an unchanged
show's next check. **Refresh schedule** requests a coordinated refresh,
including ended shows.

An ended series with a successful check and no future episodes or specials
is rechecked after 30 days, independently of the active series' interval.
A schedule becomes outdated an hour after its normal verification window
expires. A failed check or contradictory data can make it stale earlier.
Turning off automatic polling still allows freshness to expire locally.

A due show normally needs two TVmaze requests, one for show information and
one for the episode list including specials. TV Show Monitor spaces request
starts at least half a second apart across setup, viewer searches, refreshes
and retries. Rate-limit pauses apply to other callers too. Temporary timeouts,
connection problems, rate limits and common server errors get one retry.

A failed episode list leaves the last usable list in place with a warning.
A conflicting next episode can still be inspected in details, but no longer
drives a next-episode answer or notification.

A successful response with no future episode replaces any old next episode with the
appropriate lifecycle-aware state. A failed API request or invalid response retains
the last successful sensor value and its episode attributes, while recording failure
diagnostics. Home Assistant stores last-good data and delivery markers locally.
Simultaneous episodes share storage writes and each still fires its own event.

## TVmaze attribution

Schedule, programme data and artwork are provided by [TVmaze](https://www.tvmaze.com/).
TV Show Monitor is not affiliated with or endorsed by TVmaze.

## Known limitations

- TVmaze only reports publicly scheduled future episodes.
- TVmaze uses `Ended` for shows that have finished. The integration does not infer a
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
  next poll. The previous good value remains in place.
- If a new sensor is unavailable, its first fetch failed and no persisted value
  exists yet. Use **Update entity** after connectivity returns.
- If the viewer or card loses its subscription, use **Retry** or wait for
  automatic reconnection. Reload the page after installing a new version.

### Why did I miss an alert?

1. Open the show in the viewer. Check the edition, displayed time, freshness
   and next event. A date-only row cannot trigger an exact airing or reminder.
   The **Episode today** event can still fire.
2. For advance notices, enable the same lead in **Configure** and in the
   automation. Check for an outdated schedule, list error or downtime at the
   deadline. Refreshing later does not replay a missed reminder.
3. Check the automation trace, enabled state, notify entity and filter.
   After a rematch, verify the **Shows** device, TVmaze ID and entity
   references. Check the logs for a full queue during a large release.
4. For missing results in Assist, check sensor exposure and read permissions.
   Assist exposure does not enable or disable automation events.

### Storage warnings

Download integration diagnostics and check `storage.status`, `writes_enabled`,
`current_snapshot_saved`, `last_successful_load` and `last_successful_save`.
The viewer can continue using in-memory results during a storage failure.
Unsaved delivery markers can cause repeat alerts after a restart.

A `write_failed` warning clears after a successful save. For `read_failed`
or `invalid_cache`, writes and pruning are suspended to protect the file.
Back up Home Assistant, check storage space and permissions, restore the
cache from a known good backup if necessary and reload the integration.
Check **Settings → System → Repairs** and diagnostics again.

## Removal

Remove TV Show Monitor from **Settings → Devices & services**. Then uninstall it
through HACS (or delete `custom_components/tv_show_monitor` manually) and restart
Home Assistant. Removing a show in the viewer or Configure removes its
obsolete sensor, device, selected calendar and show-specific repair issue.
Its saved schedule is pruned when the cache is writable.

## Development and validation

Use Python 3.14 and Node.js 24. Install test dependencies in a clean virtual
environment. The minimum Core and newer Core tracks need separate environments.

```sh
python -m pip install -r requirements_test.txt
python -m pip check
python scripts/set_release_version.py --check
ruff format --check .
ruff check .
mypy custom_components/tv_show_monitor
python -m pytest --cov=custom_components.tv_show_monitor
npm ci
npx playwright install chromium
npm test
```

Repeat the Python install, dependency check, type check and tests with
`requirements_test_october.txt` for the second Core track. The Bluetooth
pins match the respective Core and test fixtures. They apply only to tests.
Release tests use a disposable Git remote and simulated GitHub responses.

## Releasing

1. Merge changes without bumping the version. Wait for **Validate** to pass
   on the exact `main` push. A pull request check alone does not qualify.
2. In **Actions → Release → Run workflow**, select `main`, enter the new
   `X.Y.Z` and leave **Resume** off. The workflow checks the latest release,
   updates the manifest, `const.VERSION` and `pyproject.toml`, then pushes the
   bump and creates the matching tag and GitHub release.
3. If interrupted before the bump reached `main`, run normally again.
   If the bump is already at the tip of `main`, run the **same version** with
   **Resume** enabled. This verifies the parent validation, expected commit,
   metadata-only changes and any existing tag before completing missing steps.
   An already published matching release needs no changes.

If the branch moved, the tag points elsewhere or a draft or prerelease
exists, inspect the history and release in GitHub before proceeding.
The workflow never force-pushes or moves a tag.

## Licence

[MIT](LICENSE)
