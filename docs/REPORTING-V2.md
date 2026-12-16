# Reporting framework for 1.0

## RF-01: additive versioned envelope and measurement identity

Keep the existing JSON report and callback events as the canonical storage.
New reports receive schema_version=2, report_id (the existing filename stem),
and unique run_id values within that report. Executed runs include playbook,
start/end timestamps, and expected_hosts when explicit scope was validated.
The stable identity of an operation measurement is (report_id, run_id, host,
event type); duplicate operation events are ambiguous, not last-write-wins.
Before/After application checks remain separate phase-tagged records.
Older reports have no schema version and remain readable without rewrite.
Legacy report IDs are filename stems; run IDs are derived from array order.
Missing historical scope or timestamps are unknown, not invented.

Both HTML email and terminal/TUI still use the existing renderers. Single-check
and existing daily emails retain their format; multi-operation views list each
execution separately. An explicit per-run scope permits checks for different
hosts without classifying unrelated hosts as missing measurements. Preserve
existing private file storage, delivery metadata and retention/retry policy.

## Scope of 1.0
- RF-01: versioned envelope, scoped measurements, backward compatibility.
- RF-02: explicit per-check registry, typed metric contracts and safe adapters.
- RF-03: deterministic assessment and findings (status separate from severity).
- RF-04: read-only multi-check profiles and one report per execution, with
  coverage checks, partial results and existing locking.
- RF-05: profiles in CLI/TUI and schedules; retain current email summaries.
- RF-06: migration/rollback, integration acceptance, documentation.

Do not schedule mutations, change existing timers or send additional mail by
default. Never persist raw Ansible output, secrets, or decrypted inventory.
A missing measurement is not success. No new DB or web service for 1.0.
Detailed authenticated web report views and links in email belong to 1.1.
Historical comparison/trends and advanced exports follow 1.2+.
Actual Apply/reboot acceptance at the Academy is deferred by owner decision.


## RF-02: registry and typed metric contracts

sakura_report_registry.py registers all 43 current top-level playbooks: 35
operation-event producers (28 read-only, 7 controlled) and eight legacy
adapters. The registry supplies the existing operation categories and exact
13-item schedule allowlist without broadening execution authorization.
Application readiness requirements and inventory applicability policies
remain separate; RF-04 will use them when selecting profile scopes.

New operation events are checked against the producing playbook's explicit
field names, constrained dynamic keys (paths, services, endpoints), scalar
types, bounds, and core required OK fields. Unknown keys, wrong types and
incomplete OK payloads are rejected as whole events before report storage.
The runner records a fixed error with the rejection count, never the rejected
values; raw callback output is only transient in the existing private job
directory. Contract revision is recorded in run metadata. Existing callback
filtering/no_log remains in place. Historical files and legacy health/audit/
maintenance adapters retain their original format. The type contract does
not independently authenticate measurements or establish completeness of
arbitrary remote application configuration; trusted repository and managed
hosts remain trust assumptions. No new schedules, UI, or mail format changes.


## RF-03: advisory assessment snapshot

New saved reports include an assessment with rules_version, per-run/host
execution state and producer measurement status, findings and severity counts.
Each finding references an existing event (run_id/event_index) or an
application check (application_index/phase) where available. Recommendations
are fixed text; no raw output or arbitrary remediation commands are copied.
Legacy adapters without a producer status use NOT_RECORDED. NA is not an
error; UNKNOWN is not a successful measurement. Missing/duplicate events and
execution failures have their own findings. Failed executions can contain
partial observations; these are not evidence of full coverage.

Rules v1: disk/inode 75/90 percent, memory 85/95 percent, certificate
30/7 days (expired critical). OOM, failed units, SSH/sudo risks, TLS failure,
agent connectivity, integrity changes, stale heartbeat, Docker health,
available/security/held updates and reboot requirement have explicit rules.
A single CPU reading is not an alarm. The backup verification rule notes
that checksum verification is not a restore test. Other registered checks
retain producer WARNING/ERROR/UNKNOWN fallback findings. Findings are not
incident deduplications, SLA estimates or historical comparisons.
Thresholds are fixed in v1; validated per-host policy overrides are future
work. The assessment is advisory, does not alter report.status, existing
email rendering, mail delivery policy, preflight or execution permissions.
It is stored once with the report; retries/resend preserve the snapshot.
Old reports without assessment remain readable and are not rewritten.


