# Sakura Reports 1.1: design assumptions

Status: **proposal for owner approval** (issue #41, stage 2 "mock-ups before
frontend"). Nothing here is production code. The prototype runs on synthetic
fixtures, has no backend and simulates sign-in.

| Path | What it is |
|---|---|
| `fixtures/build_fixtures.py` | Builds 36 synthetic reports with the repository's own code: `validate_operation` (RF-02 contract), `run_status`, `stamp` (RF-01) and `assessment` (rules v3). |
| `fixtures/reports/*.json` | The generated reports, in the stored-report shape. |
| `prototype/` | Static prototype. Open `prototype/index.html` (screen catalogue) or `prototype/app.html`. |
| `screenshots/` | 28 screenshots, light and dark. |
| `AUDIT.md` | UX, accessibility and readability audit with evidence. |
| `tools/` | Playwright and axe-core scripts that produced the screenshots and audit. |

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
Meta (dl)            Finished · Duration · Target · Scope · Report ID   (grid, not a dotted string)
[Not assessed banner, legacy only]
Verdict band         Highest finding + severity bar | Report status | Coverage n of m + bar
Section index        Requires attention · Results · Hosts · Coverage · Execution   (sticky, anchors)
1 Requires attention severity chips + host filter; finding groups:
                     severity meter | title, where, "Recommended: …" | n items
                       ▸ affected rows: host, check, recorded value (with rule thresholds), View measurement
                     "Low and informational" as a separate quieter group
2 Results by check   grouped by area (Maintenance, System health, Logs, Security, Network,
                     Applications, Backup, Updates); one panel per check, open if it has problems;
                     type-specific renderer; hosts without a measurement listed in each check
3 Hosts              host × check matrix, every cell a status glyph linking to its row
4 Coverage           profile plan, skipped pairs by reason, uncovered hosts, not-run checks
5 Execution          timestamps, schema/rules/contract versions, e-mail delivery,
                     runs table (run_id, target, hosts, exit code, note), Ansible recap (collapsed)
```

The verdict band is the focal point of each report. The one boldness of the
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
| TLS (`certyfikaty-audyt`) | Horizontal bar chart of days to expiry with 7/30-day rule marks and an expired zone, plus a table of failed probes |
| systemd / OOM / journal / mounts | Compact per-host tables; offending units and paths highlighted |
| Applications (nginx … cron, Stalwart) | One row per host: HTTP status, unit states, heartbeat gauge (age vs configured limit), remaining registered fields |
| Docker | Container table with state and health per host |
| Backup | Archive, size, SHA256, structure, restore test; the note that checksum is not a restore test is part of the layout |
| Updates (`audit` adapter) | Candidates, security, simulated, not upgraded, held, reboot; composition bar (security / other / held) |
| Maintenance (`package_delta`, `maintenance`) | Package table old → new with "as planned / not in plan", reboot requirement, failed units before/after |
| Maintenance Before/After (`application_checks`) | Before and After status per application check, "Worse after maintenance" flagged, note shown |
| Legacy (no `schema_version`) | Not-assessed banner, no thresholds, scope "taken from what Ansible reported" |
| Any other registered check | Generic renderer: key/value of fields **registered for that playbook** (fixed names and dynamic-key patterns from the registry); other keys hidden and counted |

### Charts policy

A chart appears only where the data has a scale and a rule to compare
against: thresholds (memory, disk, inode, heartbeat), days to expiry, update
composition, severity and coverage distribution. Everything else is a table.
Each chart has a text equivalent (`aria-label` plus the value printed beside it),
threshold marks are labelled in a caption, and colour is backed by texture
(hatching for high zones and held packages). No time series: 1.1 has no history.
Charts are CSS/SVG, about 80 lines, so **ECharts is not needed for 1.1**.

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

Status tag (glyph + word), severity meter (4 bars + word), verdict band,
finding row (collapsible), check panel (collapsible, status tally), gauge with
threshold ticks, horizontal bar chart, host × check matrix, data table,
key/value list, notice/banner, empty/loading/error state block, pager.

Glyphs are drawn for this product on a 16-px grid: check, triangle, crossed
circle, dashed circle with question mark, dash, skip arrow, slashed circle
(not run), dotted circle (not recorded). Every glyph has a text label next to it
or an accessible name.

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
equivalent, status never by colour alone, keyboard-operable filters and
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
| D5 | Charts in CSS/SVG, no ECharts in 1.1 | Approve; revisit for 1.2 trends |
| D6 | Check display names (list in `core.js`) and finding titles (`S.RULES`) | Review wording |
| D7 | Add `assessment.thresholds` (additive, rules v4) instead of a UI-side table | Approve before implementation |
| D8 | List page size | 25 in production (15 in the prototype to show paging) |
| D9 | Production renders server-side (Jinja2) with progressive JS only for filters and disclosure | Approve; the prototype's client rendering is for review only |
| D10 | Real paths `/reports/<id>`; the prototype uses `#/reports/<id>` only to run from files | Approve |

## 10. Not done at this stage

No backend, publication directory, authentication, CLI, systemd unit or proxy
configuration. No changes to e-mails, playbooks, schedules, the runner or
`main`. No real controller data was used. Screen-reader testing with NVDA or
VoiceOver and testing on a physical phone remain for the implementation stage.
