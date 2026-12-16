# Sakura Reports 1.1: production implementation plan (issue #41)

Status: **approved**, including the extensibility requirement (registry-driven
reporting, stages 1a and 9a) and the unit and format catalogue. The design
stage is closed. Implementation starts with stages 0 and 1.

Approved principles:

- One source for metric, presentation and contract-version definitions.
- Threshold declarations belong to rules v4 and decision D7.
- Historical assessments are never recalculated.
- Dedicated renderers are optional extensions only.
- Future playbooks are handled automatically.
The plan follows the accepted mock-ups (`DESIGN.md` section 9). Other
decisions and the scope of work are unchanged. Each stage still begins only
after the owner approves it, and nothing is merged or deployed without review.

## Ground rules for every stage

- **One stage, one pull request, one reviewable change.** Every stage ships
  with tests. The full repository suite stays green in the isolated environment
  (`.venv` with ansible-core 2.20, see `README.md`).
- **Opt-in.** The runner, CLI/TUI, schedules and SMTP must behave exactly as
  today when the module is not installed or is disabled. Every stage adds a
  regression test for this.
- **The stored report JSON stays the source of truth.** Contract additions are
  additive and versioned, and no existing report is rewritten.
- **No real reports or secrets in Git.** Tests use the synthetic fixtures:
  `build_fixtures.py` for the 37 review reports, `build_scale.py` for the
  40-host reports.
- **Production smoke tests** on the controller happen only in stage 12, after
  the owner approves.

## Stages

| # | Stage | Deliverable | Tests and done-when |
|---|---|---|---|
| 0 | **D7 analysis: thresholds** | Short ADR comparing (a) an additive `assessment.thresholds` in rules v4 with (b) a UI table keyed by `rules_version`. Covers the effect on old reports, e-mail and the TUI, and the policy model of section 2a (unit, direction, levels). | Owner picks an option. If (a), rules v4 ships with tests showing: reports with rules v3 and older still render with the table fallback; v4 writes thresholds; e-mail output unchanged. |
| 1 | **Publication module** (`sakura_report_publish.py`) | After `Store.save_report`, an allow-list projection of the report goes to a separate publication directory. Only registered checks and fields go in: no stdout/stderr, callbacks, `no_log` data, inventory or settings. The allow-list is the registry itself: each operation event is checked again with `validate_operation` against the field definitions valid for the run's `metric_contract_version`, and legacy adapters use fixed projections. For a playbook missing from the registry, only the envelope, execution state and counts are published, never metric keys or values. Writes are atomic and idempotent, with a size limit. A publication failure is logged without secrets and never blocks the report or the mail. | Unit tests: every fixture publishes; unknown fields are dropped; malformed, oversized and duplicate files are refused; path traversal and symlinks are refused; re-publishing is a no-op; legacy reports are accepted without migration; with the module off, `save_report` behaves exactly as before. An unregistered playbook and an unregistered metric of a registered playbook publish no key or value (asserted on the published bytes). |
| 1a | **Registry presentation contract** (in `sakura_report_registry.py`) | Additive, optional `display` block on the existing registry entries: labels, units, formats, statistics and declared charts per playbook and field (see "Extensibility"). Adds the unit and format catalogue with its single formatter, and the v2 value kinds (section 2a). Field definitions become versioned and append-only. `docs/REPORTING-PLAYBOOKS.md` explains how to add a playbook. Validation, schedules and execution rights do not change. | Registry self-check: every declaration names a registered field of a compatible kind, a known unit, format and chart type, and an existing threshold policy; labels pass `SAFE`. History test: no field of an earlier contract version changed kind or disappeared. Existing registry tests pass unchanged, and the current reports produce identical assessments. |
| 2 | **View model** (`sakura_reports_view.py`, pure Python) | Registry-driven: statistics, tables and chart series come from the `display` declarations, with kind-based defaults when a playbook declares none. A port of the prototype's `buildModel`: per-pair state, finding groups, coverage, `NOT_RECORDED` and `NA` semantics, the "urgent" open rule, chart series with the 20-row cap. No web code. | Golden tests: the view model of all 37 fixtures and the 2 scale reports is compared with reviewed JSON snapshots. Property tests: a missing measurement is never counted as zero or OK; overlapping update categories are never summed. |
| 3 | **Web skeleton** | FastAPI app bound to localhost, Jinja2, static assets (the vendored ECharts bundle with its licences, IBM Plex). Security headers and a strict CSP (`script-src 'self'`, no inline script; chart data in `<script type="application/json">`). Report ID validation, plus 404, 410 and invalid-report pages. The app refuses to start without an auth configuration. | TestClient: headers and CSP present; malformed and path-like IDs give 404; no route serves raw JSON; startup without auth fails closed. |
| 4 | **Local accounts and CLI** | SQLite with Argon2id. `sakura-reports user add/list/passwd/disable/enable/delete`. Passwords are read interactively without echo, never from argv. Account changes are written to an audit log without credentials. No default accounts. | CLI tests: every command, refusal of argv passwords, and an audit log free of secrets. File permissions on the database: 0600, owned by the service account. |
| 5 | **Sessions and local sign-in** | Secure, HttpOnly, SameSite cookies, rotated on sign-in, with expiry and sign-out. CSRF on forms and a sign-in rate limit. Error messages follow `DESIGN.md` section 6. `next` accepts only `/reports` and `/reports/<valid id>`. Disabling an account ends its sessions. | Tests: CSRF rejection, rate limit, open-redirect attempts, session end after `disable`, and one generic message for a wrong password or a disabled account. |
| 6 | **Keycloak OIDC** | Authorization Code with PKCE, a separate client, and the role `sakura-reports-viewer` checked on the server. Issuer, audience, signature, `exp`, `state` and `nonce` are validated. Role checks repeat on a set interval, so a removed role takes effect within that interval (value for the owner to set). | Tests against a local test IdP with generated keys: bad signature, wrong audience, expired token, missing role, replayed state, revoked role after revalidation. |
| 7 | **Report list** (server-rendered) | The accepted list: Europe/Warsaw times, status and highest finding kept separate, search, filters, newest first, 25 per page. It works without JavaScript. | Template tests on the fixtures, paging and filter edge cases, the empty and unreadable-index states, and escaping of hostile titles. |
| 8 | **Report view** (server-rendered) | Every accepted section. Per-check output comes from one generic, registry-driven renderer (statistics, table, declared charts), plus optional dedicated renderers registered by playbook name for complex reports (TLS, updates audit, package delta, Before/After). A dedicated renderer may add to the generic output but never show a field the registry does not allow. Data tables are server-rendered, so the whole report reads without JavaScript. | HTML snapshots per fixture, an XSS fixture with hostile strings in every field, legacy and v2 reports, partial measurements, Before/After, 404/410. |
| 9 | **Progressive JavaScript** | Disclosure, finding and host filters, chart groups. ECharts drawn from the embedded JSON chart specs by one builder per chart type, never by playbook name, so a new playbook needs no JavaScript change. lazy start, `ResizeObserver` and disposal, keyboard readout. Charts enhance the server-rendered tables (D5, D9). | The prototype's Playwright click-through and axe suite, ported to the real app, in both themes at 1440, 390 and 320 px. Screenshots compared with the approved set. Manual checks with NVDA, VoiceOver and a physical phone. |
| 9a | **Extensibility acceptance test** | A synthetic, test-only playbook with registered metrics and a `display` block goes through the real pipeline. The change adds only a registry entry, a playbook file and fixtures. | See "Acceptance test: a new playbook without front-end changes". |
| 10 | **E-mail link** | Configurable base URL. A link to `/reports/<id>` goes in the HTML and the plain text, only for a successfully published report with the integration on. A retry does not run a playbook or change the ID. | Before/after comparison of e-mail output: the link is the only difference. No link when publication failed or the module is off. The link alone grants nothing without sign-in. |
| 11 | **Operations** | A dedicated system account with read access to the publication directory only (no Vault, SSH, SMTP or controller configuration). A systemd unit and an Nginx HTTPS example. CLI commands `install/status/logs/restart/disable`. Retention aligned with `sakura_report_lifecycle`, showing 410 after pruning. Backup/restore and guarded update. | Install, disable and uninstall in an isolated lab VM. With the module disabled, runner tests pass unchanged. Restore rebuilds the publication directory. |
| 12 | **Documentation and acceptance** | Install, accounts CLI, Keycloak, proxy, retention, backup/restore, rollback and disable guides, plus the final `docs/REPORTING-PLAYBOOKS.md` checked against the stage 9a playbook. An integration run on isolated data. Then, after owner approval only, a smoke test on the controller. | Acceptance criteria of issue #41, checked one by one. Review before any merge or deployment. |

## Extensibility: registry-driven reporting

Future playbooks must appear correctly in the viewer without changes to the
web application's code. The mechanism builds on the existing registry
(`sakura_report_registry.py`, RF-02), which stays the only source of field
definitions. It is not a second, independent catalogue.

### What the registry already provides

For every one of the 43 playbooks, the registry records:

- a category, an adapter and the `controlled` flag;
- typed fields (`count`, `percent`, `integer`, `text`, `texts`, `bool`,
  `ports`) and constrained dynamic keys (paths, units, endpoints);
- the fields required for an OK result;
- the schedule allow-list.