## RF-04: composite profiles and execution

Built-in profiles: health, security, applications, backup, comprehensive,
updates. Explicit code-owned allowlist (no controlled operations, Lynis,
discovery or arbitrary extra vars). Comprehensive excludes update metadata
refresh. The separate Ubuntu updates profile refreshes APT metadata without
installing packages; Oracle Linux is explicitly skipped in that profile.
Application/backup checks apply only to hosts with explicit relevant settings.
Partially configured applications are still measured and can return UNKNOWN.
Unconfigured checks are not claimed as healthy: each skipped host/check pair
has a reason and hosts with no applicable checks are explicitly reported.

The local plan validates Linux scope and exact repository playbook identity;
full-scope checks execute as a group, subsets as individual aliases. The runner
holds the existing lock across plan validation, all executions, assessment,
storage and optional delivery. Before each execution it revalidates the
original selected scope, relevant applicability and exact playbook host list.
Per-run timeout 900s, at most 512 planned executions. Ordinary failed
diagnostics do not prevent other checks; timeout/interruption or validation
failure stops later runs, which are marked not_run. Unexpected-host data is
discarded from the saved profile report. No claim of protection against
external concurrent edits between validation and execution.

One JSON report per invocation, containing plan, skips, scoped runs and
assessment. Optional single SMTP delivery; existing individual and daily
mail templates unchanged. Composite HTML retains the same compact fleet
summary and points to local report history for full per-check details. The
plain-text history retains all selected metrics and skipped checks; profile
emails omit the verbose metric lists. No timer changes in RF-04. Custom
profiles and scheduler/TUI integration are RF-05; the original scheduler
allowlist remains unchanged.

Manual commands: sakura reports list; sakura reports plan health --target linux;
sakura reports run health --target linux [--mail]. Plan is local-only; run
revalidates plan before execution. No automatic maintenance or public web link.


Profile assessments use rules version 2 to record skipped/not-run checks.
Unlike the unchanged legacy status policy, a genuine producer NA in a
composite profile is neutral; UNKNOWN is still a warning and missing
measurements are errors. No applicable checks is reported explicitly, never
a healthy result for an empty profile. Plan output is prospective; actual
playbook host resolution is verified immediately before every execution.


## RF-05: custom profiles and opt-in scheduling

Custom IDs use custom- plus lowercase letters, digits and hyphens. Definitions
are private JSON under .sakura-automation/profiles, outside the repository.
The allowlist is RF-04's explicit diagnostic library. Creating or editing
does not run any check. Edit/delete is blocked while any saved job references
the profile, including disabled jobs. Historical report snapshots remain.
CLI and the Report history / Report profiles menu support list, create,
inspect, edit, delete, plan and manual run (local or email).

Schedules accept --profile instead of --playbook, and the TUI offers
Add profile job. They use the existing job/timer lifecycle and unattended SSH
key. Only the original 13 reviewed checks plus base diagnostics are eligible
for scheduled profiles. The routine built-in contains five reviewed checks;
comprehensive and updates remain manual-only. Scheduled profiles require all
selected checks to apply to all selected hosts, with existing required
parameter validation. No skipped host/check pair is accepted for scheduling.
Activation runs an actual unattended profile, validates coverage and
measurement completeness, and revalidates the job and plan before installing
units. A schedule uses a 30-minute execution budget (each run at most 900s);
local validation, shutdown and SMTP may consume additional time within the
existing 40-minute systemd service limit. Runtime scope is revalidated.
No timers are created or enabled by an upgrade. Existing jobs are unchanged.


## RF-06: compatibility and acceptance

Rules version 3 treats incomplete/duplicate/unexpected base service measurements
as UNKNOWN, and zero successful tasks as a failed execution, even for legacy
adapters. The existing profile activation gate rejects those assessments.
Saved older assessments are not recomputed. Legacy report status and mail
layout remain unchanged.

