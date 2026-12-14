# Sakura Reports 1.1: design assumptions

Status: **proposal for owner approval** (issue #41, stage 2 "mock-ups before
frontend"), iteration 2: data visualisation system and UX fixes after the first
review (section 5a). Nothing here is production code. The prototype runs on synthetic
fixtures, has no backend and simulates sign-in.

| Path | What it is |
|---|---|
| `fixtures/build_fixtures.py` | Builds 37 synthetic reports with the repository's own code: `validate_operation` (RF-02 contract), `run_status`, `stamp` (RF-01) and `assessment` (rules v3). |
| `fixtures/reports/*.json` | The generated reports, in the stored-report shape. |
| `prototype/` | Static prototype. Open `prototype/index.html` (screen catalogue) or `prototype/app.html`. |
| `prototype/vendor/echarts/` | Apache ECharts 6.1.0, reduced local build (licence and notice included). |
| `screenshots/` | 40 screenshots, light and dark (20 views each). |
| `AUDIT.md` | UX, accessibility and readability audit with evidence. |
| `tools/` | Playwright and axe-core scripts that produced the screenshots and audit; `tools/echarts/` rebuilds the chart bundle. |

## 1. Design read

Reading this as: an authenticated, read-only technical report for the Linux
administrators who already receive Sakura e-mails, in a quiet engineering-document
style descended from the existing e-mail report. Dials: **ENERGY 1, RHYTHM 2, MOTION 1**.

- The person opens a report from an e-mail link or the list, and decides one
  thing: *what do I have to look at, on which host, and why*. Every screen is
  ordered around that question.
- No dashboard, no sidebar, no settings. Three views: sign in, list, report.
- Calm by default, loud only where the assessment says so. Colour is spent on
  state, not decoration.

## 2. Principles

1. **Three axes, never merged.** Report status (the stored `report.status`,
   identical to the e-mail), measurement status (producer `OK/WARNING/ERROR/UNKNOWN/NA`
   plus `NOT_RECORDED`, `not_run`, skipped) and finding severity
   (`critical…info`) each have their own words, shapes and places. A report can
   be "Error" with only medium findings, or "OK" with findings; the UI shows both.
2. **Missing is not zero, and not success.** Unreachable hosts, not-run checks,
   skipped pairs and `NOT_RECORDED` producers are always visible and counted
   separately in Coverage. Nothing is filled in.
3. **Show only what the report says.** Rule titles and check names are
   presentation; values, thresholds and recommendations come from the stored
   report and the rules version it was assessed with. No trends, no history,
   no invented reasons (for example, an `NA` row says "reported as not applicable",
   not why).
4. **Findings first, evidence one click away.** Every finding links to the exact
   measurement row it references (`run_id`/`event_index` or `application_index`).
5. **Legacy is read, never rewritten.** Reports without `schema_version` or
   `assessment` are labelled *Not assessed* and shown as recorded.

## 3. Report page hierarchy

```
Kind line            Comprehensive profile
Title                Comprehensive infrastructure report
Stored as            original title, maintenance reports only ("aktualizacje-pakiety.yml | Apply")
Meta (dl)            Finished, Duration, Target, Scope, Report ID (short, with Copy ID)   (grid; 2 columns on phones)
[Not assessed banner, legacy only]
Key figures          Requires attention: findings total (48 px), highest severity, severity bar
                     | Report status | Coverage n of m + bar | Hosts (count, failed or unreachable)
Section index        Requires attention, Visual summary, Results, Hosts, Coverage, Execution   (sticky, anchors)
1 Requires attention severity chips + host filter (folded on phones), Expand all / Collapse all; finding groups:
                     severity meter | title, where, "Recommended: …" | n items
                       ▸ affected rows: host, check, recorded value (with rule thresholds), View measurement
                     "Low and informational" as a separate quieter group
1a Visual summary    host chips (scope for every chart), then chart groups: Findings, Measurement results,
                     System resources, Security and exposure, Updates, Maintenance, Backup (section 5a)
2 Results by check   Expand all / Collapse all; grouped by area (Maintenance, System health, Logs, Security, Network,
                     Applications, Backup, Updates); one panel per check, open if it has problems;
                     type-specific renderer; hosts without a measurement listed in each check
3 Hosts              matrix with checks in rows (grouped by area) and hosts in columns; sticky header
                     and first column; each cell a glyph plus a short word, linking to its row
4 Coverage           profile plan, skipped pairs by reason, uncovered hosts, not-run checks
5 Execution          timestamps, schema/rules/contract versions, e-mail delivery, run timeline,
                     runs table (collapsed), Ansible recap (collapsed)
```

The key-figures band is the focal point of each report: the findings total is
the only 48-px number on the page. The one boldness of the
design is the **severity meter** (four rising bars filled to the level), used
in the list, the band, every finding and the check panels. It is the identity
motif, and it carries meaning without colour.

### Finding grouping and order

Findings are grouped by `(severity, rule_id)` so the same rule on several hosts
reads as one item with an affected-hosts table. Within a severity: execution
failures first (data is missing), then concrete risks, then producer fallbacks
(`check.*`, `measurement.*`). Critical/high/medium are listed together; low and
info sit in a separate quieter list below.

## 4. Report types and renderers

| Report kind (source) | Treatment |
|---|---|
| Composite profiles (`report.profile`: health, security, applications, backup, comprehensive, updates, routine, custom) | Full page; categories in fixed order; Coverage shows plan, skips, uncovered hosts |
| Single reviewed check (`runs[0]`, no profile) | Same page, one category; Coverage notes the single validated target |
| Diagnostics: `diagnostyka-rozszerzona` | Table: CPU (value only, the rules don't alarm on one reading), memory gauge 85/95, swap, disk gauge per mount 75/90, highest inode use, uptime |
| Base diagnostics (legacy `health` adapter) | Root filesystem gauge and base-service tags; producer status shown as Not recorded with an explanation |
| Security: SSH | host × effective setting table, risky values highlighted |
| Security: sudo, ports, Wazuh agent, integrity | Lists per host; ports split into address, port, exposure (local or all interfaces), process |
| TLS (`certyfikaty-audyt`) | Endpoint table (days remaining, expired as "Expired n d ago", probe result); the days-to-expiry chart is in the Visual summary |
| systemd / OOM / journal / mounts | Compact per-host tables; offending units and paths highlighted |
| Applications (nginx … cron, Stalwart) | One row per host: HTTP status, unit states, heartbeat gauge (age vs configured limit), remaining registered fields |
| Docker | Container table with state and health per host |
| Backup | Archive, size, SHA256, structure, restore test; the note that checksum is not a restore test is part of the layout |
| Updates (`audit` adapter) | Candidates, Ubuntu security, simulated, not upgraded, held, reboot. The first iteration's composition bar stacked held packages next to security and other; held and security are both subsets of candidates and can overlap, so it was removed (section 5a) |
| Maintenance (`package_delta`, `maintenance`) | Package table old → new with "as planned / not in plan", reboot requirement, failed units before/after |
| Maintenance Before/After (`application_checks`) | Before and After status per application check, "Worse after maintenance" flagged, note shown |
| Legacy (no `schema_version`) | Not-assessed banner, no thresholds, scope "taken from what Ansible reported" |
| Any other registered check | Generic renderer: key/value of fields **registered for that playbook** (fixed names and dynamic-key patterns from the registry); other keys hidden and counted |

### Charts policy

Superseded by section 5a. The tables stay; charts were added in a separate
Visual summary, never in place of the evidence.

## 5. Design system

### Colour

The palette continues the existing e-mail report (plum `#8b3457`, mauve-grey
background, ink `#29232a`, green/amber/red status pairs). Plum is the only
accent: wordmark, primary button, focus ring, links, selected filters.
Everything else is neutral or status.

| Token | Light | Dark | Use |
|---|---|---|---|
| page | `#F5F2F4` | `#141114` | background |
| surface | `#FFFFFF` | `#1D191D` | panels, tables |
| ink | `#29232A` | `#EEE7ED` | text (13.8:1 / 15.4:1) |
| ink-2 | `#5E525D` | `#B4A8B2` | secondary text (6.7:1 / 7.6:1) |
| control | `#8A7C87` | `#85798A` | input and button borders (3:1 non-text) |
| accent | `#8B3457` | `#E58FB3` | the one accent (7.7:1 / 7.4:1) |
| ok / warn / err / unk / na | `#1F5C43` `#7A4D00` `#8F2A3B` `#3F4570` `#5E525D` on tinted backgrounds | `#7CD3A4` `#F2C46B` `#F39AAA` `#AEB5F0` `#B4A8B2` | measurement status, every pair ≥ 6.2:1 |
| severity | critical `#6E1426`, high `#A3283E`, medium `#8A5A00`, low `#3F4570`, info `#5E525D` | lifted equivalents | severity meter and words |

Theme: follows `prefers-color-scheme`, with a toggle in the top bar remembered
per browser. Both themes are first-class and were audited.

### Typography

- **IBM Plex Sans** for UI and text. Chosen because it was drawn for technical
  documentation, has tabular figures and full Latin Extended (Polish names in
  SSO accounts), and is not the default UI face. Weights 400/500/600.
- **IBM Plex Mono** only for identifiers that are data: hosts, paths, units,
  report IDs, playbook files, versions. Never for labels or headings.
- Served locally from `prototype/fonts` (OFL, licence included). No CDN.
- Scale: 13 / 14 / 15 (base) / 18 / 24 px. Sentence case everywhere, no
  uppercase labels. Tables 14 px with 9 px vertical padding.

### Space, shape, elevation

- 4-px spacing scale (4, 8, 12, 16, 24, 32, 48, 64). Sections 48 px apart,
  panels 12 px apart, so area changes read before item changes.
- Radius 3 px for tags and inputs, 6 px for panels. No pills.
- One shadow, only on the sign-in card (the only floating element). Everything
  else is flat with 1-px rules.
- Width: 1280 px maximum; prose lines limited to 72 characters.

### Components

Status tag (glyph + word), severity meter (4 bars + word), key-figures band,
finding row (collapsible), check panel (collapsible, status tally), gauge with
threshold ticks, chart figure (title as a question, subtitle, plot, data table),
tile, host chip filter, check × host matrix, data table, key/value list,
notice/banner, empty/loading/error state block, pager, Expand/Collapse all,
copy ID.

Glyphs are drawn for this product on a 16-px grid: check, triangle, crossed
circle, dashed circle with question mark, dash, skip arrow, slashed circle
(not run), dotted circle (not recorded). Every glyph has a text label next to it
or an accessible name.

## 5a. Data visualisation system (iteration 2)

### Rules every chart follows

1. **Only real contract fields.** Every value comes from a stored report field
   named in the table below. No synthetic history, no derived score.
2. **No sums of overlapping categories.** Ubuntu security candidates and held
   candidates are both subsets of `kandydaci` and can overlap, so the chart stacks
   security against *other* (`kandydaci − ubuntu_security`) and shows held as a
   separate count. Findings are counted once each; "findings per host" leaves out
   findings with no host and says so.
3. **Three axes stay apart.** Execution state (unreachable, task failure, exit
   codes) is in its own chart and colours (dark neutral, not red); measurement
   state uses the status colours; finding severity uses the severity ramp. A
   chart never mixes two of them on one scale.
4. **Missing is not zero or success.** A failed TLS probe has no expiry date, so
   it is listed under the chart, not drawn at zero. Hosts with no measurement are
   absent from value charts and named in the data table or Coverage. Not
   recorded, not applicable and not run have their own neutral colours.
5. **Charts help, evidence stays.** No table or row was removed. Each chart has
   a data table (`Data table` disclosure), an `aria-label` summary, a live
   region for keyboard readout, and its marks link to the measurement row.
6. **A chart only where the data earns it.** Groups and charts are left out when
   they would say less than a sentence: fewer than 3 findings, one area, one
   host, one state everywhere, all-zero failed units. Those facts are tiles or
   table rows instead.

### Engine: D5 re-evaluated

The first iteration recommended CSS/SVG without a library. With eleven chart
forms, keyboard readout, tooltips, linking and theming, a hand-written engine
stops being small. Comparison:

| Criterion | Custom CSS/SVG | Apache ECharts 6.1.0 (chosen) |
|---|---|---|
| Maintenance | Every form (heatmap, dumbbell, scatter, timeline, histogram) is new code with its own scales, ticks, overlap and resize logic | One option format for all forms; Sakura code is two files: `charts.js` (builders, 24 KB) and `summary.js` (report-to-chart mapping, 42 KB) |
| Interactivity | Tooltips, hit targets and hover written by hand | Built-in tooltip, emphasis, click events; keyboard layer added once in `charts.js` |
| Accessibility | Full control, all manual | `aria` module plus our own: focusable plot, arrow-key readout through `showTip`, live region, Enter opens the measurement, data table twin. Same work either way, done once |
| Security | No third-party code | Pinned 6.1.0, `npm audit` clean. Versions below 6.1.0 carry advisory GHSA-fgmj-fm8m-jvvx (XSS), which is why 5.6 was rejected. All tooltip HTML goes through one formatter that escapes every value (`S.esc`). ECharts default HTML markers are not used. Styles are set through the CSSOM, so a strict CSP needs no `unsafe-inline` for the charts |
| Size | ~0 KB library | 625 KB minified, **213 KB gzip** (full build: 1.12 MB, 368 KB gzip). Bar, pie, scatter, heatmap and custom series; grid, tooltip, legend, markLine, markArea, aria and title; SVG renderer only |
| Offline | Yes | Yes: vendored in `prototype/vendor/echarts/`, rebuilt with `tools/echarts/` (esbuild), no CDN |

Recommendation: **one shared engine, ECharts 6.1.0, reduced SVG build**, loaded
only on report pages. Small inline meters (finding severity bar, coverage bar,
gauges in tables) stay CSS, because they are part of the text flow. For
production (D9, server-side rendering) the same option builders run as
progressive enhancement over the server-rendered tables; without JavaScript the
tables are the content.

### Forms and where they are used

| Form | Used for (contract fields) |
|---|---|
| Donut | Findings by severity (`assessment.findings[].severity`), only from 3 findings |
| Pie | Findings by area (check category of `finding.check`); more than 5 areas fold into "Other areas" |
| Stacked horizontal bar | Findings per host by severity; measurement state per host and per check (`status` of each planned pair, skipped pairs excluded); listening sockets all interfaces vs local only; security vs other update candidates; package changes as planned vs not in plan; execution events per host (`unreachable`, `failure`) |
| Horizontal bar | TLS days remaining (`<endpoint> days remaining`) with 7/30-day lines and the expired zone; held candidates; CPU busy; uptime; archive size |
| Heatmap | Host resource matrix: CPU, memory, swap %, fullest disk, fullest inode (`diagnostyka-rozszerzona` metrics); backup verification grid (SHA256, structure, restore test) |
| Bullet | Memory per host and disk per mount against the rule bands (85/95, 75/90); root filesystem for legacy reports |
| Scatter | Memory used against fullest mount per host, both thresholds drawn |
| Histogram | All mounts in 5% bins on a value axis, so the thresholds land on bin edges |
| Dumbbell | Application check status Before/After (`application_checks[].phase/status`), heartbeat age Before/After (`… heartbeat age seconds`, limit line from `… maximum age seconds`), candidates vs simulated upgrade, failed units before/after (`maintenance.failed_before/after`) |
| Timeline | One bar per run from `started` to `finished`; non-zero `rc` in the error colour; runs without timestamps are listed, not drawn |
| Tiles | Reboot required, hosts with security or held candidates, packages changed, failed units: facts that are one number |

Per report type:

| Report | Visual summary |
|---|---|
| Comprehensive | Findings (severity, area, per host), results per host and per check, all resources, security, backup, execution timeline |
| Diagnostics | Resource heatmap, memory and disk bullets, memory vs disk scatter, disk histogram, CPU, uptime; legacy base diagnostics: root filesystem bullet |
| Security | Severity and area, per-host results, TLS days, listening sockets, execution events (unreachable, failure) |
| Updates | Security vs other candidates, candidates vs simulated upgrade, held candidates, reboot tiles |
| TLS | Days to expiry with thresholds; expired drawn left of zero in a shaded zone; failed probes listed |
| Maintenance | Before/After status, Before/After heartbeat age with limit, package changes vs plan (2+ hosts), tiles |
| Execution (every report) | Timeline when timestamps were recorded |
| Backup | Verification grid and archive size |

### Interaction

- **Exact value**: hover or focus a mark; keyboard: Tab to the plot, arrow
  keys move through marks, Home/End jump, the value is shown in the tooltip
  and read by the live region. Escape hides it.
- **Open the evidence**: click or Enter on a mark jumps to the measurement row
  or check (the same `jump` as finding links: opens the disclosure, scrolls,
  highlights, moves focus).
- **Host scope**: host chips above the charts filter every chart and table in
  the Visual summary at once; one host always stays selected; "All hosts" resets.
  Findings and Results below are not filtered by the chips (they have their own
  filters), so the evidence is never hidden by a chart setting.
- No animation (MOTION 1); the theme toggle re-renders charts with the new tokens.

### Colour for data

Validated with the dataviz skill's `validate_palette.js` (results in AUDIT.md).

| Role | Light | Dark |
|---|---|---|
| Categorical, fixed order (areas, sockets, Before/After) | `#8B3457` `#C07A12` `#008CA6` `#5A4FB0` `#3E8A3A` | `#D06A97` `#C28420` `#1AA6C2` `#7F74E0` `#4AA548` |
| Status (measurement) | ok `#2F8A5B`, warn `#C98A10`, err `#B3364F`, unknown `#5A62A8` | `#3FA56F` `#C38F2A` `#E0607A` `#8A92E0` |
| Neutral states | not recorded `#9A8C97`, not applicable `#DDD3DA`, not run / execution `#4A4049` | `#85798A` `#564B54` `#CFC3CD` |
| Severity (ordinal, darkest is worst) | critical `#6E1426`, high `#B3364F`, medium `#C98A10`, low `#5A62A8`, info `#9A8C97` | `#FF8FA6` `#E0607A` `#C38F2A` `#8A92E0` `#85798A` |
| Sequential (heatmap) | `#F6E9EF` → `#C9789C`, step, `#AB5B7F` → `#6E1F44` | `#2E2229` → `#9A4A6E`, step, `#B76E8E` → `#F3B6CF` |
| Threshold bands | `#F1ECEF` `#F7E6C4` `#F3D3DA` | `#262026` `#3A2E17` `#40202A` |

The sequential ramp has a deliberate luminance step at its midpoint: below it
cells carry the normal ink, above it the inverse ink. A continuous ramp must
pass a mid luminance where neither ink reaches 4.5:1; with the step every cell
label is at least 4.6:1 in both themes. Text-bearing state cells (backup grid)
use the status tag pairs, 6.3:1 or more.

Marks: bars 4-px rounded ends, 2-px surface gaps between stacked segments,
thresholds as dashed 1.5-px lines in secondary ink with their number, hairline
grid, values and labels always in text inks. Legends appear for two or more
series; value labels print at bar ends so colour is never the only carrier.

### Line, area and sparklines: planned, not shown

Reports hold one run each and there is no history store, so there is nothing
to draw over time. Line, area and sparkline forms are specified for 1.2 trends
(disk growth, candidate counts, certificate days over weeks) and will be added
to the bundle then. The prototype shows none and generates no history.

### UX fixes in this iteration

- Key figures: findings total at 48 px with highest severity and bar; report
  status, coverage and hosts as separate cells; four columns on desktop, two
  on tablets, one on phones.
- Requires attention stays first; Visual summary second.
- Sticky section index with `scroll-margin-top` on every anchor, so a jumped-to
  heading lands below it (tested).
- Expand all / Collapse all for findings and checks.
- Execution: summary first, timeline, then runs table and Ansible recap
  collapsed.
- Hosts matrix transposed: checks in rows grouped by area, hosts in columns,
  sticky header and first column, glyph plus word in each cell (glyph only on
  phones).
- Report IDs shortened to the first 8 hex characters of the random part, full ID
  in the copy button and its accessible name; copy uses the Clipboard API in a
  secure context and says so when it cannot.
- Filters fold into a "Search and filters" / "Filter findings" button on phones.
- Maintenance titles readable: `aktualizacje-pakiety.yml | Apply` becomes
  "Package update, applied" (Preview → "preview only"); the stored title is
  shown under it as "Stored as".
- Metadata in a 2-column grid on phones, report ID on its own row.

## 6. Sign-in, list and routing

- Sign in: SSO button first (Keycloak, role `sakura-reports-viewer`), then a local
  account form. No registration, no "forgot password"; the footer says accounts
  are created with `sakura-reports user add`.
- Error messages: wrong credentials and disabled account share one generic
  message; SSO without the role, failed SSO verification, rate limit, session
  ended, access revoked and signed out each have their own.
- E-mail deep link `/reports/<report-id>` → sign-in names the report → after
  sign-in the same report opens. Only `/reports` and `/reports/<valid id>`
  survive as `next`; anything else becomes `/reports`.
- List: finish time (Europe/Warsaw, weekday shown), title with kind and report
  ID, target and host/check counts, report status, highest finding, finding
  counts. Search (title, ID, host, check), filters (status, highest finding,
  type), order newest/oldest, pagination, whole row clickable.
- States: loading, nothing published yet, no matches, index unreadable,
  404 unknown report, 410 removed by retention, report failed validation.

## 7. Accessibility and responsiveness commitments

WCAG 2.1 AA: text contrast ≥ 4.5:1 in both themes, non-text ≥ 3:1, visible
2-px focus ring, skip link, logical headings, every chart with a text
equivalent and a data table, chart values reachable by keyboard, status never
by colour alone, keyboard-operable filters and
disclosure widgets, reflow at 320 px without horizontal page scroll (wide
tables scroll inside their own focusable container), reduced motion
respected, print stylesheet hides chrome.

## 8. What the analysis found in the contracts (input for implementation)

1. **Thresholds are not stored in the report**, only `rules_version`. The UI
   needs a versioned threshold table (as the prototype has) or an additive
   `assessment.thresholds` field. Recommendation: additive field in rules v4.
2. **Rule titles are not stored**, only `rule_id` and the recommendation. The UI
   owns a `rule_id → title` map; unknown IDs fall back to the raw ID.
3. `report.status` comes from `run_status` and turns `BŁĄD` when any producer
   reports ERROR, even if every execution completed. Hence "Report status" is
   explained next to it and kept apart from execution coverage.
4. Legacy adapters (`health`, `audit`, `maintenance`, `package_delta`) have no
   producer status: `NOT_RECORDED`. Application checks have `execution: not_recorded`.
5. Profiles run subsets as per-host aliases, so one check can have several
   `run_id`s; the view merges them per check and keeps each row's run.
6. `NA` carries no reason; the UI must not invent one.
7. Delivery status is stored in Polish (`Wysłano`, `Nie wysłano`, `Błąd wysyłki: …`);
   the UI maps it as the e-mail renderer does.
8. Check display names do not exist in the repository; the prototype proposes
   English names keyed by playbook file (`core.js`, `S.CHECKS`).

## 9. Decisions for owner approval

| # | Decision | Recommendation |
|---|---|---|
| D1 | Interface language | English, matching CLI, e-mail and recommendations |
| D2 | Visual direction: Sakura plum accent, mauve-grey neutrals, IBM Plex, flat panels | Approve |
| D3 | Separate "Report status", "Highest finding" and "Coverage" in the verdict band | Approve |
| D4 | Group findings by rule and severity, link each to its measurement | Approve |
| D5 | Re-evaluated in iteration 2: one shared engine, Apache ECharts 6.1.0, reduced local SVG build (213 KB gzip), inline meters stay CSS (section 5a) | Approve |
| D6 | Check display names (list in `core.js`) and finding titles (`S.RULES`) | Review wording |
| D7 | Add `assessment.thresholds` (additive, rules v4) instead of a UI-side table | Approve before implementation |
| D8 | List page size | 25 in production (15 in the prototype to show paging) |
| D9 | Production renders server-side (Jinja2) with progressive JS only for filters and disclosure | Approve; the prototype's client rendering is for review only |
| D10 | Real paths `/reports/<id>`; the prototype uses `#/reports/<id>` only to run from files | Approve |
| D11 | Visual summary as a separate section after Requires attention, with host chips that scope charts only | Review visually |
| D12 | Readable maintenance titles ("Package update, applied") with the stored title shown as "Stored as" | Review wording |

## 10. Not done at this stage

No backend, publication directory, authentication, CLI, systemd unit or proxy
configuration. No changes to e-mails, playbooks, schedules, the runner, the
assessment rules, the reporting contracts or `main`. No real controller data was used. Screen-reader testing with NVDA or
VoiceOver and testing on a physical phone remain for the implementation stage.