Every run stores `metric_contract_version`. A test already keeps the registry
equal to the `playbooks/` directory, and `validate_operation` rejects whole
events with unknown keys or wrong types before storage. The assessment
already produces `check.error`, `check.warning` and `measurement.incomplete`
for any registered check. The prototype's generic renderer
(`prototype/js/checks.js`) is driven by the same exported field list.

### 1. Automatic discovery

The web application reads `CHECKS` at start-up. Every registered playbook
resolves to either a dedicated renderer or the generic renderer, and a test
fails if one resolves to neither. Discovery is not configured anywhere else.
There is no list of playbooks in routes, templates or JavaScript.

### 2. Declarative presentation in the same entry

`operation(...)` accepts an optional `display=` block. It is stored on the
same `Check` as a new, frozen field. `fields` and `patterns` keep their
current shape, so existing consumers are untouched.

```python
operation("redis-diagnostyka", "application",
          counts=("Connected clients", "Used memory bytes"),
          percents=("Memory used percent",), texts=("Role",),
          required=("Connected clients", "Memory used percent", "Role"),
          display=Display(
              title="Redis",
              fields={
                  "Connected clients": Field("Connected clients", unit="count"),
                  "Used memory bytes": Field("Used memory", unit="bytes", format="bytes"),
                  "Memory used percent": Field("Memory used", unit="%", thresholds="memory"),
                  "Role": Field("Role"),
              },
              stats=("Memory used percent", "Connected clients"),
              charts=(Chart("bullet", "Memory used percent",
                            question="Is Redis memory within the thresholds?"),
                      Chart("bar", "Connected clients",
                            question="How many clients does each host have?")),
          ))
```

The declarations are closed vocabularies, checked when the registry loads.
Units and formats come from the catalogue in section 2a. Chart types are only
the accepted forms from `DESIGN.md` 5a: `bar`, `stacked`, `bullet`,
`histogram`, `heatmap`, `scatter`, `state`. Threshold policies are names
defined in the assessment rules (section 4), never numbers written in a
display block.

### 2a. Unit and format catalogue

The catalogue is one versioned table in `sakura_report_registry.py`. It lives
next to the field definitions it serves. Each unit states:

- its dimension;
- the source units a producer may emit;
- the registry value kinds it accepts;
- how it scales;
- how it is formatted in tables, tooltips and axes;
- which statistics and chart types make sense for it.

The catalogue is extensible only by a reviewed code change that adds an entry
and its tests. A display block cannot invent a unit.

**New value kinds (contract v2, additive).** The current kinds stay as they
are. These are added, each with a strict validator:

| Kind | Accepts |
|---|---|
| `decimal` | Finite int or float within declared bounds. No NaN or infinity. |
| `ip` | IPv4 or IPv6 address, normalised with `ipaddress`. Scope IDs are rejected. |
| `version` | `SAFE` text matching a version pattern, at most 64 characters. |
| `timestamp` | ISO 8601 with a time-zone offset, from the year 2000 to the present plus one day. |
| `enum` | One value from a list declared on the field. |

**Units:**

| Dimension | Unit ID (source units) | Kinds | Scaling | Table and tooltip | Statistics | Charts |
|---|---|---|---|---|---|---|
| Percentage | `percent` (0 to 100) | percent, decimal | none | `88.6%`, 1 decimal | min, max, mean, count above policy | bar, bullet, histogram, heatmap, scatter |
| Capacity | `bytes`, `KiB`, `MiB`, `GiB` | count, decimal | IEC ×1024 up to PiB | `1.4 GiB`, 3 significant digits | min, max, sum | bar, bullet (with declared capacity), histogram |
| Duration | `ms`, `s`, `min`, `h`, `d` | count, integer, decimal | ms → s → min → h → d | table: `3 d 4 h`; axis: one unit | min, max | bar, histogram |
| Days remaining | `days_remaining` | integer | none | `12 d`, negative as `−3 d` | min | bar |
| Temperature | `celsius` | decimal | none | `61.5 °C` | min, max | bar, bullet |
| Data throughput | `B/s` (IEC ladder), `bit/s` (SI ladder ×1000 up to Tbit/s) | count, decimal | as noted | `94.2 Mbit/s` | min, max, mean | bar, histogram |
| Frequency | `Hz` | count, decimal | SI ×1000 up to GHz | `2.40 GHz` | min, max | bar |
| Count | `count`, with an optional noun (`packages`, `sockets`) | count | compact on axes only (`12k`) | exact with grouping (`12,483 packages`) | min, max, sum | bar, histogram, stacked |
| Rate | `per_s`, `per_min` | count, decimal | compact on axes | `1.2k/s` | min, max, mean | bar |
| IOPS | `iops` | count, decimal | compact on axes | `3,420 IOPS` | min, max, mean | bar, histogram |
| Load average | `load` | decimal | none | `2.37`, 2 decimals. The per-CPU figure needs two fields and comes with the view model (stage 2) | min, max | bar |
| Points | `points`, with a declared `min` and `max` (for example a hardening index 0 to 100) | count, decimal | none | `72 / 100` | min, max | bar, bullet |
| Version | `version` | version, text | none | monospace, as recorded | none | table only |
| Date and time | `timestamp` | timestamp | none | `14 Dec 2026, 05:40` (Europe/Warsaw), ISO in a tooltip | earliest, latest | table only (the report timeline is a fixed view) |
| Text | `text`, `list` | text, texts | none | as recorded, lists as items | none | table only |
| Logical | `bool`, with declared labels (`Applied` / `Not applied`) | bool | none | the declared label, never colour alone | count true, count false | state |
| Status | `status`, with a declared enum and optional state mapping | enum, text | none | the declared label | count per value | state, stacked |
| IP address | `ip` | ip, text | none | compressed form, monospace | count distinct | table only |
| Port and endpoint | `port`, `endpoint` | ports, text | none | monospace | count | table only |

**Scaling and consistent formatting:**

- **One formatter.** A single formatter in Python formats tables, tooltips,
  data tables and chart axes. The server sends charts the chosen display unit,
  its factor and the number of decimals, so the JavaScript only multiplies and
  appends the label. Formatting rules are never duplicated in JavaScript.
- **One unit per column, axis and statistic tile.** The unit is chosen from
  the largest absolute value, so values in one column stay comparable. A table
  never mixes `512 MiB` and `1.2 GiB`.
- **Precision.** Three significant digits after scaling, or the unit's fixed
  decimals. If rounding would make a value look equal to a threshold it has
  not reached, the formatter adds one decimal. Comparisons always use the raw
  value.
- **Exact values.** The data table shows the scaled value with the exact
  recorded value and source unit in its accessible text and tooltip, so
  scaling never hides the evidence.
- **Conventions.** English formatting: `.` as the decimal point, `,` for
  grouping, a true minus sign, a non-breaking space between number and unit.
  Times are shown in Europe/Warsaw.
- **Missing values.** A missing value is "No data" and `NA` is "Not
  applicable". Neither is ever drawn as zero or included in a statistic, and
  the tile says how many hosts were excluded.

**Thresholds come only from a declared policy.** A unit never implies a
threshold, a direction or a colour. A policy is defined in the assessment rules
(rules v4, D7) as:

- a name;
- a unit;
- a direction: `higher_is_worse`, `lower_is_worse` or `outside_range`;
- warning and high levels;
- the rule it feeds.

A display block may reference a policy by name. When no policy is declared:

- charts use the neutral data colour, with no bands, no amber or red, and no
  "above threshold" wording;
- statistics show only min, max and similar values;
- findings come only from the producer status and the existing generic rules.

Where a policy would be needed to read the data safely (for example
`days_remaining`), a chart without one falls back to the table.

- **Category** is the existing registry category, so a new playbook lands in
  the right Results area and chart group without further declaration.
- **Pattern fields** get a label template, for example `"Disk {match}"`.
- **Labels and questions** must pass the registry's `SAFE` character check
  and a length limit.

### 3. Universal rendering

- **Kind-based defaults** apply when a playbook declares no `display`. They
  are always neutral: no bands, no warning colours.
  - `percent`: a neutral bar per host, highest first;
  - `count`, `integer` and `decimal`: a neutral bar per host, with unit
    `count`, or the unit recognised from a registered suffix (` MiB`,
    ` bytes`, ` seconds`, ` percent`);
  - `bool`: a state grid with Yes and No;
  - `text`, `texts`, `ports`, `ip`, `version`, `timestamp` and `enum`: table
    only.
- **Statistics** are tiles for the fields listed in `stats`. Each tile shows
  the minimum, maximum, or count of hosts above a threshold, computed only from
  recorded values. Missing values are listed and never counted as zero.
- **Every declared chart** gets the accepted chart behaviour: a data table, an
  accessible summary, keyboard readout, links to the measurement, the 20-row
  cap with its note, and host scope.
- **The server** turns declarations into a chart spec (JSON embedded in the
  page). The JavaScript has one builder per chart type and never branches on a
  playbook name. Templates render the generic check block. Routes do not
  change.

### 4. Rules, thresholds, findings and recommendations

- **Findings come from the assessment as today.** The existing generic
  findings already cover a new playbook: `check.error`, `check.warning`,
  `measurement.incomplete` and `execution.*`.