The CI upgrade/rollback test installs pre-RF revision 8a399ef in a disposable
checkout/home, generates a real local OOM report, saves a disabled legacy job
and migrates synthetic SMTP credentials. It upgrades the installed checkout,
runs a custom profile and saves a disabled composite job, and compares
legacy report output and original file bytes (report, job, inventory,
Ansible settings, Vault key and encrypted SMTP settings). It then preserves
the upgraded directory, restores the pre-upgrade directory, checks out the
old revision and executes the original diagnostic again. No timer is started.

### Real-controller upgrade and rollback

1. Record the current revision, controller path, enabled/running daily and
   custom units and their next times. Choose a quiet window. Stop the timers
   temporarily before taking the snapshot; do not interrupt a running job.
2. With no running job or external edits, take a protected backup of the
   working directory including inventory, ansible.cfg, host_vars, reports,
   settings, jobs and profiles. Protect the Vault key and SSH credentials
   separately. Record unit files and their state. The backup must not enter
   Git or an untrusted shared directory.
3. Upgrade using the existing fast-forward launcher. Check the revision,
   sakura check --target linux --local, sakura history, sakura tasks,
   sakura reports list and sakura reports plan routine --target linux.
4. Run sakura reports run routine --target linux (no mail unless explicitly
   requested). Inspect report history, each measurement and assessment
   locally. Check the TUI and old reports. Restore only previously enabled
   timers after the review; persistent timers may catch up on missed runs.
5. For rollback, stop new and existing timers and wait for jobs to finish.
   Archive the upgraded data separately, restore the pre-upgrade snapshot
   and corresponding code revision and user unit files. Do not leave new
   profile jobs in the old state: the old scheduler cannot validate them.
   Recheck permissions, Vault, SSH access and the old report renderer before
   resuming the original timers. Do not overwrite or discard new history.

This is a documented procedure, not yet a backup/restore utility. The CI
test exercises the code/data rollback in an isolated home, not real systemd
activation or the Academy's actual data. Production acceptance of RF-06
remains outstanding; the real Apply/reboot test was deferred by the owner.


## RF-07: opt-in publication for the report viewer (issue #41, stage 1)

`sakura_report_publish.py` writes an allow-listed projection of each newly
saved report to a separate publication directory, for the future read-only
viewer. The stored report stays the source of truth and is never annotated
or rewritten.

**Enabling it.** Publication is off unless
`.sakura-automation/publish.json` exists. The file must have mode 0600 and
contain exactly `{"version": 1, "directory": "/absolute/path"}`. The directory:

- must already exist and be owned by the controller user;
- must have no group write and no access for others (0750 or 2750), so only
  the viewer's group can read it;
- must not be a symlink or be reached through one;
- must not be inside the repository, the working directory or
  `.sakura-automation`.

Stage 11 will provide the installer and the viewer's group access. Without
the file, `save_report` behaves exactly as before.

**What is published.** `publication_version`, the envelope (ID, title, status,
target, times) and the runs with their identity and execution state:
`rc`, `not_run`, expected hosts and contract version. Events keep their
positions, so assessment `event_index` references stay valid.

- **Operation metrics** of registered playbooks are validated again with
  `validate_operation`.
- **Legacy events** (stats, health, audit, service, package delta,
  maintenance, failure, unreachable) use fixed projections.
- **Profiles, application checks and the stored assessment** are copied after
  shape validation. The assessment is never recalculated. Rules v4
  `policies` (ADR 0001) are passed through when valid.

**What is never published.**

- Delivery data, settings, inventory and unknown keys.
- Events of unknown types, which become `{"type": "withheld"}`.
- Metrics of a playbook missing from the registry, or with an unknown future
  contract version. These keep only the host and producer status.
- Events with a value or key outside the contract.
- Notes that are not a message the runner itself writes, such as exception
  text that could carry a path, host variable or credential. These become
  "Details withheld.". A test parses the runner's source so every message it
  can write stays publishable.
