# Sakura Reports web viewer (issue #41)

A read-only, server-rendered viewer for published reports. **Stages 3 to 5:
the skeleton, local accounts, and local sign-in with server-side sessions.**
It is not installed by `install.sh` and not started by anything; stage 11
adds the service and the HTTPS proxy. Keycloak sign-in (OIDC) is stage 6.

## Fail-closed rules

The viewer refuses to start, with exit status 2 and a one-line reason, when any
of these holds:

- the configuration file is missing, not TOML, a link, writable by group or
  others, or has an unknown key, or any value has the wrong type (every TOML
  type is tested for every setting; none crashes the start);
- `auth.methods` is missing or empty, or names a method that is not implemented
  (`oidc` until stage 6). There is no anonymous mode;
- the account database in `data_dir` cannot be opened safely (see "Local
  accounts");
- a `[sessions]`, `[proxy]` or `auth.max_concurrent_hashes` value is out of
  range;
- `listen.host` is not a loopback address. Only the HTTPS proxy (stage 11)
  publishes the viewer;
- `public_url` is not `https://` plus a host from `allowed_hosts` and an
  optional port, without a path;
- `allowed_hosts` is empty, holds a wildcard anywhere, or holds anything but
  lower-case DNS names and IPv4 addresses (no ports, IPv6, trailing dots or
  duplicates);
- `publication_owner` or `publication_group` does not exist or is `root`;
- `data_dir` is not a normalised absolute path, or it and `publication_dir`
  are the same directory or one is inside the other;
- the viewer runs as root, as the publishing account, or outside the
  publication group;
- the publication directory or one of its parents fails the checks below.

Any other failure during start is a refusal too; only the exception type is
printed.

Configuration example:

```toml
publication_dir = "/var/lib/sakura/published"
publication_owner = "sakura"            # the account that publishes (controller)
publication_group = "sakura-reports"    # the group the viewer reads through
data_dir = "/var/lib/sakura-reports"     # the viewer's own data (accounts), mode 0700
allowed_hosts = ["reports.example.edu"]
public_url = "https://reports.example.edu"  # exact origin: scheme, host, port

[listen]
host = "127.0.0.1"
port = 8470

[auth]
methods = ["local"]
max_concurrent_hashes = 2               # Argon2id checks at once (64 MiB each)

[sessions]
idle_minutes = 30                       # 5 to 240
max_hours = 12                          # 1 to 24, counted from sign-in

[proxy]
trusted = ["127.0.0.1"]                 # peers whose X-Forwarded-For is used

[security]
hsts = true
```

`create_app` also refuses to build an application without an authenticator.
An authenticator that fails is treated as a signed-out visitor.

## What it serves

| Path | Response |
|---|---|
| `/reports/<id>` | Signed out: 303 to `/login?next=...`. Signed in: the full report page (stage 8). Malformed or unknown ID: 404. Removed by retention: 410. File failed validation: 500 "Report cannot be shown". Publication directory failed its checks: 503 "Reports unavailable". |
| `/reports` | Signed out: 303 to sign-in. Signed in: the report list (stage 7): search `q`, `status`, `severity`, `type`, `order` (`newest`, `oldest`, `severity`) and `page`, 25 per page. Unknown or malformed values fall back to the defaults. Publication directory failed its checks: 503 with the list's error state. |
| any page | Account database unusable: 503 "Sign-in unavailable", nothing else is served. |
| `/login` | GET: the sign-in page (DESIGN.md section 6); a signed-in visitor goes straight to `next`. POST: local sign-in. `next` keeps only `/reports` or `/reports/<valid id>`. |
| `/logout` | POST only, with the session's form token: ends the session on the server and clears the cookie. |
| `/static/...` | Local CSS, IBM Plex fonts and the reviewed ECharts bundle, with their licences. No CDN. |
| `/healthz` | `ok`, for the service manager. |

No route returns report JSON: the OpenAPI schema and the docs pages are off.
Every response the application produces, including errors, routing errors
(404, 405, redirects), host rejections (400) and static files, carries a strict CSP
(`default-src 'none'`, same-origin `script-src` and `style-src`, no inline code,
`frame-ancestors 'none'`), `nosniff`, `X-Frame-Options: DENY`,
`Referrer-Policy: no-referrer`, a closed `Permissions-Policy` and the
cross-origin isolation headers. Pages are `Cache-Control: no-store`. HSTS is
sent only with `security.hsts = true`. The `Server` header is removed. Templates
are autoescaped, with `StrictUndefined`. Chart data (stage 8) is embedded as
`<script type="application/json">` by `json_script`, which escapes `<`, `>`,
`&`, U+2028 and U+2029.

Errors and logs: an exception that escapes a route becomes a fixed 500 page
with the same headers, produced by the outermost middleware. Only the
exception's type is logged, never its message or traceback, because either
could quote report data. Store entries name the report ID and a fixed reason.
Configuration errors quote no values, and the TOML decoder's message is
replaced by the line number. Uvicorn runs with `log_level = "warning"` and no
access log. Responses Uvicorn itself produces for malformed HTTP never reach
the application; the HTTPS proxy (stage 11) adds the headers there.

## Reading published reports

The ID is validated (`YYYYMMDDTHHMMSS-<12 hex>`) before any path is built.

The directory is checked at start and again on every request:

- reached through a path without links, and the same directory (device and
  inode) as at start, so a replaced directory is noticed;
- owned by `publication_owner`, group `publication_group`, readable and
  searchable by the group, with no group write and no access for others
  (`0750` or `2750`, as publication creates it);
- every parent owned by root or the publishing account and not writable by
  group or others, unless sticky;
- not writable by the viewer account, which must not own it or run as root.

Files are opened relative to the directory, without following links, and
must be:

- regular files with one link, owned by the publishing account and the
  publication group, with publication's mode `0640`, at most 16 MiB;
- unchanged while read (inode, size, times, links), with the name still
  pointing to the same file afterwards. A file that changes is read again, up
  to three times;
- UTF-8 JSON with no duplicate keys and no NaN or Infinity;
- `withheld` with exactly the seven keys of publication format 1 (`events`,
  `metrics`, `notes`, `findings_metric`, `titles`, `recommendations`,
  `policies`), each an integer from 0 to 10^9.

Then the file is projected again with
`sakura_report_publish.project(..., published=True)` and must come out
unchanged. Published mode accepts the markers publication writes for withheld
metrics (`suspected_secret`, `invalid`, `contract` and `unregistered`
operations events, and `invalid` or `unregistered` Before/After records), so
correctly censored reports stay readable. A marker must have publication's
exact shape and a reason consistent with the registry. The withheld counts
found again may not exceed those in the file. Publication itself never passes
`published=True`, so a producer cannot pass a marker off as withheld data.
Anything publication would refuse or withhold, such as an extra key, an
unregistered metric or a secret-like text, makes the file invalid.

Publication links a complete temporary file to the final name and then
removes the temporary name, so the file briefly has two links. The viewer
waits up to one second for that window to close. A second link that stays is
refused.

Trust boundary: a value that publication itself allows, written by the
publishing (controller) account, cannot be told apart from a genuine one. Only
that account can write to the directory, and the viewer refuses to run if it
can write there itself.

Retention (stage 11) will replace a removed report by an empty
`<id>.removed` marker; the viewer answers 410 for it.

## Report list (stage 7)

`/reports` is rendered on the server by `templates/reports.html` from
`listing.py`. It keeps the approved prototype's layout and classes
(`design/sakura-reports/prototype`, screens 03, 04 and 13).

The index:

- is built in memory from the publication directory, through `ReportStore`
  only: the directory checks of the previous section, then `ReportStore.get`
  for each `<id>.json`, which re-validates the file. The list opens no file
  itself and reads nothing else on the controller;
- keeps per report only what the list shows and searches: title, kind,
  finish time, target, the number of hosts and checks, the host and check
  names (for search only), the stored run status and the saved assessment's
  severity counts. No measurement value, output or path;
- is built in a background thread at start. Until it is ready the page shows
  "Loading reports" and reloads itself every 2 seconds;
- is refreshed by a request when older than 5 seconds. A file is validated
  again only when its inode, size, modification or change time changed, so a
  refresh costs one `stat` per report. Requests do not wait for a refresh
  another request is running;
- fails closed: the directory checks run on every request, also when the
  cached list is fresh, and when they fail the page answers 503 with the
  error state, never an older list. The request that takes the refresh lock
  holds it until the refresh ends (no gap between the check and the
  refresh); other requests use the previous list meanwhile. More than 100,000 report files are
  refused the same way;
- counts files that fail validation and says so above the list ("N published
  reports could not be read"); the service log names each one. When every
  file failed, the page says so ("No published report could be read")
  instead of "No reports published yet".
- types: the built-in profiles named by the view model (kept equal to the
  controller's profile registry by a test), "Custom profile" for any other
  profile, then single check, maintenance and legacy. The profile ID and
  title are searchable. Files removed
  by retention (`.removed`) and any other file are not listed.

Measured locally with 3000 reports: first build 2.5 s (in the background),
refresh 7 ms, filter, sort and page 0.6 ms.

The page:

- newest first by default; also oldest first, and highest finding first
  (newest first within a level);
- status (the stored run status) and highest finding (the saved assessment)
  are separate columns; a report never shows one in place of the other;
- markers: "Historical format" for reports saved before report format 2
  (they have no saved assessment, so the highest finding reads "Not
  assessed"), and "Partial" when a planned check did not run or a host failed
  or was unreachable. A legend under the table explains the markers shown;
- times in Europe/Warsaw (`sakura_reports_view.when`);
- empty list, no match, loading, damaged files and unreadable directory each
  have their own message.

Themes: light, dark and automatic. With no choice saved, `tokens.css`
follows `prefers-color-scheme`. The toggle in the top bar cycles automatic,
light and dark and keeps the choice in this browser's `localStorage` only
(`sakura-theme`). The dark tokens appear twice in `tokens.css` (chosen, and
system); a test keeps the two blocks identical.

JavaScript (`static/js/theme.js`, `static/js/app.js`, same origin, no inline
code, no network calls) only adds: the theme toggle, applying a select at
once, and opening a report by clicking anywhere on its row. Without it the
theme follows the system, the toggle is hidden, "Search" submits the whole
form and every row has a real link.

Tests:

- `tests_web/test_listing.py`: order, paging, filters, search, Warsaw time,
  markers, bad parameters, escaping of hostile titles and queries, the index
  fields, the store as the only reader, cache reuse, concurrent requests,
  loading, damaged, removed and unreadable states, theme tokens, and 3000
  reports (page under 0.5 s).
- `tests_web/browser/` (Node, Playwright 1.66.0, axe-core 4.14.1, pinned in
  `package-lock.json`, test-only): axe-core (WCAG 2.2 AA and best practice)
  in both themes at 1440, 768, 390 and 320 px with no horizontal overflow, the
  theme toggle, use without JavaScript, keyboard order and focus, CSP and
  headers, 3000 reports, and the computed styles of 17 components compared
  with the approved prototype in both themes. Run with
  `SAKURA_PYTHON=<viewer venv python> npm test` after `npm ci`; CI job
  `browser`.
- `python -m tests_web.preview` starts a development preview with test data
  on 127.0.0.1 (see the module's help; `--scale` adds the two 40-host
  reports). It is not for a server.

## Report view (stage 8)

`/reports/<id>` is rendered on the server by `templates/report.html` and
`templates/_report.html` from the view model (`sakura_reports_view.build`)
and `renderers.prepare`. The whole report is in the HTML: every finding,
measured value, chart data table, host and run. JavaScript is not needed to
read any of it; stage 9 adds the interactive charts and filters.

Sections, in the prototype's order, each reachable from the sticky section
links:

- header: kind, title, stored playbook or profile, finish time, duration,
  target, scope and the full report ID; banners for "Not assessed" (saved
  before automatic assessment) and for data withheld at publication;
- verdict band: findings and the highest severity with a severity bar, the
  stored run status, coverage with its bar and counts, hosts and failures;
- Requires attention: finding groups, most severe first, each with its
  recommendation and a table of affected hosts that links to the measurement;
  low and informational groups listed apart. Unassessed reports say no
  findings are shown or inferred; a clean report says so;
- Visual summary: chart groups (`<details>`), statistics tiles and each
  declared chart drawn as static SVG bars (bar, bullet, histogram, stacked,
  timeline) with its data table one click away; other chart types show the
  table. Hosts missing from a chart are named;
- a chart of category values (a status, a yes or no, a text field; types
  `state` and `stacked`) is drawn as one bar per value: how many hosts (or
  mounts, endpoints) hold it, "3 of 5 hosts", in the declared order and
  without colour, because no value is ranked as better;
- Results by check: grouped by area; checks with a high or critical finding,
  an error or a missing measurement open, the others closed with their
  counts in the header. The Before/After block for maintenance with
  application checks: status before and after, change, and the values
  measured in both phases under the same contract version;
- Hosts: the check and host matrix, every cell a link to its measurement
  (or to each run when a check ran more than once), with a legend;
- Coverage: profile and plan, skipped host and check pairs by reason, checks
  not run;
- Execution: times, report format, rules and contract versions, the
  timeline, runs and exit codes, and the Ansible recap per host.

Per-check output (`renderers.py`):

- one generic renderer for every registered playbook: labels, units and
  field order from the registry; up to four fields become columns, more go
  into one key and value list per host. An unregistered playbook shows only
  its execution state ("This check is not registered for display");
- dedicated renderers, registered by playbook file name, for checks whose
  meaning is not a set of independent fields: extended and legacy
  diagnostics (gauges against the declared thresholds), systemd, mounts and
  configuration integrity, SSH, listening ports, Wazuh agent, TLS
  certificates, application diagnostics, Docker, backup verification, the
  updates audit (overlapping categories never summed) and maintenance
  (package delta against the plan, reboot, services, failed units). They
  receive the same allow-listed data as the generic renderer. A value a
  dedicated renderer does not place is still shown, under "Other recorded
  values" with its registered label, so a field added to the registry later
  appears without a template change;
- hosts without a measurement are listed with the reason (not run,
  unreachable, host failed, withheld, ambiguous, none recorded), never
  dropped; not applicable and skipped hosts are named;
- with more than 12 hosts, hosts with an OK result, no finding and no
  flagged value fold behind "Show N more hosts with an OK result". Links to
  a folded host still land: the browser opens the `<details>` on fragment
  navigation, and `app.js` does the same on a hash change.

Bars and gauges are SVG `<rect>` elements sized by attributes, because the
CSP allows no inline style. Templates never name a playbook; a test keeps it
that way. Geometry rules:

- zero draws nothing; any other value is at least 0.6 of 100 units wide, so
  a small share never disappears; a missing value is never drawn as zero;
- stacked segments always fit their row: a segment raised to the minimum
  takes its width from the others, and a short row is never scaled into
  nothing however large the longest row is;
- a value beyond the axis (above 100 %, below zero) is drawn to the end of
  the axis, and the exact value is printed next to it;
- the execution timeline places only runs with a parseable start and
  finish, the finish not before the start; others are named under it. Each
  row's label, position and duration come from that run, never matched up
  by position with another list.

Values in words:

- swap: "No swap configured" only when the recorded total is zero; no
  recorded total, or a total without a recorded use, is "Not recorded";
- listening sockets: "All interfaces" (`0.0.0.0`, `::`, `*`), "Specific
  address" (one address, IPv6 zone suffixes included) or "Loopback only"
  (`127.0.0.0/8`, `::1`, IPv4-mapped loopback, `localhost`); an address the
  viewer cannot read is "Not classified". Each socket is counted once.

"Other recorded values" lists what is not on the page for the host, not what
a dedicated renderer read: a value counts as shown when its text appears as
a whole in the cells or blocks rendered for that host ("0" is not found in
"10 GiB"), or when the renderer says it shows the value in another form
(listeners split into columns, container states, an expired certificate in
words, the SSH scope in the caption, no swap configured).

On a phone, wide tables keep every column and scroll sideways: the host
column stays in view, the caption wraps to the screen, an edge shade shows
that more columns are there, and a line above a table of five or more
columns says how many there are. Short host names never break; long ones
wrap.

Tests:

- `tests_web/test_report_view.py`: all 37 fixtures and both 40-host reports
  through publication, the store and HTTP: every section, every in-page link
  has a target, unique IDs, every finding, measured value, figure data table,
  host and run present in the HTML, only the static scripts (the chart
  scripts only on pages with charts), JSON data blocks that parse and hold
  no `<`, `>` or `&`, and no inline style or event handler; dedicated renderers; scale folding and
  timing; legacy and partial reports; Before/After and package delta;
  hostile strings in every field, checked with an HTML parser; a synthetic
  playbook added only through a registry overlay (declared labels, units,
  statistics, charts including category charts, policy title and findings,
  with and without a `display` block, and unregistered). Every measured
  value must appear in its own check block. Geometry (zero, tiny, extreme
  and out-of-axis values), category charts, swap states, bind address
  classes, timelines with incomplete or inconsistent times, and "Other
  recorded values" for values read but not shown have their own tests.
- `tests_web/browser/report.test.mjs`: all 39 reports load without console
  problems or foreign requests and without dangling links; axe-core in both
  themes at 1440, 768, 390 and 320 px with every group open and no
  horizontal overflow; use without JavaScript (data tables, disclosures,
  fragment links into closed and folded groups); hash changes with
  JavaScript; keyboard order and visible focus; CSP and headers; the
  computed styles of 26 report components compared with the approved
  prototype in both themes; on a 390 px phone in both themes, every wide
  table keeps the host column in view while scrolled, its caption fits the
  screen, it has an edge shade and a column hint, and axe-core passes.

## Interactive charts and report tools (stage 9)

JavaScript only adds to the report page; with it off, the stage 8 page is
unchanged: static bars, every data table, every finding and value.

What it adds:

- **Charts.** Apache ECharts 6.1.0, vendored as
  `static/vendor/echarts/echarts.sakura.min.js` (SVG renderer; bar, pie,
  scatter, heatmap and custom series; about 625 KB, cached for an hour, no
  CDN). It and `static/js/charts.js` load only on pages that have a chart.
  The static bars stay in the HTML and are hidden once the chart is drawn;
  the data table moves into a closed "Data table" disclosure under it.
- **Chart kinds.** Horizontal and vertical bars, bullet bars with the
  declared threshold bands, stacked bars, pie and donut, histogram,
  scatter, heatmap, Before/After (dumbbell) and the execution timeline.
  Threshold lines carry their value and are explained once under the chart.
- **Tooltips** give the exact value as the data table prints it, with its
  unit, and say what selecting the mark does.
- **Links.** Selecting a bar, cell, point or slice that belongs to one
  host's measurement opens it: closed groups and folded hosts open, the URL
  fragment changes, and the target is scrolled into view, focused and
  highlighted.
- **Keyboard.** Each chart is one tab stop (`role="img"`, its question and a
  text summary as the name). Arrow keys, Home and End read each value into a
  polite live region and show its tooltip; Enter opens the measurement;
  Escape clears.
- **Host filter** (Visual summary only): one chip per host held by a chart,
  behind "Choose hosts" when there are more than 12, and "All hosts". Charts
  are drawn again from the selected hosts' rows; their data tables hide the
  other hosts' rows when each row is one host. Counts (pie, per-check
  stacked bars, histograms, category bars) are counted again from the
  per-host facts in the spec, so overlapping categories are never summed. A
  chart not split by host says so and stays whole; one that the filter
  empties says so instead of drawing zero. One host always stays selected.
  Findings, Results, Hosts and Execution never change with it.
- **Finding filter:** severity chips and, with more than one host, a host
  select. A count line says how many groups are shown.
- **Expand all and Collapse all** for finding groups, chart groups and
  checks; hidden (filtered) items stay closed.
- **Copy ID** copies the full report ID with the Clipboard API; where that
  is not allowed, the ID is selected for copying by hand.
- **Touch:** a first tap on a mark shows its value; a second tap on the same
  mark opens the measurement.
- **Layout:** a chart left alone in the last row of a group spans the row
  (a pie or donut stays compact).
- **Threshold statistics** read in the direction of the stored policy: at
  or above the warning level, at or below it ("lower is worse", as for days
  to certificate expiry), or outside the warning range, with the warning
  level when all values share it.

Lifecycle and cost:

- a chart starts when its figure comes within 300 px of the viewport and
  its group is open (`IntersectionObserver`); closing the group disposes it
  and frees its DOM;
- `ResizeObserver` resizes each chart with its card; crossing the 720 px
  breakpoint draws it again with the phone layout;
- a theme change (the toggle or the system setting) draws every live chart
  again with the new CSS tokens; colours are read from the stylesheet, never
  written in the script;
- a builder that throws leaves the static figure in place for that chart
  only.

The spec (`sakura_reports_web/charts.py`). Each figure carries one
`<script type="application/json" data-chart-spec>` block, written by the view
model and checked by `charts.clean` before it reaches the page:

- a closed set of kinds, scopes and tones; finite numbers only; texts
  capped; link targets must be element IDs; at most 5000 items. A spec that
  fails the check is left out and the figure stays static;
- `charts.js` picks its builder by `kind`, never by playbook name, so a new
  playbook declared in the registry gets interactive charts with no
  JavaScript change (a test adds one and checks its specs);
- missing values are never numbers: rankings leave the host out of the
  drawing (the table still lists it), heatmap cells keep `null` with "No
  data", "Not recorded" or "No swap configured";
- no history is drawn: every chart shows this report only;
- the JSON is escaped (`<`, `>`, `&`, U+2028 and U+2029), so report text
  cannot end the block. Tooltip and live-region text is escaped or set as
  text, never parsed as HTML.

Tests:

- `tests_web/test_charts.py`: every figure of the 39 reports has a valid
  spec, every chart link has a target, numbers are finite, missing values
  stay missing, the updates split equals security plus other (held
  candidates never added), per-host facts add up to each count, timeline
  rows keep their own times, Before/After draws only recorded sides, the
  host filter lists every host a chart holds, tools are hidden without
  JavaScript; `charts.clean` refuses NaN, unknown tones and kinds,
  `javascript:` links and long text; hostile text cannot leave the data
  block; the scripts name no playbook and use no `innerHTML =`, `eval` or
  `new Function`; a registry-only playbook gets typed specs.
- `tests_web/browser/charts.test.mjs`: every chart of the 39 reports drawn
  in both themes with no CSP violation, script error or overflow; tooltip
  value and unit; click and Enter open the measurement; keyboard reading;
  theme change on drawn charts; host filter on charts and tables, 40
  repeated changes with no growth in drawn charts; an emptied chart; finding
  filter; Expand all and Collapse all, with disposal and ten open and close
  rounds; Copy ID; resizing from 1440 to 320 px; hostile text injected into
  every spec string; no JavaScript; axe-core in both themes at 1440 and
  390 px with charts drawn, a filter narrowed and a tooltip open; on the
  40-host report, lazy start, load time, longest task and heap growth over
  repeated use.

Engines, input and output covered by automated tests:

- Chromium (every test file), Firefox and WebKit (`engines.test.mjs`: every
  chart of seven reviewed reports in both themes, keyboard reading, links,
  host filter, the backup grid, theme change, phone width; touch on WebKit).
  CI installs both engines with their system libraries and fails if either
  cannot start (`SAKURA_ENGINES_REQUIRED=1`); elsewhere a missing engine is
  skipped and named in the output;
- forced colours (Chromium emulation): a drawn chart keeps its own surface
  with a system-colour border, selected chips carry a tick and a system
  colour edge, focus uses `Highlight`;
- browser zoom at 200 % and 400 % of a 1280 px window, and text enlarged to
  200 %: no overflow, no clipped title, tile or chip, every chart within its
  card;
- emulated touch: a first tap on a mark shows its value, a second tap on
  the same mark opens the measurement; tools are at least 44 px high;
- print: every closed group, check, folded host and data table opens for
  printing, filtered findings and rows come back, the drawn charts give way
  to the static figures and their tables, and the screen is restored
  afterwards. Every figure prints a table with named columns, so its values
  hold without colour. Without JavaScript, closed groups print where the
  browser supports `::details-content`.

**Mandatory acceptance checks before deployment.** This environment has no
physical phone and no screen reader, so these were not done and are not
claimed. They must be done, and their results recorded, before the viewer
is deployed:

1. NVDA with Firefox and JAWS with Chrome on Windows: chart names, the
   arrow-key reading in the live region, filters, Copy ID, Expand all.
2. VoiceOver with Safari on macOS and iOS; TalkBack with Chrome on Android.
3. A physical Android phone and iPhone: tap, second tap to open, scrolling
   wide charts and tables, filter chips, Choose hosts.
4. Windows High Contrast (real forced colours, not emulation).
5. A real printout or PDF from Chrome, Firefox and Safari.
6. Safari on macOS (Playwright's WebKit is close, but not Safari).

## Adding a playbook: the stage 9a acceptance test

A typical new playbook needs a registry entry (fields, patterns and an
optional `display` block), its threshold policies if any, the playbook file
and fixtures. It needs nothing in this module: no route, template,
stylesheet or script. `tests_web/test_acceptance.py` and
`tests_web/browser/acceptance.test.mjs` prove it with the test-only playbook
in `tests_web/acceptance/`.

    # the Python half; with Ansible on PATH it also re-runs the playbook
    PATH=<venv>/bin:$PATH <venv>/bin/python -m unittest -v tests_web.test_acceptance
    # re-record the runs after a deliberate change to the playbook
    <python with ansible-core> -m tests_web.acceptance.demo --record
    # the preview with the playbook's two reports
    <venv>/bin/python -m tests_web.preview --acceptance

In CI the `acceptance` job installs `ansible-core`, sets
`SAKURA_ACCEPTANCE_REQUIRED=1` (nothing may be skipped) and
`SAKURA_GUARD_BASE=origin/main`. The guard reads what the change adds.
Every added playbook must be registered, and no line added to `app.py`,
`charts.py`, `templates/` or `static/` may name it (file name, stem or page
anchor). Other front-end changes in the same change, and changes to
existing playbooks, are allowed and only listed. The integration part runs
the console's own path (`run_manual`, `Store.run_one`, `Store.save_report`)
in a temporary working directory.

## Links from report e-mail (stage 10)

With the controller's opt-in `report-link.json` (`docs/REPORTING-V2.md`,
RF-09), report e-mail carries `https://<viewer>/reports/<report_id>`. The
viewer needs no change for this:

- Without a session, `/reports/<id>` answers 303 to
  `/login?next=/reports/<id>`. It answers the same way for an ID that does
  not exist, so the link reveals nothing.
- Local sign-in and Keycloak (`/auth/oidc/start?next=...`, kept with the
  one-time `state`) both return to that report. `safe_next` accepts only
  `/reports` and `/reports/<valid id>`. A query string is dropped, and any
  other target falls back to `/reports`.

`tests_web/test_email_link.py` opens the controller's own links for every
reference report (current, historical, failed and partial) through both
sign-in methods. `test_keycloak_live.py` does the same against a real
Keycloak.

## Local accounts (stage 4)

Accounts live in `<data_dir>/accounts.sqlite3` and are managed only with the
`sakura-reports` command, run as the viewer's service account:

```
sudo -u sakura-reports sakura_reports_web/sakura-reports user add NAME
sudo -u sakura-reports sakura_reports_web/sakura-reports user list
sudo -u sakura-reports sakura_reports_web/sakura-reports user passwd NAME
sudo -u sakura-reports sakura_reports_web/sakura-reports user disable NAME
sudo -u sakura-reports sakura_reports_web/sakura-reports user enable NAME
sudo -u sakura-reports sakura_reports_web/sakura-reports user delete NAME [--yes]
sudo -u sakura-reports sakura_reports_web/sakura-reports user audit [--limit 50]
```

`--config PATH` selects another configuration. The wrapper runs
`python -m sakura_reports_web.cli` from the viewer environment
(`SAKURA_REPORTS_VENV`, default `/opt/sakura-reports/venv`). Stage 11 installs
it as `sakura-reports`. Exit status: 0 done, 1 refused, 2 usage,
configuration or storage problem.

- **No default accounts.** There is no self-registration and no
  administration page. Every account has one right: reading published
  reports. The schema has no role column.
- **Account names:** 1 to 64 lower-case letters, digits, `.`, `_` or `-`,
  starting with a letter.
- **Passwords** are asked for twice on the terminal, without echo. They are
  never accepted as arguments, from a pipe or from the environment. An
  argument that looks like a password option is refused without being
  repeated, and usage errors never echo the command line. Without a terminal
  that can hide input, the command refuses.
- **Password policy** (NIST SP 800-63B; minimum length set by the owner):
  - 8 to 1024 printable characters after NFC normalisation; spaces and any
    script are allowed, so pass phrases and Unicode work;
  - not the account name and not the same few characters repeated;
  - not built only from entries of the local list
    `sakura_reports_web/common-passwords.txt`, parts of the account name and
    runs of digits, compared after NFKC normalisation, case folding and
    removal of spaces and punctuation. So `Password2024!`,
    `qwerty qwerty`, `Sakura-Reports-2026` and digits-only passwords are
    refused. The list is written for this project (no third-party list is
    copied) and needs no network;
  - no composition rules (character classes) and no periodic change.
- **Argon2id** (argon2-cffi): 64 MiB, 3 passes, parallelism 4, 16-byte salt,
  32-byte hash (RFC 9106, second recommended setting). Only the PHC string is
  stored.
- **Storage.** `data_dir` must be a real directory owned by the service
  account with mode `0700`, reached through a path without links. Every
  directory above it, up to `/`, must be owned by root or the service account
  and not writable by group or others (a sticky directory such as `/tmp` only
  when root owns it).
  The database and SQLite's `-wal`, `-shm` and `-journal` files must be
  regular files owned by the service account, mode `0600`, with one link.
  This is checked when the database opens and after every change, with umask
  `0077` while files are created. The command refuses to run as root.
  SQLite runs in WAL mode with `synchronous = FULL`, `secure_delete`,
  `trusted_schema = OFF` and STRICT tables. The database path is %-encoded in
  the SQLite URI, so `?`, `#` and `%` in it stay part of the path.
- **Schema check.** An existing database is used only when its tables,
  indexes, triggers and views are exactly those this version creates: the
  stored SQL is compared, not only `schema_version`. The schema is created
  inside one write transaction, so concurrent first opens create it once.
- **Transactions and audit.** Each change and its audit entry are written in
  one `BEGIN IMMEDIATE` transaction, so neither is ever stored without the
  other. Refused and cancelled attempts are audited too: unknown account,
  existing account, invalid name, password rejected, passwords differ,
  cancelled at a prompt, delete confirmation not matching, no terminal, and a
  password given as an argument. An entry holds the UTC time, the account
  that ran the command (plus the `sudo` caller), the action, the account
  name, the outcome and a fixed reason. It never holds a password or hash.
  `user audit [--limit N]` (1 to 1000, default 50) shows the newest entries.
  It opens the database read-only (`mode=ro`, `query_only`) and changes
  nothing.
- **Ending sessions.** Each account has a
  `session_epoch`. A password change or a disable moves it forward, and a
  delete removes the account; IDs are never reused. A session records
  `(user_id, session_epoch)` at sign-in and is rejected at its next request
  after any of these changes (see "Sign-in and sessions"). Re-enabling an account does not
  revive old sessions. `AccountStore.verify` does the same Argon2 work for
  every failure (unknown account, disabled account, wrong password), so
  timing does not reveal which accounts exist. It reads the account row
  again after Argon2id and succeeds only when the ID, name, hash and epoch
  are unchanged and the account is still enabled. It returns exactly that ID
  and epoch, so a password change, disable, delete or re-creation made during
  verification fails the sign-in.

## Sign-in and sessions (stage 5)

Implemented in `sessions.py` (storage, throttling, the sign-in log),
`auth.py` (the authenticator and client addresses) and `app.py` (the routes).

- **Sign-in page.** As approved in DESIGN.md section 6 and the prototype:
  wordmark, "Sign in", the notice, username and password, "Sign in with local
  account", and the note that accounts are created with
  `sakura-reports user add`. A deep link shows "Sign in to open report
  <id>. You will go straight to it." and returns there after sign-in. With
  Keycloak enabled, "Sign in with Keycloak SSO" comes first (stage 6). The
  page has no JavaScript.
- **Messages.** A wrong password, an unknown account and a disabled account
  give the same answer: "Sign-in failed. The username or password is
  incorrect, or the account is disabled." Each costs one Argon2id
  verification. Separate notices cover a pause after too many attempts, a
  busy server, an expired form, a session ended by time, a session ended by
  an account change, and signing out.
- **Session IDs.** 32 random bytes from `secrets` (43 URL-safe characters),
  new at every sign-in. Only the SHA-256 digest is stored, in the `sessions`
  table. An ID the server did not issue is never adopted, so a planted cookie
  cannot fix a session. A successful sign-in also deletes the session whose
  cookie the browser sent with the form (for example from a tab that was
  already signed in, or as another account). Other browsers keep theirs.
- **Cookies.**
  - `__Host-sakura_session=<id>; Path=/; Secure; HttpOnly; SameSite=Lax`,
    with no `Domain` and no `Max-Age`, so the browser drops it when it
    closes.
  - `__Host-sakura_login` carries the sign-in form's CSRF secret and is
    cleared after sign-in.
  - The cookies are always `Secure`. The viewer is reached only through the
    HTTPS proxy.
- **Lifetime.** One rule, used by requests and by cleanup alike: a session
  has ended when `now >= last_seen + idle_minutes` or
  `now >= created_at + max_hours` (defaults 30 minutes and 12 hours). One
  second before either limit it is still valid; at the limit it is not.
  Activity (`last_seen`) is recorded at most every 30 seconds, so a session
  can end up to 30 seconds before a full idle period from the last request.
  A well-formed cookie with no session counts as an ended session.
- **Every protected request** reads the session and its account again. The
  account must still exist with the same ID and name, be enabled, and have
  the `session_epoch` recorded at sign-in. So `user passwd`, `user disable`
  and `user delete` end the account's sessions at their next request, and
  re-enabling does not revive them. If the account changes while its
  password is being verified, no session is created.
- **CSRF.**
  - Sign-in and sign-out are POST forms. The sign-in form carries an HMAC of
    the `__Host-sakura_login` cookie, and the sign-out form an HMAC of the
    session ID.
  - A post with neither `Origin` nor `Sec-Fetch-Site` is refused (403).
  - `Sec-Fetch-Site`, when sent, must be `same-origin`.
  - `Origin: null` (what browsers send here, because of
    `Referrer-Policy: no-referrer`) is accepted only with
    `Sec-Fetch-Site: same-origin`.
  - Any other `Origin` must equal the viewer's origin from `public_url`
    exactly: scheme, host and port (`:443` is written without the port).
  - The form token must be 64 lower-case hex characters before it is
    compared, in constant time. Anything else is an expired form (sign-in)
    or 403 (sign-out), never an error.
  - The body must be `application/x-www-form-urlencoded`, at most 8 KiB,
    UTF-8, with no repeated or unknown fields.
- **Brute force.**
  - 5 failures for one name within 15 minutes pause that name for 5 minutes.
  - 20 failures from one client address within 15 minutes pause that
    address for 15 minutes.
  - While paused, no password is checked. Names and addresses are stored
    only as digests in `login_throttle`.
  - Parallel attempts are counted before any password is checked. Each
    attempt reserves a place (`login_attempts`) in one write transaction,
    and is refused when the failures in the window plus the attempts in
    progress reach the limit. So 10 simultaneous guesses for one name check
    at most 5 passwords.
  - The pause is checked again after waiting for an Argon2id slot and before
    the session is created, so a pause set by a parallel failure also stops
    a correct password.
  - A pause is only ever extended (`max(locked_until, now + pause)`). No
    failure, success or new window shortens or removes it. A success clears
    the name's failure count, not its pause.
  - A reservation left by a crashed worker expires after 120 seconds.
  - At most `auth.max_concurrent_hashes` (default 2, range 1 to 8) Argon2id
    verifications run at once. A sign-in that waits more than 10 seconds is
    answered "busy".
- **Sign-in log.** `login_events` holds the time, the method, the account
  name (or "(unknown account)") and the client address for signed in,
  failed, rate limited, busy, signed out, expired and revoked. It never holds
  a password, session ID, digest or attempted unknown name.
- **Cleanup.**
  - It removes ended sessions, expired reservations, idle throttle rows, and
    sign-in log entries older than 180 days.
  - It runs at start, then every 60 seconds in a background thread while the
    viewer runs, and also during requests (at most once a minute), whether
    or not anyone signs in.
  - Each run removes at most 500 rows of each kind, so one run never blocks
    for long.
- **Reverse proxy.**
  - The client address is the TCP peer.
  - `X-Forwarded-For` is used only when the peer is listed in
    `proxy.trusted` (exact addresses, no networks). Then the right-most
    address that is not itself a trusted proxy is taken.
  - A malformed header, or one with more than 32 entries, is ignored.
  - IPv4-mapped IPv6 addresses count as IPv4.
- **Fail-closed.** If the data directory or the database fails its checks,
  the schema differs, or SQLite raises an error, every page answers 503
  "Sign-in unavailable", sign-in is refused and nothing is served. At start,
  the same problems stop the viewer.
- **Why a page answered 503.** Every 503 writes one error line to the
  `sakura.reports.web` log naming the part that refused:
  - `Unavailable (503), account database: <step>: <error>`. The step is
    `data directory`, `files`, `connect`, `configure`, `schema` or `query`.
    The error is the exception class, SQLite's code name (for example
    `SQLITE_BUSY`) or the `errno` name, and for a failed storage check its
    fixed text.
  - `Unavailable (503), report index: <reason>`: the publication directory
    was refused or unreadable, it holds too many reports, the report store
    refused a file, or an earlier refresh failed.
  - `Unavailable (503), report store: publication directory refused`.

  The line never quotes a path, a statement, a token, an account name or
  report data. A busy or damaged database is reported as such, never as an
  unsupported schema version. SQLite deletes `-wal` and `-shm` when the last
  connection closes; a file check that catches one in that moment (no link
  left) looks again and treats it as absent, so it is not a refusal. A
  hard-linked, foreign or wrongly moded file is still refused. Opening the database never changes the
  process umask; only creating the file does, under a lock.
- **Schema version 2.** It adds `sessions`, `login_events`,
  `login_throttle` and `login_attempts`. A stage 4 database gains them in one transaction the
  first time it is opened for writing: when the viewer starts, or by any
  `sakura-reports user` command that changes accounts. Until then, the
  read-only `user list` and `user audit` refuse it.
- **Stage 6.** Sessions carry `method` (`local` or `oidc`) and `subject`.
  Keycloak sign-in creates the same kind of session; see the next section.

## Keycloak sign-in (stage 6)

Implemented in `sso.py` (protocol, token validation, re-checks) with the
routes in `app.py`. Setting up the client and role in Keycloak, the secret
file and the viewer configuration is described in
[`docs/keycloak-setup.md`](../docs/keycloak-setup.md).

- **Methods.** `auth.methods` is `["local"]`, `["oidc"]` or both. A method
  that is not configured has no button and no routes (`/auth/oidc/*` answer
  404, a local sign-in post answers 405). With both, the page shows "Sign in
  with Keycloak SSO" as the primary button, then "or use a local account"
  and the local form with a secondary button, as in the approved prototype.
- **Flow.** `GET /auth/oidc/start?next=...` stores a new `state`, `nonce` and
  PKCE verifier in `oidc_requests` (state as a digest; 10 minutes; used
  once), sets `__Host-sakura_oidc` (a binding token, `Max-Age=600`, same
  flags as the session cookie) and redirects to Keycloak with
  `code_challenge_method=S256`. `GET /auth/oidc/callback` takes the request
  by its state, checks that the binding cookie belongs to it and that it has
  not expired, exchanges the code (client ID and secret, PKCE verifier),
  validates the ID token and the role, creates the session and returns to
  the stored target (`/reports` or `/reports/<id>`, checked like `next`).
  The sign-in that the browser's session cookie belonged to ends, as with
  local sign-in.
- **Validation** (PyJWT 2.15.1 with cryptography; no cryptography of our
  own): signature from the realm's JWKS (RS, PS or ES algorithms only),
  `iss`, `aud` (and `azp`), `exp` and `iat` with 30 seconds of leeway,
  `nonce`, `sub`, and `typ` when present. Discovery must name the configured
  issuer, every endpoint must be HTTPS on the issuer's origin, and HTTP
  redirects are not followed. Responses are limited to 1 MiB and 5 seconds.
- **Role.** `resource_access.<client_id>.roles` in the ID token must hold
  `oidc.required_role` (default `sakura-reports-viewer`). Realm roles and
  other clients' roles do not count.
- **Re-check.** Every `oidc.recheck_minutes` (default 5, range 1 to 60) the
  next request of the session refreshes the tokens and checks the new ID
  token and the role again. Parallel requests of a session wait for one
  check under a per-session lock; a failed check deletes the session and
  records why before the lock is released, so no waiting request gets
  through. A successful check is written back only if, in the same
  transaction, the session still exists, is within its limits and still
  holds the refresh token that was used; a sign-out or expiry during the
  refresh therefore wins, and access is refused. A removed
  role ends the session ("no_role"); a disabled user or an ended Keycloak
  session ends it ("revoked"); any other failure (provider down, invalid
  answer) ends it too ("sso_failed"). Local sessions and local sign-in never
  depend on Keycloak.
- **Identities.** An `oidc` session has no local account (`user_id` is
  NULL) and is identified by the token's `sub`. Local accounts and Keycloak
  users are never linked, by name, e-mail or otherwise. The header shows
  "Signed in as <name> via Keycloak".
- **Sign-out** ends the viewer session only, without a re-check, so it
  works while Keycloak is down. The Keycloak session is not ended (see the
  guide); RP-initiated logout is deliberately not used.
- **Configuration changes.** A Keycloak session stores a digest of the
  `issuer`, `client_id` and `required_role` it was granted under; after a
  change it ends at its next request without contacting Keycloak. A session
  whose method is no longer in `auth.methods` also ends at its next
  request, and cleanup removes such sessions without one.
- **Transport.** Discovery, the key set and the token endpoint go through
  one client: HTTPS with verification, the issuer's origin only, no
  redirects, at most 1 MiB, 5 seconds per read and 10 seconds per response.
  PyJWT's own key download is replaced by this client; key selection,
  caching and signature checks stay in PyJWT.
- **Secrets.** The client secret is read at start from
  `oidc.client_secret_file`: a regular file, not a link and with one link
  only, owned by root or the service account, mode `0600` or `0400`, one
  line, in directories no other account can change. Otherwise the viewer
  does not start. Keycloak itself is contacted only on sign-in and re-check,
  so the viewer starts while Keycloak is down. The refresh token of each
  Keycloak session is kept in `oidc_sessions` in the account database (mode
  `0600`) and deleted with the session; see the guide for backups. Codes,
  tokens and the secret are never logged or shown.
- **Messages.** "Your SSO account has no access to Sakura Reports" (no role)
  and "SSO sign-in could not be completed" (any other failure), as in
  DESIGN.md section 6. Nothing the provider sends is shown.
- **Sign-in log.** OIDC sign-ins, sign-outs and session ends are recorded
  with method `oidc` and the outcomes `signed_in`, `no_role`, `sso_failed`,
  `revoked`, `expired` and `signed_out`.
- **Schema version 3.** It adds `oidc_requests` and `oidc_sessions` and the
  two outcomes. A version 1 or 2 database is upgraded in one transaction,
  like the stage 5 upgrade.
- **Tests.** `tests_web/test_oidc.py` runs the real flow against an
  isolated HTTPS identity provider (`tests_web/oidc_idp.py`, keys generated
  per run): the methods, every invalid-token case, replayed and foreign
  states, key rotation, role removal, a disabled account, an unreachable
  provider, identity separation, the secret file and the configuration.
  Deterministic concurrency tests hold the refresh at a gate to fix the
  order of parallel checks, sign-out, expiry and cleanup.
  `tests_web/keycloak-live.sh` runs `test_keycloak_live.py` against a
  throw-away Keycloak 25.0.6 (also in CI).

## Installation and operations (stage 11)

Install, update, roll back, back up, restore, disable and uninstall the viewer
with `sakura-reports` as root. Full guide: `docs/SAKURA-REPORTS-OPERATIONS.md`.

```
sudo sakura_reports_web/sakura-reports install --controller-user "$USER" \
    --controller-root "$HOME/ansible-lab" --domain reports.example.org
sudo sakura-reports check
sudo sakura-reports user add alice
sudo sakura-reports publication status
```

The installed service runs as the system account `sakura-reports`, listens on
127.0.0.1 only, and cannot read the controller's home, repository, working
directory, Vault, SSH keys or SMTP settings. `sakura-reports user ...` runs as
that account, `sakura-reports publication ...` as the controller account,
everything else as root.

## Environment and dependencies

```
sakura_reports_web/setup-venv.sh /opt/sakura-reports/venv          # production set
sakura_reports_web/setup-venv.sh /tmp/sakura-web --with-tests      # plus httpx for TestClient
/tmp/sakura-web/bin/python -m unittest discover -s tests_web -t .
```

The viewer has its own virtual environment (Python 3.12 or newer), installed
only from `requirements.lock` with `--require-hashes --no-deps`. Nothing is
added to the controller's Python. The direct dependencies are FastAPI 0.168.1,
Uvicorn 0.57.0, Jinja2 3.1.6, argon2-cffi 25.1.0 and PyJWT 2.15.1 (with
its `crypto` extra). The full lock, with its reviewed licences:

| Package | Version | Licence |
|---|---|---|
| fastapi | 0.168.1 | MIT |
| starlette | 1.10.0 | BSD-3-Clause |
| pydantic / pydantic-core | 2.14.4 / 2.50.5 | MIT |
| annotated-types, annotated-doc, typing-inspection | 0.8.0, 0.0.7, 0.4.5 | MIT |
| anyio | 4.16.0 | MIT |
| idna | 3.22 | BSD-3-Clause |
| typing-extensions | 4.16.0 | PSF-2.0 |
| opentelemetry-api (required by FastAPI) | 1.46.1 | Apache-2.0 |
| uvicorn, click, h11 | 0.57.0, 8.5.1, 0.16.0 | BSD-3-Clause, BSD-3-Clause, MIT |
| jinja2, markupsafe | 3.1.6, 3.0.4 | BSD-3-Clause |
| argon2-cffi, argon2-cffi-bindings (stage 4) | 25.1.0, 26.2.0 | MIT |
| cffi, pycparser (via argon2-cffi-bindings and cryptography) | 2.1.1, 3.12 | MIT-0, BSD-3-Clause |
| pyjwt (stage 6) | 2.15.1 | MIT |
| cryptography (stage 6, via `pyjwt[crypto]`) | 51.0.1 | Apache-2.0 OR BSD-3-Clause |
| Test only: httpx, httpcore, certifi | 0.29.0, 1.0.9, 2026.11.20 | BSD-3-Clause, BSD-3-Clause, MPL-2.0 |

`tests_web` checks that every lock entry is pinned with hashes, that the
installed versions and licences match this list, and that the vendored ECharts
6.1.0 bundle and the IBM Plex fonts are byte-identical to the reviewed copies,
with their licences. CI (`.github/workflows/reports-web.yml`) builds the venv
from the lock, runs these tests, and runs `pip-audit` 2.10.1 in strict mode on
both locks. No known vulnerability was reported on 15 December 2026.

To update a dependency, edit `requirements.in`, run the `uv pip compile`
command in its header, review the licence table and the audit, and update
`AssetAndDependencyTests.LICENCES`.