- **Optional threshold rules.** A field may declare `policy="<name>"`. The
  policy is defined in `sakura_report_rules.py` with its unit, direction,
  warning and high levels, `rule_id`, title and deterministic recommendation
  (section 2a). A single generic rule, `metric.threshold`, then emits findings.
  This arrives with rules v4 and D7. Saved assessments are never recalculated:
  a report keeps the findings, rules version and thresholds it was saved with.
- **Rule titles** of declared rules come from the declaration. The UI keeps
  its `rule_id → title` map only for existing rules. Unknown IDs still fall
  back to the raw ID.
- **Thresholds** shown in charts follow stage 0 (D7). They are either stored in
  the assessment or read from the table for the report's `rules_version`, and
  never from the current registry for an old report.

### 5. Dedicated renderers (optional)

- **Registration.** A dedicated renderer is registered in the web module by
  playbook name. It exists for reports whose meaning is not a set of
  independent fields: TLS endpoints, the updates audit with overlapping
  categories, package delta and Before/After.
- **Limits.** It receives the same allow-listed data as the generic renderer,
  so it cannot show more. It may replace the generic table, and it may add
  charts only from the accepted chart types.

### 6. Safe fallback

| Case | What is shown |
|---|---|
| Registered playbook, no `display` | Kind-based defaults. Labels are the registered field names, units come from the kind. |
| Registered field without a `display` entry | Shown in the table with kind-based formatting. |
| Value that fails validation (old or tampered file) | Not published. The check shows "n measurements withheld: not valid for the registered contract", without keys or values. |
| Playbook not in the registry | Execution state, hosts and counts only: "This check is not registered for display." No metric key or value is published or rendered. |
| Invalid `display` declaration | Fails the registry self-check test. At run time the view falls back to the kind-based table and logs the declaration error without data. |

### 7. Compatibility and versioning

- **Version history.** Field definitions are append-only. Each field records
  `since=<contract version>`. A retired field keeps its definition with
  `retired=<version>`, so older reports still validate and display. Changing a
  field's kind requires a new key.
- **Bumping the version.** `VERSION` in the registry (written to every run as
  `metric_contract_version`) rises when fields are added. Publication and the
  view use the definitions valid for the run's recorded version.
- **Older reports.** Runs without a version, and legacy adapters, keep their
  fixed adapters. Presentation-only changes (labels, charts) do not change the
  metric contract and apply to old reports too.
- **Snapshot test.** A test stores a snapshot of every version's field kinds
  and fails if an earlier version changes.

### 8. Adding a typical playbook

The change touches only:

1. `playbooks/<name>.yml`, emitting operation events;
2. its `operation(...)` entry, with optional `display`;
3. synthetic fixtures for its tests;
4. optionally, a threshold rule declaration.

It never touches routing, HTML templates or JavaScript. A CI guard compares
the files a change touches when it adds only registry entries. Read-only
playbooks still need the existing review before they enter a schedule. The
registry still grants no execution rights.

### 9. Documentation for playbook authors (`docs/REPORTING-PLAYBOOKS.md`)

1. The operation event contract: `type`, `host`, `status`, `metrics`, and the
   five states and their meaning.
2. Choosing field kinds, units and keys. `SAFE` characters, limits, and
   dynamic keys through patterns.
3. Required fields for OK, and when to return `NA` or `UNKNOWN` instead of a
   guess.
4. The `display` block: labels, units, formats, statistics, charts. A worked
   example and the closed vocabularies.
5. Threshold rules and recommendations: deterministic, never automatic
   remediation, and the rules-version bump.
6. Data that must never be emitted: secrets, raw output and `no_log` content.
7. A checklist: registry self-check, fixtures, the stage 9a test pattern, and
   a screenshot in both themes.

### Test suites added by stages 1, 1a and 9a

**Compatibility:**

- All 37 review fixtures, the 2 scale reports and the repository's legacy
  test reports publish and render.
- Assessments stored with rules v1 to v3 are shown as stored and never
  recalculated (a byte comparison of the `assessment` block before and after
  publication).
- Runs without `metric_contract_version`, and with version 1, validate against
  their own definitions. A run with a future version is withheld as "contract
  not known" rather than guessed.
- History snapshot: no field kind of an earlier contract version changes or
  disappears, and retired fields still validate their versions.
- Adding the v2 value kinds leaves every v1 event's validation result
  unchanged (all repository fixtures and tests).

**Extensibility:**

- Every registered playbook resolves to the generic renderer or a dedicated
  one.
- The stage 9a playbook renders with and without `display`.
- Every catalogue unit formats and scales by a table-driven test: boundaries
  such as 1023 B, 1024 B and 1 PiB; 59 s, 60 s and 86,400 s; negative days;
  load with and without a CPU count; IPv6 compression; time zones.
- Tables and chart specs share one formatter (the same strings for the same
  values).
- A chart without a policy has no bands or warning colours.
- A policy with `lower_is_worse` and one with `outside_range` produce the right
  findings and bands.

**Security:**

- Unregistered field keys, unregistered playbooks, values of the wrong kind,
  NaN, infinity, out-of-range numbers, invalid IPs (including scope IDs), oversized
  text, characters outside `SAFE`, and keys matching no pattern are rejected
  at collection and again at publication. A test searches the published file,
  the HTML and the chart specs for the rejected key and value and finds
  nothing.
- Invalid presentation declarations fail the registry self-check, and at run
  time fall back to the neutral table with a data-free log line. Covered
  cases:
  - an unknown unit, format, chart type or policy;
  - a unit incompatible with the field kind, or a policy whose unit differs
    from the field's unit;
  - a disallowed statistic, such as the sum of percentages;
  - a display entry for an unregistered field;
  - a label or question outside `SAFE` or too long;
  - HTML or a script in a label;
  - a pattern label template with an unknown placeholder;
  - duplicate charts;
  - more charts than the per-check limit.
- Path traversal and symlinks in the publication directory; files that are
  oversized, truncated or not JSON; duplicate report IDs; a report ID that does
  not match its file name.
- Publication never follows links outside its directory and writes files with
  mode 0640 and directories with 0750. A failed publication leaves no partial
  file.

### Acceptance test: a new playbook without front-end changes

A test-only playbook, `sakura-demo-metrics.yml`, is registered through a
test-scoped registry overlay. It declares:

- a percent field with a threshold policy, a count field, a byte field with
  the `bytes` format, a text field and a path pattern;
- two statistics;
- a `bullet` and a `bar` chart.

The test then:

1. builds fixture events for 6 and 40 hosts, including one host above the
   threshold, one `UNKNOWN` host, one unreachable host and one event carrying
   an unregistered metric;
2. runs the real pipeline: `validate_operation`, `stamp`, `assessment`,
   publication, view model, HTTP render with an authenticated test session;
3. asserts on the server HTML that the check appears in its category with the
   declared title, labels and units, formatted values and both statistic
   tiles with the expected numbers;
4. asserts that the threshold finding appears in Requires attention, linked
   to its measurement, with its recommendation, and that the `UNKNOWN` host
   is listed and not counted as zero;
5. asserts on the embedded chart specs that exactly the two declared charts
   exist, with the declared types, fields and threshold bands, the 20-row cap
   at 40 hosts and complete data tables;
6. in Playwright, asserts that both charts render, keyboard readout works, a
   mark opens the measurement, axe reports 0 violations, and no script errors
   occur in either theme;
7. asserts that the event with the unregistered metric was rejected, and that
   neither its key nor its value appears in the published file, the HTML or
   the chart specs;
8. asserts that the change set of the test fixture touches no file under the
   web module's routes, templates or static JavaScript (CI guard).

Removing the `display` block must still pass, with kind-based defaults.

## Stage 2 as built: view model

`sakura_reports_view.build(projection)` takes one published projection and
returns a plain JSON-serialisable dict: verdict, finding groups, results by
check with per-host values, matrix, coverage, execution and timeline,
Before/After, and the visual summary (groups, figures with rows, table, cap,
bands and missing hosts, and statistic tiles). It never recalculates an
assessment and reads threshold levels only through `rules.policy_for`, so a
rules v4 report shows the levels it stored and v1 to v3 reports the frozen
history table. Reports without an assessment have no levels.

Comparison with the accepted prototype. `design/sakura-reports/tools/extract_view.js`
loads the prototype with Playwright and writes what it shows for every
fixture to `tests/data/prototype-view/`. `tests/test_reporting_view.py`
compares on structure and numbers, not strings:

- equal: hosts, highest finding, coverage, report kind and title, every host
  and check pair state, verdict counts and coverage legend, finding groups
  (order, title, where, recommendation, rows), check blocks (open rule,
  problem, tallies), Before/After pairs, chart groups and which open, and the
  generic charts (severity donut, areas pie, findings per host, state per host
  and per check, filesystem histogram, execution timeline) including tables
  and cap notes;
- same values: every registry-driven chart (memory, filesystems, CPU, uptime,
  TLS days, archive size, legacy root, Before/After status and durations);
- reviewed digest: `tests/data/view-golden.json`, regenerated with
  `SAKURA_UPDATE_GOLDEN=1` after a deliberate change.

Deliberate differences from the prototype:

- numbers come from the single formatter of section 2a, so `92%` becomes
  `92.0%` and `1022 B` in a MiB column becomes `0.001 MiB` (a non-zero value
  is never shown as zero);
- every ranking chart sorts worst first and caps at 20 (the prototype kept
  host order for CPU);