- Recommendations that are not an exact text of rules v1 to v3 or the
  current rules. These are replaced with a fixed placeholder.
- Titles that look like credentials, which become "Report". This covers
  admin-chosen job and profile names, which are otherwise published as
  shown in the e-mail subject.
- Events whose registered text values look like credentials: keys, tokens,
  `password=` or `user:pass@`, long opaque strings. These are withheld as
  `suspected_secret`.
- A finding's `metric` reference, when the referenced measurement is withheld.

The `withheld` counters tell the viewer how much was left out, never what it
was.

**Writing.** Each publication creates one file, `<report_id>.json`, with mode
0640:

- the file is written as a temporary file, then linked, so an existing name
  is never replaced;
- identical content is a no-op, and different content for an existing ID is
  refused. Concurrent writers of the same report publish it exactly once;
- temporary files of an interrupted run are removed after 10 minutes, and an
  existing file whose mode is not 0640 is reported as `unsafe_file`;
- sources and targets reached through symlinks are refused;
- input is limited to 32 MiB, output to 16 MiB, and `NaN` is rejected.

**Failures.** A refusal is logged under `sakura.reports.publish` with a fixed
reason code and the report ID only. The last result is kept in
`.sakura-automation/publish-status.json` (mode 0600). Transient failures (the
directory is missing or unsafe, an I/O error, invalid configuration) are
queued there and retried after the next saved report, or with
`retry_pending`. Content refusals are not retried. Publication never raises
into `save_report`, and never changes the stored report or the e-mail.


## RF-08: registry-driven presentation and rules v4 (issue #41, stage 1a)

**Presentation lives in the registry.** `sakura_report_registry.py` stays the
single source of field definitions and now also holds:

- the unit and format catalogue (`UNITS`, `FORMATS`, `CHART_TYPES`, `STATS`);
- optional `display` blocks on `operation(...)` entries.

The extended diagnostics, OOM, journal, TLS certificate and backup
verification checks declare one. Their stored contracts are unchanged. The
extended-diagnostics disk and inode pattern was split in two, accepting
exactly the same keys.

**Validation.** `display_errors` checks each declaration:

- every key is a registered field or pattern;
- units, formats, statistics and charts come from the vocabularies and are
  compatible with the field kind;
- labels and questions are plain text, and placeholders are known;
- referenced policies exist and share the field's unit;
- there are no duplicates and at most 6 charts.

At run time, an invalid block is ignored and logged without data; the check
falls back to neutral kind-based defaults. `sakura_report_rules.self_check()`
must return no errors.

**Formatting.** `sakura_report_format.py` is the single formatter for tables,
tooltips and chart axes. It scales with one unit per column and axis, never
rounds a value onto a threshold it has not reached, and shows missing values
as "No data".

**Versioned contracts.**

- Version 1 is the `operation(...)` entry. Later versions are `Revision`
  entries that add or retire fixed fields and dynamic patterns, replace the
  required set and replace enum values. `contract(check, version)` resolves
  them, and `contract_errors` rejects invalid revisions.
- `validate_operation(filename, event, version)` and `field_spec(..., version)`
  use the contract of the run's `metric_contract_version`, and refuse unknown
  future versions. A missing version means a run saved before versions were
  recorded: version 1.
- Before/After application checks store `metric_contract_version` (records
  without one are version 1). The rules, publication and `comparable()`
  validate each record under its own version, and compare Before with After
  only at equal versions.
- New strict kinds: `decimal`, `ip`, `version`, `timestamp`, `enum`. No
  existing field uses them, so `VERSION` stays 1.
- `tests/data/metric-contract-v1.json` snapshots version 1.

**Rules v4** implements ADR 0001.

- Thresholds and direction come only from named policies (`POLICIES`): unit,
  direction, levels, rule, title and recommendation.
- A field opts in with `Field(..., policy=...)`. One generic rule evaluates
  every declared policy.
- Policy levels are checked: strictly rising or falling, nested ranges for
  `outside_range`, unit bounds. Invalid policies fail the self-check and are
  ignored at run time.
