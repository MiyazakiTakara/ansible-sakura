# Sakura Reports 1.1: production implementation plan (issue #41)

Status: **approved**, amended with the extensibility requirement
(registry-driven reporting, section "Extensibility" below and stages 1a and 9a).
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
| 0 | **D7 analysis: thresholds** | Short ADR comparing (a) an additive `assessment.thresholds` in rules v4 with (b) a UI table keyed by `rules_version`. Covers effect on old reports, e-mail and the TUI. | Owner picks an option. If (a), rules v4 ships with tests showing: reports with rules v3 and older still render with the table fallback; v4 writes thresholds; e-mail output unchanged. |
| 1 | **Publication module** (`sakura_report_publish.py`) | After `Store.save_report`, an allow-list projection of the report goes to a separate publication directory. Only registered checks and fields go in: no stdout/stderr, callbacks, `no_log` data, inventory or settings. The allow-list is the registry itself: each operation event is checked again with `validate_operation` against the field definitions valid for the run's `metric_contract_version`, and legacy adapters use fixed projections. For a playbook missing from the registry, only the envelope, execution state and counts are published, never metric keys or values. Writes are atomic and idempotent, with a size limit. A publication failure is logged without secrets and never blocks the report or the mail. | Unit tests: every fixture publishes; unknown fields are dropped; malformed, oversized and duplicate files are refused; path traversal and symlinks are refused; re-publishing is a no-op; legacy reports are accepted without migration; with the module off, `save_report` behaves exactly as before. An unregistered playbook and an unregistered metric of a registered playbook publish no key or value (asserted on the published bytes). |
| 1a | **Registry presentation contract** (in `sakura_report_registry.py`) | Additive, optional `display` block on the existing registry entries: labels, units, formats, statistics and declared charts per playbook and field (see "Extensibility"). Field definitions become versioned and append-only. `docs/REPORTING-PLAYBOOKS.md` explains how to add a playbook. Validation, schedules and execution rights do not change. | Registry self-check: every declaration names a registered field of a compatible kind, a known unit, format and chart type, and an existing threshold policy; labels pass `SAFE`. History test: no field of an earlier contract version changed kind or disappeared. Existing registry tests pass unchanged, and the current reports produce identical assessments. |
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

The declarations are closed vocabularies, checked when the registry loads:

| Declaration | Allowed values |
|---|---|
| Unit | `count`, `%`, `bytes`, `MiB`, `seconds`, `days`, `hosts`, none |
| Format | `number`, `percent`, `bytes`, `duration`, `days`, `text`, `list` |
| Chart type | Only the accepted chart forms from `DESIGN.md` 5a: `bar`, `stacked`, `bullet`, `histogram`, `heatmap`, `scatter`, `state` |
| Threshold policy | Names from the assessment rules (`THRESHOLDS`), never numbers written in the registry |

- **Category** is the existing registry category, so a new playbook lands in
  the right Results area and chart group without further declaration.
- **Pattern fields** get a label template, for example `"Disk {match}"`.
- **Labels and questions** must pass the registry's `SAFE` character check
  and a length limit.

### 3. Universal rendering

- **Kind-based defaults** apply when a playbook declares no `display`:
  - `percent`: a bullet chart, fullest first, with bands only when a
    threshold policy is declared;
  - `count` and `integer`: a bar per host;
  - `bool`: a state grid;
  - `text`, `texts` and `ports`: table only.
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
- **Optional threshold rules.** A field may declare `thresholds="<policy>"`
  together with a rule (`rule_id`, title and deterministic recommendation). A
  single generic rule, `metric.threshold`, in `sakura_report_rules.py` then
  emits findings for it. Adding the first such declaration raises the rules
  version (rules v4, together with D7). Saved assessments are never
  recalculated.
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

- **Runtime:** FastAPI, Uvicorn, Jinja2, argon2-cffi, and one OIDC/JWT
  library (Authlib or PyJWT with cryptography). All are installed in the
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