- chart questions come from the registry declarations;
- finding values add a declared critical level after warning and high;
- figures whose meaning is not a set of independent fields (load per CPU,
  memory and disk scatter, listening ports, update counts and coverage, held
  packages, package delta, failed units, archive verification) are left to the
  stage 8 dedicated renderers and listed in the test;
- kind-based defaults chart only measured quantities (percent, bytes,
  durations and similar units) recorded on two or more hosts, in a closed
  "Other recorded values" group. Plain counts and codes, such as an HTTP status,
  stay in the table until a `display` block declares a chart, so a status code
  is never drawn as a magnitude.

Review fixes (PR #47, tested in `tests/test_reporting_view_edges.py`):

- **Category values:** declared `state` and `stacked` charts of bool, enum
  and status fields count and list category values in host order, with
  declared labels; nothing is sorted numerically.
- **Repeated runs:** a playbook run more than once for a host keeps one row,
  label and anchor per run (`m-<check>--<host>--<run_id>`). The pair shows the
  worst state with every run listed. Duplicate events of one host in one run
  are ambiguous and shown as missing, never as the first value.
- **Before/After:**
  - NA stays "Not applicable" and is not placed on the OK to Error scale.
  - Duplicate phase records are ambiguous and not compared.
  - "All After checks passed" needs one OK After record for every pair.
- **Units:** values convert to their unit family's base before aggregation and
  comparison (ms and s, bytes and GiB). Other families, such as B/s and
  bit/s, are excluded and listed, never mixed. Stored levels convert with the
  values.
- **Groups and tiles:** a group with statistic tiles and no chart is shown.
- **Threshold counts:** `above` reports flagged, assessed, not assessed and
  missing separately.
- **Ranking:** rankings follow the stored policy direction: lowest first for
  `lower_is_worse`, furthest outside the warning range for `outside_range`.
- **Performance:** registry and policy lookups are memoised per build. 400
  hosts in 3 runs build in about 0.3 s, and all 39 fixtures in under a second.
  The view model of every fixture keeps its values, levels, states and findings
  after the contract and policy changes of `HistoricalMeaningTests`.

## Stage 3 as built: web skeleton

The package `sakura_reports_web/` is documented in its `README.md`. In short:

- **Fail-closed start.** The viewer starts only with:
  - a private TOML configuration;
  - a loopback listen address;
  - named allowed hosts;
  - a publication directory that the viewer can read but not write;
  - an implemented sign-in method.

  No sign-in method exists before stages 4 to 6, so the viewer cannot start
  yet. `create_app` refuses to build without an authenticator.
- **No anonymous access.** Every report route asks the authenticator first, so
  a signed-out visitor is redirected to sign-in and learns nothing about which
  IDs exist.
- **Reading reports.** Reports are read only from
  `<publication_dir>/<id>.json`, after ID validation. Files are opened without
  following links and checked again, including a re-projection that must give
  identical data.
- **Errors.** Missing or malformed IDs give 404, `<id>.removed` gives 410, and
  a file that fails validation gives 500 "Report cannot be shown". All are
  HTML.
- **No JSON routes.** The OpenAPI schema and docs are switched off.
- **Headers.** A strict CSP and the other security headers are sent on every
  response, including errors and static files.
- **Static assets.** IBM Plex and the reviewed ECharts bundle are served
  locally, with their licences.
- **Dependencies.** The viewer has its own venv, built from hash-pinned locks.
  Licences are checked by tests and vulnerabilities by `pip-audit` in a
  separate CI workflow. The controller suite checks that no controller module,
  installer or playbook imports or installs the viewer.

Review fixes before merge (PR #48):

- **Censored reports.** Re-projection accepts publication's own
  withheld-metrics markers in a `published=True` mode that only the viewer
  uses. Reports with withheld events, metrics, notes, titles, recommendations,
  policies and Before/After measurements read back unchanged.
- **Withheld counts.** `withheld` must have exactly the keys of publication
  format 1, with integer values, and may not count fewer values than the file
  shows.
- **Directory and files.** The directory and its files are checked at start
  and on every read:
  - the directory's owner (`publication_owner`), group (`publication_group`)
    and mode, and its parents;
  - the identity of the directory, so a replaced one is noticed;
  - each file's owner, group and mode `0640`;
  - that a file does not change while it is read.

  The viewer must not run as root or as the publishing account, and it must
  not be able to write the directory.
- **Allowed hosts.** Wildcards anywhere and invalid host names are refused.
- **Errors and logs.** A fixed 500 page with all headers is the answer to any
  unhandled exception. Only the exception type is logged.
- **Configuration types.** A value of any wrong TOML type is a refusal to
  start, never a crash.
- **Concurrency.** Reading waits for publication's brief second link.

## Stage 4 as built: local accounts and CLI

Documented in `sakura_reports_web/README.md` ("Local accounts"). In short:

- **Storage.** SQLite at `<data_dir>/accounts.sqlite3`. `data_dir` is a new,
  required setting, kept apart from `publication_dir`. The directory has mode
  `0700`, and the database and its `-wal`, `-shm` and `-journal` files have
  mode `0600`. All are owned by the service account and checked on every open
  and after every change.
- **Passwords.** Argon2id (argon2-cffi 25.1.0, 64 MiB, t=3, p=4). 8 to 1024
  characters and a local list of common passwords. There are no
  default accounts, no self-registration, no administration page and no
  roles: every account can only read published reports.
- **CLI.** `sakura-reports user add|list|passwd|disable|enable|delete`.
  Passwords are read twice from the terminal without echo, never from
  arguments, pipes or the environment. Usage errors never echo the command
  line, and the command refuses to run as root.
- **Transactions and audit.** Each change and its audit entry are committed in
  one transaction. Refused attempts are audited. No entry holds a secret.
- **Prepared for stage 5.**
  - `session_epoch` moves forward on a password change and on disable, so
    sessions end then. Deleting an account removes its row, and IDs are never
    reused, so its sessions end too.
  - `AccountStore.session_valid` checks a session against these.
  - `AccountStore.verify` does the same work on every failure.
- **Fail-closed.** The viewer still refuses to start: `local` sign-in is not
  available until stage 5.
- **New dependencies.** argon2-cffi 25.1.0 brings argon2-cffi-bindings 26.2.0
  (MIT), cffi 2.1.1 (MIT-0) and pycparser 3.12 (BSD-3-Clause). All are pinned
  with hashes, and pip-audit reports no known vulnerabilities.

Review fixes before merge (PR #49):

- **Password policy.** 8 to 1024 characters; the owner set the minimum to 8.
  Pass phrases and Unicode are allowed, and a local list of common and
  context-specific passwords is checked. There are no composition rules and
  no expiry.
- **`verify()`.** It re-reads the account after Argon2id and returns the exact
  ID and epoch it checked. Deterministic race tests change the account while
  the hash is being computed.
- **Schema.** The full stored SQL is compared, not only `schema_version`.
- **Paths.** The SQLite URI is %-encoded. `data_dir` and every parent up to
  `/` are checked.
- **Concurrency.** Concurrent first initialisation is tested with threads and
  with processes, and concurrent account operations with threads.
- **Audit.** Refusals and cancellations are audited.
  `sakura-reports user audit --limit N` reads the log and nothing else.

## Stage 5 as built: local sign-in and sessions

The viewer can now start: `auth.methods = ["local"]` with a usable account
database. Details are in `sakura_reports_web/README.md`, section "Sign-in and
sessions (stage 5)".

- **Server-side sessions.** The ID is 32 random bytes (`secrets`). The
  `sessions` table stores only its SHA-256 digest. The cookie is
  `__Host-sakura_session` with `Secure`, `HttpOnly`, `SameSite=Lax` and
  `Path=/`, and no `Domain`. A new ID is issued at every sign-in, and an ID
  the server did not issue is never adopted.
- **Lifetime.** The defaults are 30 minutes idle and 12 hours in all,
  configurable in `[sessions]` (`idle_minutes` 5 to 240, `max_hours` 1
  to 24).
- **Checked on every request.** Every protected request reads the session
  and the account again: same ID, name and `session_epoch`, still enabled,
  within both limits. A password change, disable, delete or delete-and-recreate
  ends the session at its next request, with the notice "Your access has
  changed".
- **CSRF.**
  - The sign-in form carries an HMAC of a `__Host-sakura_login` cookie, and
    the sign-out form an HMAC of the session ID.
  - `Sec-Fetch-Site` must be `same-origin`. An `Origin` other than `null`
    must name an allowed HTTPS host. The body must be a small URL-encoded
    form with no repeated or unknown fields.
- **Open redirect.** `next` keeps only `/reports` or `/reports/<valid id>`,
  both on the form and after sign-in. A deep link returns to its report.
- **Brute force and Argon2id cost.**
  - 5 failures for one name in 15 minutes pause that name for 5 minutes.
  - 20 failures from one address in 15 minutes pause that address for 15
    minutes.
  - While paused, no password is checked. Keys are stored as digests.
  - At most `auth.max_concurrent_hashes` (default 2) Argon2id runs at once.
- **One message for a wrong password, an unknown account and a disabled
  account.** Each costs one Argon2id verification.
- **Sign-in log.** `login_events` records signed in, failed, rate limited,
  busy, signed out, expired and revoked, with the client address. It records
  no password, session ID or attempted unknown name.
- **Reverse proxy.** `X-Forwarded-For` is read only from peers listed in
  `proxy.trusted`, taking the right-most address that is not a proxy.
- **Fail-closed.** If the account database is unsafe, missing, has a wrong
  schema or raises an SQLite error, the response is 503 "Sign-in
  unavailable", and the viewer does not start.
- **Schema version 2.** A stage 4 database gains the three tables in one
  transaction the first time it is opened for writing (the viewer's start
  does this).
- **Ready for stage 6.** Sessions carry a `method` (`local` or `oidc`) and a
  `subject`. OIDC sign-in will create the same sessions. Until then, `oidc` in
  `auth.methods` is refused, and the page shows no SSO button.
- **Tests.** `tests_web/test_sessions.py` covers cookies, digests, fixation,
  CSRF, cross-site posts, form parsing, the redirect target, identical
  messages, throttling, the hash limit, idle and absolute expiry, revocation
  (including a change during sign-in), the sign-in log, fail-closed cases,
  migration, the proxy rules and the configuration. It also has concurrency
  tests for parallel sign-ins and requests racing a password change.

### Review fixes before merge (PR #50)

1. **Parallel attempts.** Each attempt reserves a place in one write
   transaction before any password is checked. The pause is checked again
   after the Argon2id wait and before the session is created.
2. **Pauses.** `locked_until` only grows. No parallel failure, success or
   new window shortens or removes a pause.
3. **Headers.** A form post with neither `Origin` nor `Sec-Fetch-Site` is
   refused. `Origin: null` is accepted only with `Sec-Fetch-Site:
   same-origin`, and the form token is always required.
4. **Exact origin.** The new required setting `public_url` gives the scheme,
   host and port. Any `Origin` other than `null` must equal it exactly.
5. **Token format.** Form tokens are checked as 64 hex characters before the
   comparison. Malformed values never cause a 500.
6. **Cleanup.** Bounded batches of 500 rows run at start, in a background
   thread every 60 seconds, and during requests at most once a minute. They
   cover ended sessions, reservations, throttle rows and the 180-day log.
7. **Previous session.** A successful sign-in deletes the session the
   browser presented.
8. **Expiry.** One rule for requests and cleanup: `now >= last_seen + idle`
   or `now >= created_at + max`. Boundary tests cover both limits.
9. **Tests.** Deterministic tests use a gated hasher (parallel attempts,
   a pause set while waiting or hashing, crash and busy release, expiring
   reservations), bounded and background cleanup, boundaries, previous
   sessions, the exact origin and malformed tokens.

## Stage 6 as built: Keycloak sign-in

Details are in `sakura_reports_web/README.md`, section "Keycloak sign-in
(stage 6)". The Keycloak side (client, role, mapper, secret file) is in
`docs/keycloak-setup.md`. No Keycloak is configured by this repository.

- **Flow.** OpenID Connect Authorization Code with PKCE `S256` and a
  confidential client `sakura-reports` (`client_secret_basic`). `state`,
  `nonce` and the verifier stay on the server for 10 minutes, are used once,
  and are bound to the browser by the `__Host-sakura_oidc` cookie. The
  redirect URI is fixed to `public_url` + `/auth/oidc/callback`. The target
  after sign-in is stored on the server and checked like `next`.
- **Library.** PyJWT 2.15.1 with cryptography 51.0.1 (MIT; Apache-2.0 OR
  BSD-3-Clause) for JWS validation and the JWKS. Discovery and the token
  endpoint use the standard library with TLS verification, no redirects,
  1 MiB and 5 seconds. Both locks pass `pip-audit` in strict mode.
- **Validation.** Signature (asymmetric algorithms only), issuer, audience
  and `azp`, `exp`, `iat`, `nonce`, `sub`; the issuer and the origin of every
  discovered endpoint; key rotation through the JWKS (cached 5 minutes,
  unknown `kid` refetch at most every 30 seconds).
- **Authorisation.** The client role `sakura-reports-viewer` in the ID
  token, checked on the server at sign-in and again every
  `oidc.recheck_minutes` (owner decision: 5 by default, 1 to 60) with the
  refresh token. A removed role, a disabled account, an ended Keycloak
  session or any failed check ends the session at that check (fail-closed).
  Local sign-in and local sessions never depend on Keycloak.
- **Configuration.** `auth.methods` may be `local`, `oidc` or both. The
  `[oidc]` section is required with `oidc` and refused without it. The
  client secret lives in its own file (`0600`/`0400`, owner root or the
  service account, no link); a bad file stops the start.
- **Shared sessions.** One `sessions` table and one cookie for both methods.
  `oidc` sessions have no `user_id`, keep the token `sub` as `subject`, and
  their refresh token in `oidc_sessions`. Local and Keycloak identities are
  never linked.
- **Sign-out** ends the viewer session; the Keycloak session stays
  (documented). Logging out of Keycloak ends the viewer session at the next
  check.
- **Schema version 3.** `oidc_requests`, `oidc_sessions`, and the sign-in
  log outcomes `no_role` and `sso_failed`. Versions 1 and 2 upgrade in one
  transaction.
- **Tests.** An isolated HTTPS identity provider in `tests_web/oidc_idp.py`
  with keys generated per run. It covers the whole flow, a return to the
  report, PKCE, every invalid-token case (signature, unknown or retired key,
  HS256, `none`, issuer, audience, `azp`, expiry, nonce, missing `sub` or ID
  token), discovery strictness, replayed, foreign and expired states, key
  rotation, role removal, a disabled account, an ended Keycloak session, an
  unreachable provider with local sign-in still working, parallel requests
  sharing one check, identity separation, the secret file and the
  configuration.

### Review fixes before merge (PR #51)

1. **Methods turned off.** A session whose method is not in `auth.methods`
   ends at its next request, and cleanup removes such sessions.
2. **Parallel checks.** One check per session under a lock; a failed check
   (role removed, provider down, invalid token, disabled account) deletes
   the session and records the reason before the lock is released. Waiting
   requests get that result.
3. **Refresh against sign-out and expiry.** After the refresh, the session is
   read again in the transaction that stores the new refresh token
   (compare-and-set on the old one). Signed out, expired, cleaned up or
   refreshed elsewhere means access refused and nothing written back.
   Sign-out itself never waits for or needs the provider.
4. **Key set download.** `PyJWKClient.fetch_data` is replaced by the
   provider's guarded client (HTTPS on the issuer's origin, verified, no
   redirects, 1 MiB, 5 s per read, 10 s per response). PyJWT still selects
   keys and verifies signatures.
5. **Bound to the settings.** `oidc_sessions.settings_hash` (issuer,
   client ID, required role); a change ends earlier sessions without a call
   to the provider.
6. **Files.** The secret file must also have one link only and sit in
   directories no other account can change. The database and its `-wal`,
   `-shm` and `-journal` files keep the stage 4 checks (0600, owner,
   0700 directory). The guide covers refresh tokens in backups.
7. **Least privilege.** The guide turns "Full scope allowed" off and keeps
   the client's roles to `sakura-reports-viewer`.
8. **Real Keycloak.** `tests_web/keycloak-live.sh` and the CI job `keycloak`
   run the flow against Keycloak 25.0.6: the role mapper in the ID token,
   PKCE and redirect URI enforcement, refresh with rotation, role removal,
   a disabled user, ended Keycloak sessions.
9. **Tests.** Gated-refresh concurrency tests and regression tests for each
   point above.
10. **SQLite WAL switch.** CI showed a rare "database is locked" from the
    concurrency tests. The cause: `PRAGMA journal_mode = WAL` needs an
    exclusive lock and SQLite returns at once, without its busy handler,
    when another connection opens the file. The mode is now read first (it
    is stored in the file) and the switch retried for up to 10 seconds.
    Reproduced locally (6 of 60 rounds of 8 parallel first opens, Python
    3.12, two cores), none after the fix in 180 rounds.

## Stage 7 as built: report list

`/reports` is the production list, rendered by Jinja2 from an in-memory
index (`sakura_reports_web/listing.py`). Details: `sakura_reports_web/README.md`,
"Report list (stage 7)".

- Index: from `ReportStore` only (directory checks, then full re-validation
  of each file). Cached per file by inode, size and times; built in the
  background at start; refreshed by requests every 5 seconds; fail-closed on
  an unsafe directory. Keeps no measurement value, output or path.
- Query: search over title, ID, target, hosts, checks and their names;
  filters for status, highest finding and type; order newest, oldest or
  highest finding; 25 per page with a windowed pager. Malformed parameters
  fall back to the defaults.
- States: empty, no match, loading, damaged files counted, unreadable
  directory (503).
- Markers: "Historical format" (report format 1), "Partial" (a planned check
  not run, or a host failed or unreachable), "Not assessed".
- Themes: light, dark and automatic (system), with a three-state toggle.
  Everything except the toggle and the immediate filter works without
  JavaScript.

### Review fixes before merge (PR #52)

1. The publication directory is checked on every list request, before a
   cached list is returned; unsafe, missing or replaced gives 503.
2. The refresh lock is taken once and held through the refresh
   (`_refresh_locked`); a recorded-lock test checks the order.
3. "No published report could be read" when every file failed validation,
   apart from "No reports published yet".
4. Custom profiles get their own type ("Custom profile"), filter and search
   terms; built-in types follow the profile registry (tested both ways).
5. Commands in messages: `sakura reports run health --target linux`; the
   non-existent `sakura-reports status` is gone. A test parses every command
   shown in a template or module with the real `sakura` and
   `sakura-reports` parsers.
6. A visible "Search" button beside the search field; it also applies the
   selects without JavaScript.
7. Regression tests for each item (`ReviewFixTests`).

### Compared with the approved prototype

Same layout, classes and tokens. The browser suite measures 17 components
(top bar, title, panel, toolbar, inputs, table head, row title and subline,
status tags, severity, pager) in the prototype and the viewer, in both
themes, and requires equal computed styles. Deliberate differences:

| Prototype | Viewer | Why |
|---|---|---|
| 15 reports per page | 25 | The stage 7 requirement. |
| Theme toggle with two states (light, dark) | Three states: automatic, light, dark | Automatic (system) theme was required; it is also what applies without JavaScript. |
| No search button; filters apply as you type | A visible "Search" button beside the field (it also applies the selects without JavaScript); with JavaScript, selects apply at once | The list must work without JavaScript, a page reload per keystroke would move the focus, and the owner asked for a clear search button. |
| No markers on rows | "Historical format" and "Partial" tags, with a legend | Required: clear marking of historical, partial and not assessed reports. |
| Kind from the prototype's index ("Maintenance") | Kind from the view model ("Maintenance with application checks") | One source with the report page. |
| Order select 30 px high on phones | 44 px | Minimum touch target. |
| Error state keeps the filters | Error state hides the filters | Filters cannot work when nothing could be read. |

Screenshots of both themes: CI job `browser`, artifact
`report-list-screenshots`; also attached to the stage 7 pull request.

## Stage 8 as built: report view

`/reports/<id>` renders every accepted section on the server from the view
model; details in `sakura_reports_web/README.md`, "Report view (stage 8)".

- Registry-driven: one generic renderer for every registered playbook, with
  labels, units, order, statistics and declared charts from the registry.
  Dedicated renderers (`renderers.DEDICATED`, by playbook file name) cover
  the checks deferred from stage 2: updates audit, package delta and
  maintenance, listening ports, CPU and memory with disk and inode gauges,
  backup verification, TLS, SSH, Wazuh, Docker, application diagnostics,
  systemd, mounts and configuration integrity. They read the same
  allow-listed data; any value they do not place is listed under "Other
  recorded values", so a newly registered field appears with no code change.
- The view model now carries, per value, its kind, declared levels,
  direction and severity, and per row the allow-listed adapter records
  (health, updates audit, package delta, maintenance, services) and the
  execution facts (unreachable, failed, not run, run note). A finding of a
  rule declared by a registered policy takes that policy's title from the
  saved assessment. Nothing is recalculated.
- The whole report is in the HTML; charts are static SVG bars with their
  data tables. Stage 9 adds ECharts, chart and finding filters and the
  remaining JavaScript.
- Scale: with more than 12 hosts, quiet hosts fold per check; the 40-host
  reports render in about 0.1 s.
- Accessibility: axe-core clean (WCAG 2.2 AA and best practice) in both
  themes at 1440, 768, 390 and 320 px with every group open; unique region
  names; matrix links named by host, check and state; 24 px targets in
  charts and 44 px matrix cells on phones.

### Review fixes before merge (PR #53)

1. **HTTP 503 in `test_concurrent_sign_ins_and_requests`.** The cause is in
   stage 5 code, so the fix is a separate pull request (#54). SQLite deletes
   `-wal` and `-shm` when the last connection closes. When `check_files`
   caught one of them in that moment, it saw no link left and refused it as
   unsafe. #54 also makes every 503 log which part refused (account
   database, report index or report store) and the step. The cause was found
   with those logs and a reproduction, not from a passing rerun.
2. **Category values in charts.** A `stacked` or `state` chart of a status,
   yes or no, or text field used to fail the whole page (500). It now draws
   one bar per value, counting the hosts that hold it, in the declared order
   and without colour.
3. **Swap.** "No swap configured" only for a recorded total of zero.
   Nothing recorded is "Not recorded", in the table and in the utilisation
   figure.
4. **Bind addresses.** Each socket is counted once, as "All interfaces",
   "Specific address" or "Loopback only" (IPv6, zone suffixes and
   IPv4-mapped forms included). An unreadable address is "Not classified".
5. **Timeline.** Only runs with a parseable start and finish, the finish not
   before the start, are placed. Each row takes its label and duration from
   its own run. Other runs are named under the chart, and an unparseable time
   can no longer fail the page.
6. **Bar geometry.**
   - Zero draws nothing; any other value keeps a visible minimum.
   - Stacked segments always fit their row, and short rows are never scaled
     into nothing.
   - Values beyond the axis stop at its end.
   - Missing values are never drawn.
7. **"Other recorded values".** A value now counts as shown only when its
   text is in the cells rendered for that host, or when the renderer declares
   another form (for example listeners split into columns). Reading a value
   is no longer enough. The fixture test now looks for every value in its
   own check block.
8. **Phone tables.** Every column stays, and wide tables scroll sideways:
   - the host column is sticky;
   - the caption wraps to the screen;
   - edge shades show more columns;
   - a line above tables of five or more columns gives the column count;
   - short host names never break.
9. **Tests and CI.** Regression tests for each item, in `test_report_view.py`
   and in the browser suite's phone test. #54 adds the 503 tests and a CI
   step that runs 100 concurrency rounds and 60 s of storage churn.

### Compared with the approved prototype

The browser suite measures 26 report components (title, metadata, verdict
band, section links, block headings, findings, checks, data tables, host
cells, tags, chart groups and charts, matrix, key and value lists,
subheadings) in the prototype and the viewer, in both themes, and requires
equal computed styles. Deliberate differences:

| Prototype | Viewer | Why |
|---|---|---|
| ECharts charts, chart filters, auto-scaling | Static SVG bars with a data table; donut, pie, scatter and dumbbell charts as tables | Stage 8 must read fully without JavaScript; ECharts and filters are stage 9. |
| Finding filters (severity, host) | Not yet | Stage 9 (progressive JavaScript). |
| "Copy ID" button | The full ID shown as text | Copying needs JavaScript; the ID is selectable. |
| Execution row "E-mail" (delivery status) | Omitted | Publication does not publish delivery status (stage 1 allow-list), so the viewer cannot know it. |
| "Load per CPU" | CPU busy percent | The registry has no load-average or core-count field; nothing is inferred. |
| Highest inode use only | Inode use for every mount | Every recorded value is shown. |
| Hosts beyond 12 shown in full | Quiet hosts fold behind "Show N more hosts with an OK result" | Long reports stay scannable; anchors still land. |
| Section highlight on fragment navigation | Highlight on the targeted row or measurement only | Highlighting a whole section hid where the link landed. |

Screenshots: `design/sakura-reports/screenshots/stage-8/` (18 views, 25
files, both themes, desktop and phone, with and without JavaScript, and a
wide table scrolled on a phone); full
pages of 12 reviewed reports in both themes from the CI job `browser`,
artifact `viewer-screenshots`.

### Stage 9 notes (progressive JavaScript and interactive charts)

- Charts are drawn by vendored ECharts 6.1.0 (SVG renderer) from typed
  JSON specs that the view model writes and `charts.clean` checks: closed
  kinds, tones and scopes, finite numbers, capped texts, link targets that
  must be element IDs. `charts.js` has one builder per kind and never reads
  a playbook name; a registry-only playbook gets interactive charts.
- Chart kinds: bars (horizontal and vertical), bullet with the declared
  bands, stacked, pie, donut, histogram, scatter, heatmap, Before/After and
  the execution timeline. Thresholds come from the levels stored with the
  report, never from the script.
- Honest data: missing values are left out of rankings or kept as `null`
  with their reason; overlapping update categories are split, not summed;
  counts are counted again per host from facts in the spec when the host
  filter narrows them; no history is drawn.
- Interaction: tooltips with exact values and units, links from marks to
  the measurement (opening closed groups and folded hosts), keyboard
  reading through a live region, host filter for Visual summary charts and
  their tables, finding filter, Expand all and Collapse all, Copy ID.
- Lifecycle: lazy start near the viewport in open groups, disposal when a
  group closes, `ResizeObserver` resizing, redraw on theme or breakpoint
  change, and a per-chart fallback to the static figure.
- The page without JavaScript is unchanged from stage 8. A stage 8 bug is
  fixed on the way: the cap note printed its dictionary, and static bars
  were not capped to the rows the note announced.
- 40-host report in Chromium: no chart drawn at load, all 19 drawn after
  Expand all in about 1.4 s, longest task about 0.14 s, heap growth under
  4 MB over three rounds of filtering, closing and opening.
- Manual checks required before deployment: screen readers (NVDA, JAWS,
  VoiceOver, TalkBack), physical phones, real Windows High Contrast, real
  printouts and Safari. See "Mandatory acceptance checks before deployment"
  in `sakura_reports_web/README.md`.
- Stage 9a (the extensibility acceptance test with a new playbook) stays a
  separate stage after stage 9 is approved.
- Screenshots: `design/sakura-reports/screenshots/stage-9/` (17 views in
  both themes, 33 files: chart groups, tooltip and keyboard reading, host
  and finding filters, the link to a measurement, Before/After, heatmap,
  timeline, the 40-host report, Copy ID, phone, and the page without
  JavaScript); full pages come from the CI job `browser`.

### Review fixes before merge (PR #55)

1. **Backup verification grid.** It drew nothing: ECharts skips a heatmap
   cell whose value is "-", and every state and missing cell had one. Cells
   are now always placed; a state cell shows its word in its state colour
   ("OK", "Mismatch", "Not performed"), and a missing value shows "No data",
   "Not recorded" or "No swap configured" on the track colour, never 0 or OK.
   A browser test checks every heatmap cell of the 39 reports.
2. **Threshold statistics** read in the policy's direction: "at or above
   the warning level" (`higher_is_worse`), "at or below the warning level"
   with "lower is worse" (`lower_is_worse`, so days to certificate expiry
   reads "Days remaining, at or below the warning level", "(30 d); lower is
   worse"), "outside the warning range" (`outside_range`). The warning level
   is named when all values share it; mixed policies say "past a warning
   threshold". The registry stat key stays `above`.
3. **`18-mobile-scale-charts-light.png`.** Two causes. The section bar
   pasted into a figure is a screenshot artefact (Playwright stitches
   element shots from scrolled frames and the bar is sticky); the screenshot
   script now unsticks it. The rest were application faults, fixed: a legend
   wrapping onto the first bar (room for the legend is now measured), value
   labels struck through by threshold lines (labels sit on a surface patch,
   lines below them), crowded point names on a dense scatter (only a few
   flagged points are named, never on a phone), the last two axis numbers
   touching (the axis ends on a round tick), the empty backup grid, and
   "Highest cPU busy" (abbreviations are no longer lower-cased).
4. **Filtered charts agree with themselves.** A browser test narrows the
   hosts on the 6- and 40-host reports and checks, for every Visual summary
   chart, the drawn values against the spec counted again, the keyboard
   reading against the drawing, the tooltip against the reading, the donut
   centre and legend counts, the data table rows and the scope note. It
   found a tooltip left over from the previous chart (hidden now without
   delay) and a scatter reading worded unlike its tooltip.
5. **A chart alone in the last row of a group takes the full width**,
   except a pie or donut, which reads best compact.
6. **Firefox and WebKit** through Playwright, forced colours, browser zoom
   at 200 % and 400 %, text at 200 %, and emulated touch (first tap shows the
   value, second tap opens the measurement; 44 px targets, which found the
   Copy ID button at 28 px on phones).
7. **Print** gives the whole report with static figures and data tables,
   readable without colour; selected filter chips carry a tick.
8. **Screen readers and a physical phone** were not available here; they
   are listed as mandatory acceptance checks before deployment in
   `sakura_reports_web/README.md`.

### Stage 9a as built: registry-driven reporting acceptance test

The test-only playbook lives in `tests_web/acceptance/`, never in
`playbooks/`. It is written like the repository's read-only diagnostics: a
Python step prints `{"status", "metrics"}` and the task "Sakura operations
result" hands it to the `sakura_report` callback. Its registry entry and two
threshold policies (`demo_heap`, `higher_is_worse`; `demo_cache`,
`lower_is_worse`) are in `tests_web/acceptance/demo.py` and are registered
only for a test or a preview process.

- **Fields:** a count with a noun, two percents with policies, a byte
  count, a millisecond decimal, a text and a path pattern. Four statistics
  (`max`, two `above`, `sum`) and three charts (`bullet`, `bar`,
  `histogram`).
- **Real runs.** `run-6.json` and `run-40.json` are what `ansible-playbook`
  and the callback recorded for two inventories. Every host is local except
  one pointed at a closed port, so it is truly unreachable. The CI job
  `acceptance` runs the playbook again and requires the same events.
- **Cases per host:** over both thresholds, warning, `UNKNOWN`, `NA`,
  unreachable, an unregistered metric (`Api token`), markup in a text value,
  NaN and a key with `;`, which the callback refuses; a count sent as text,
  a percent of 150 and an `OK` without a required field, which the producer
  contract rejects.
- **Checks along the pipeline:** the registry self-check and refusal of
  invalid declarations; the contract; report assembly as the controller does
  it (`run_status`, the rejection note); findings and recommendations against
  an independent oracle; publication with the assessment byte for byte; the
  view model (tiles, exactly the declared figures, bands only with a policy,
  complete rows, missing hosts listed with their state); the list and detail
  pages; chart specs against their data tables; no rejected value in the
  stored or published file, the pages or the specs.
- **Compatibility:** without `display` the fields show with kind-based
  defaults; a run saved before contract versions reads the same; a future
  contract version is withheld; an assessment made before a policy existed
  is shown as stored; all 37 review fixtures render byte for byte the same
  with the playbook registered.
- **The controller's own path.** `sakura_playbooks.run_manual`,
  `Store.run_one` and `Store.save_report` run the playbook in an isolated
  working directory (a temporary inventory, `host_vars`, `publish.json` and a
  copy of the repository that holds only this playbook and the real callback
  plugins). The stored report, its ID, assessment and publication status, the
  published projection and the served page agree with the recorded fixtures.
- **No front-end change.** No file of the routes, `charts.py`, templates or
  static files names any registered playbook, by file name, stem or page
  anchor. The routes are the same with and without the entry. The fixture
  package imports nothing from the web module.
- **The CI guard** (`SAKURA_GUARD_BASE=origin/main`) looks at what a change
  adds. Every playbook it adds must be registered. No line it adds to those
  files may name the new playbook. Front-end changes made for other reasons
  in the same change, and changes to existing playbooks, are allowed and
  only listed. A test on a throw-away git repository covers both outcomes.
- **Browser** (`acceptance.test.mjs`): the list, both reports in both
  themes, the three charts drawn and capped at 20 with full data tables,
  axe-core with no violations, no CSP report, no overflow, keyboard reading,
  Enter and a click opening the measurement.
- **Found and fixed:** durations under a second lost their precision
  (`0.5 ms` read "0 ms"). They now keep three significant digits. Only the
  viewer uses this formatter; e-mail is unchanged.
- **A deliberate difference, kept.** Chart labels and the figure's data
  table share one column format with the count noun ("14 jobs"). The
  results table shows single values ("14") under a named column. The test
  compares numbers with the results table and text with the figure's table.

Screenshots: `screenshots/stage-9a/`.

## Stage 10 as built: report link in e-mail

Operator reference: `docs/REPORTING-V2.md`, RF-09.

- **Configuration.** A separate opt-in file,
  `.sakura-automation/report-link.json`, holds
  `{"version": 1, "base_url": "https://..."}`. It is checked like
  `publish.json`: regular file, owner, mode 0600, exact keys. The base URL
  must be an HTTPS origin (host and optional port only) and is normalised.
  The publication contract and `publish.json` are unchanged.
- **One change to the message.** `Store.deliver` asks
  `sakura_report_link.report_url` for the link and passes it to `render`
  and `report_html`:
  - plain text: a line `View full report: <url>` after `Target`;
  - HTML: one link paragraph in the same place.
  Without a link, both functions produce exactly what they did before.
- **Published means a sound publication of this report.**
  `sakura_report_publish.is_published` reuses publication's own checks:
  - `_open_directory` for the directory;
  - `_read_existing`, the read `write()` uses, now also checking the group;
  - `verify`, the viewer's file check, moved from `sakura_reports_web/store.py`
    into the publication module so both sides share one implementation;
  - a comparison with `project(report)`: identical bytes, or the same
    identity for a report published by earlier projection rules.
  It never raises. (Review of PR #57: file existence alone was not enough.)
- **Never blocks mail.** `report_url` catches everything and returns
  `None`. A refused configuration logs only its reason code.
- **Retries.** SMTP retries and Resend rebuild the message from the stored
  report, so a report published since then gets the link. Publication
  retries publish only. No path runs a playbook, changes an ID or sends an
  extra message.
- **Sign-in return.** No viewer change was needed. The stage 5 and 6 `next`
  handling already returns to `/reports/<id>` after both sign-in methods.

Tests:

| Area | Tests |
|---|---|
| Before and after | `tests/test_report_link.py`. For all 39 reference reports, with the integration off, subject, text and HTML match fingerprints of the code before stage 10 (`tests/data/email-before-stage-10.json`, from `main` at 404e9ef). With it on, removing the one link line and the one link paragraph gives the same fingerprints. |
| No link | Publication off, report not published, missing or unsafe directory, 22 invalid base URLs, and unusable files (group-readable, not JSON, unknown key, later version, symlink). An exception while working out the link also gives no link. Each case still sends the message unchanged. |
| Publication check | Corrupted files: empty, truncated, not UTF-8, not JSON, NaN, duplicate key, unknown key, other version, other ID inside, withheld record missing or lowered. Wrong mode, group, symlink, hard link, directory, size, unsafe or linked directory. Conflicts: another report under this ID, other status, title, finish time, run count or exit code. Accepted: a report published by earlier rules, any delivery status, legacy and partial reports. Concurrency: 8 writers and 3 checkers at once (exactly one `published`, never back to unpublished), and a writer's link window waited for. |
| Flow | `save_report` links only after publication. When publication fails, the message goes out without the link. Its retry publishes, sends nothing and keeps the ID. An automatic SMTP retry and Resend carry the link and create no report. Historical cases: a legacy report by file name, a non-ID file name, and a report published before the link was switched on. Partial and failed reports get the link too. |
| Viewer | `tests_web/test_email_link.py`. Without a session, a link leads only to sign-in, also for an unknown ID. Local and Keycloak sign-in return to the report for current, historical, failed and partial reports. An edited link cannot add a destination or a credential. |
| Real Keycloak | `test_keycloak_live.py` follows the e-mail link through Keycloak 25.0.6 and back to the report. |
| Real SMTP | `tests/lab/exercise.py` (`ssh-smtp` job), over authenticated STARTTLS. Three messages: link off, link on (Resend), and a failed publication. Only the link differs, and it is absent when unpublished. |

## Stage 11 as built: installation, operations and life cycle

Operator reference: `docs/SAKURA-REPORTS-OPERATIONS.md`.

- **Privilege split.** `sakura_reports_web/admin.py` (standard library only,
  so the first install needs no virtual environment) is the root command
  `sakura-reports`. It runs account commands (`user ...`) as the service
  account and publication commands (`publication ...`) as the controller
  account with `runuser`, each with a minimal environment. The repository
  script `sakura_reports_web/sakura-reports` starts `install` and afterwards
  forwards to the installed command.
- **Isolation.** System account and group `sakura-reports` (no shell, no
  other groups). Releases are `git archive` copies of the viewer and its six
  modules (the import closure, pinned by a test), with a venv per lock hash.
  The unit is sandboxed (exposure 1.1 by `systemd-analyze security`),
  listens on loopback, hides the controller's directories and the backup key,
  blocks outbound traffic with local sign-in, and has no dependency on any
  Sakura Ansible unit.
- **Controller side.** `sakura_publication.py`: `sakura publication
  status|retry|rebuild|enable|disable|link`. Retention
  (`sakura_report_lifecycle.prune_locked`) withdraws pruned reports: the
  lasting removal register `publication-removed.json` first (up to 100 000
  IDs), then the retry queue entry is dropped, a `.removed` marker written
  (HTTP 410) and the copy removed. Markers are bounded separately (365 days,
  5000 IDs) and block publication of their ID in `write()` itself. Rebuild
  and retry never publish a registered ID, and refuse while the register is
  damaged (withdrawals are then queued); `repair-register` rebuilds it from
  the markers. Controller backups add `publish.json`, `report-link.json`, the
  register and its queue; recovery merges the live register in.
- **Viewer backups.** Fernet-encrypted copy of the accounts database without
  sessions, Keycloak sessions, refresh tokens, pending sign-ins or throttle
  rows, plus the encrypted OIDC secret, configuration and a SHA-256
  manifest. Restore ends every session.
- **Update.** Idempotent per revision; backup, release check as the service
  account before switching, health check; automatic rollback on any failure
  while switching, including exceptions and interruptions, with the
  pre-update database put back when the schema changed. Manual `rollback`
  refuses a newer schema unless given `--with-backup`.
- **Install and restore are transactional.** Install undoes everything a
  failed run changed and turns publication and the link on only after the
  health check. Restore checks the backup against `install.json`, the unit,
  the sign-in settings and the viewer's own configuration check before
  changing anything, and puts the previous state back if the service does
  not become healthy. One administrative lock serialises install, update,
  rollback, backup, restore, start, disable and uninstall.
- **Removal.** `stop` only stops; `disable` also turns publication and the
  e-mail link off (`start` turns them on); `uninstall` does the same, removes
  the program and keeps data; `--purge` also removes configuration, accounts
  and the service account. Backups, the key, stored reports and every other
  controller setting stay.

Tests:

| Area | Tests |
|---|---|
| Life cycle as root | `tests/reports_ops_lab/` (`reports-operations` job, 17 steps at stage 11, 22 from stage 12): update of an existing Sakura Ansible installation, a failed install undone, install twice, sandbox and namespace visibility, Nginx over HTTPS, accounts, e-mail link through sign-in, viewer killed while the controller publishes, retention with 410 and rebuild, an older controller backup recovered, a damaged register, update, failed update with automatic rollback, a schema-migrating release rolled back with its database, the administrative lock, manual rollback, backup and restore without sessions, mismatched and failing restores, disable and uninstall turning publication off, purge and full restore. |
| Without root | `tests_web/test_admin.py`: rendered configuration accepted by the viewer, unit hardening and independence, no fixed address, Nginx example, settings refusals, release module closure, standard-library-only admin, backup encryption and cleaning, tamper detection, backup count. |
| Controller | `tests/test_publication_ops.py`: withdraw, the register at full capacity (100 000 IDs) and 5000 markers, every kind of damage, the queue, repair, older registers, the retry queue, rebuild (missing, invalid, stale, orphans), settings. `tests/test_backup.py`: the files backed up and checked, and the live register merged into an older recovered backup. |

## Stage 12 as built: final acceptance and release preparation

Audit: `docs/SAKURA-REPORTS-1.1-ACCEPTANCE.md`. Readiness for the owner:
`docs/SAKURA-REPORTS-1.1-READINESS.md`.

- **Defects found and fixed.** A damaged accounts database could not be
  restored, because restore first backs up the current state; it is now kept
  aside (`accounts.sqlite3.damaged-<time>`, root 0600) and the rest is backed
  up (`DamagedDatabase`). The restore pre-check ran the viewer against the
  live database; it now runs the current release with the backup's
  configuration and database in a scratch directory (`_check_restored`).
  Withdrawing only the e-mail link was undone by the next `start`; the new
  `sakura-reports email-link status|on|off` records the choice in
  `install.json`. Backups made in the same second had no reliable order, so
  pruning could remove the one just made; it never does now.
- **Evidence gaps closed.** `tests_web/test_every_check.py` renders every one
  registered check (at stage 12, 43 checks, of which the fixtures hold 25): values that follow each
  contract are published whole and every field is shown.
  `tests_web/test_docs_commands.py` parses every command shown in the
  operator documents with the parser that runs it.
- **Failure drills on real systemd** (lab steps 18 to 22): the viewer killed
  and restarted, the accounts database locked and damaged, Keycloak
  unreachable, SMTP unreachable and the retry, and the e-mail link withdrawn
  alone.
- **Documents.** Production deployment (`docs/SAKURA-REPORTS-DEPLOYMENT.md`),
  withdrawal in five levels (`docs/SAKURA-REPORTS-ROLLBACK.md`), the manual
  acceptance checklist (`docs/SAKURA-REPORTS-MANUAL-ACCEPTANCE.md`, every row
  "Not run") and release notes (`docs/SAKURA-REPORTS-1.1-RELEASE-NOTES.md`).
- **Release Candidate (2026-12-16).** The owner accepted 1.1 as a Release
  Candidate, confirmed D5 and D7 (DESIGN.md updated) and waived the manual
  checks on phones, screen readers, Safari, high contrast, paper and
  different e-mail clients (not tested). `test_every_check.py` reads the
  registry when it runs, so a new registered playbook is audited and never
  fails the suite only because the registry grew (`AddedCheckTests`).
  `docs/SAKURA-REPORTS-PRODUCTION-RUNBOOK.md` is the procedure for the
  existing Semaphore server, with the LIVE tests and the owner's decisions.
- **Not done in this stage, by design.** No production deployment, and no
  production Keycloak, DNS or proxy.

## Order and dependencies

- **Stage 0 decides the thresholds** for stages 2 and 8.
- **Stage 1 can start in parallel** with stage 0, because it does not depend on
  the threshold decision.
- **Stage 1a follows stage 1.** Its threshold declarations wait for stage 0.
  Stages 2, 8 and 9 consume the declarations.
- **Stage 9a closes the interface work.** It must pass before stage 10.
- **Stages 3 to 6 are the security base.** No report HTML is served before
  stage 5.
- **Stages 7 to 9 build the interface** on that base.
- **Stage 10 touches e-mail last,** and only by adding the link.
- **Stages 11 and 12 install and document** the module.

## New dependencies to approve before stage 3

- **Runtime:** FastAPI, Uvicorn, Jinja2 (pinned in stage 3: FastAPI 0.168.1,
  Uvicorn 0.57.0, Jinja2 3.1.6, see `sakura_reports_web/README.md`),
  argon2-cffi (stage 4: 25.1.0), and PyJWT with cryptography (stage 6:
  2.15.1 and 51.0.1). All are installed in the
  module's own virtual environment, and none goes into the controller's
  runtime.
- **Front end:** only the vendored ECharts bundle already checked in
  iteration 3, with its licences. No CDN.

## Risks to watch

| Risk | Mitigation |
|---|---|
| Thresholds drift between rules and UI | Stage 0, then a test that the UI never hard-codes a threshold that a v4 report provides. |
| Large inventories make heavy pages | The scale fixtures stay in CI; page height and chart count at load are checked against the values in `DESIGN.md` 5b. |
| Report data leaks through the web | Allow-list publication (stage 1), auth before any report route (stages 3 to 6), no public JSON, strict CSP. |
| Regression in the runner or e-mail | The opt-in regression test in every stage, and the e-mail diff in stage 10. |
| The registry turns into a second UI configuration | Presentation lives only on registry entries, uses closed vocabularies, and is checked by the self-check test. Dedicated renderers are the exception and are listed in one place. |
| A new playbook exposes data it should not | Collection-time validation plus re-validation at publication against the recorded contract version. Unregistered keys never reach the publication directory (stages 1 and 9a). |