- Each assessment records the policies it applied in `assessment.policies`,
  with the fields (check, declaration) each applied to.
- Publication checks stored policies for meaning (unit, order, nesting,
  registered fields, known titles) and withholds the rest.
- `HISTORICAL_POLICIES` freezes the levels of rules v1 to v3, and
  `policies_for` returns the stored policies, else the history table, else
  nothing.
- All 38 stored assessments in the synthetic fixtures are reproduced exactly,
  including finding order. E-mail and text output are byte-identical.
- Saved assessments are never recalculated, and the fixtures stay historical
  rules v3 reports.

`docs/REPORTING-PLAYBOOKS.md` explains how to add a playbook.


## RF-09: report link in e-mail (issue #41, stage 10)

`sakura_report_link.py` adds one line, **View full report**, to the plain-text
and HTML parts of a report e-mail. It links straight to the report in the
viewer: `https://<viewer>/reports/<report_id>`. Nothing else in the message
changes: subject, sender, recipients, layout and every other line stay as
they were.

**Enabling it.** The link is off unless
`.sakura-automation/report-link.json` exists. The file must be a regular
file owned by the controller user, mode 0600, and contain exactly:

    {"version": 1, "base_url": "https://reports.example.org"}

`base_url` is the viewer's public origin, the address users open in their
browser:

- `https` only;
- a host name, IPv4 address or bracketed IPv6 address, and an optional port;
- nothing else: no path, query, fragment, user name, password or `%`
  escapes. A trailing `/` is allowed. The host is lower-cased and `:443`
  dropped.

The link therefore never carries a token, password or credential. On its own
it grants nothing: the viewer asks for sign-in (local or Keycloak) and then
returns to that report.

**When the link is added.** Only when all of these hold at the moment the
message is built:

- the file above is valid;
- publication (RF-07) is configured, and its directory passes its own
  checks;
- `<report_id>.json` in that directory is a sound publication of this very
  report (`sakura_report_publish.is_published`):
  - it is read the way publication reads an existing file: a regular file,
    not a link, one link (a concurrent writer's short second link is waited
    for), owned by the controller user, mode 0640, within the size limit;
  - its group is the directory's group, the group the viewer reads with;
  - `verify` accepts it. This is the same check the viewer makes before it
    serves a file: UTF-8 JSON without duplicate keys or NaN, format version,
    ID, withheld record and an exact re-projection;
  - it matches the source report. Either it is byte for byte what
    publication would write now, or, for a report published by an earlier
    version of the projection rules, it has the same identity: ID, title,
    status, target, times, profile ID and, for every run, its ID, task,
    playbook, exit code and times. Anything else is a conflict.

  The delivery status is never part of a publication, so the changing e-mail
  status does not affect the check.

The report ID is the report's own `report_id`. For a report saved before IDs
were stored in reports, it is the history file name, which is also how
publication names it. A file name that is not an ID gets no link.

**It never stops a message.** If the file is missing, invalid or unreadable,
publication is off or failed, the directory is unsafe, or anything else goes
wrong while the link is worked out, the message is sent without it, exactly
as before. An unusable file logs a warning naming only the reason (for
example `not_https`), never the address.

**Retries.**

- An SMTP retry, scheduled or manual (*Resend* in Report history), rebuilds
  the message with the link if the report is published by then.
- A publication retry (`retry_pending`) only publishes. It never runs a
  playbook, never changes a report ID and never sends a message.

**Compatibility.** CLI and TUI output, schedules, history files, settings and
SMTP configuration are unchanged. With the file absent, all 39 reference
reports produce messages identical to the code before stage 10. A test
compares them with SHA-256 fingerprints in
`tests/data/email-before-stage-10.json`, made by `tests/email_snapshot.py`.
Controller backups (`sakura backup`) include this file, `publish.json` and
the removal register `publication-removed.json` with its queue (stage 11);
recovery merges the live register in. Published
copies are rebuilt from stored reports with `sakura publication rebuild`;
see `docs/SAKURA-REPORTS-OPERATIONS.md`.
