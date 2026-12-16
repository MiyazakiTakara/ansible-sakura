# Sakura Reports 1.1: final acceptance audit (stage 12)

This audit checks the whole of Sakura Reports 1.1 against issue #41,
`design/sakura-reports/DESIGN.md` and
`design/sakura-reports/IMPLEMENTATION-PLAN.md`, at the revision of the stage 12
pull request. It records what was verified, how, and what is still open.

Rules used here:

- **Met**: verified by an automated test or a lab run named in the evidence.
- **Met, manual check waived**: the automated evidence exists; the check on
  real devices or by people in
  [SAKURA-REPORTS-MANUAL-ACCEPTANCE.md](SAKURA-REPORTS-MANUAL-ACCEPTANCE.md)
  was **waived by the owner** on 2026-12-16. It was not tested and is not
  counted as passed.
- **Met, LIVE test open**: the automated evidence exists; the check against
  production (Keycloak, proxy, TLS, real reports and messages) is a LIVE test
  of [SAKURA-REPORTS-PRODUCTION-RUNBOOK.md](SAKURA-REPORTS-PRODUCTION-RUNBOOK.md)
  and has **not** been run.
- **Open**: not done yet; it needs the owner, production, or both.

Nothing was deployed to the production controller. No production Keycloak,
DNS or reverse proxy was configured.

## 1. Results at a glance

| Gate | Result |
|---|---|
| Controller suite (`tests/`) | 515 tests, OK |
| Viewer suite (`tests_web/`), Python 3.14 and 3.12 | 480 tests, OK (15 skipped here because they need Ansible, a live Keycloak or the CI branch guard; they run in the acceptance and Keycloak runs below) |
| Extensibility acceptance (stage 9a, real Ansible run) | 44 tests, OK |
| Concurrency (100 rounds, 60 s storage churn) | OK |
| Browser (Chromium, Firefox, WebKit; axe-core) | 74 of 74 |
| Live Keycloak 25.0.6 | 10 tests, OK |
| Systemd lab, as root on a disposable host | 22 of 22 steps |
| `pip-audit` on both locks, `npm audit` | no known vulnerabilities |
| CI on the stage 12 head | see the PR description |
| Manual acceptance: phones, screen readers, Safari, high contrast, print, e-mail clients | **waived by owner** (2026-12-16); not tested |
| LIVE tests: production Keycloak, proxy, TLS, real reports and messages | **not run** (production runbook, phases 8 to 10) |
| Production deployment | **not run** (needs owner approval) |

## 2. Defects found by this audit and fixed in stage 12

| # | Defect | Effect before the fix | Fix | Evidence |
|---|---|---|---|---|
| 1 | A damaged accounts database could not be restored | `restore` first backs up the current state; the backup failed its integrity check, so restore stopped and the viewer stayed down | the damaged file is kept aside (`accounts.sqlite3.damaged-<time>`, root 0600) instead of being backed up, and the rest is backed up first; `backup` names the way out | `RestoreTransactionTests`, `BackupTests.test_a_damaged_database_is_named_and_never_half_backed_up`, lab step 19 |
| 2 | The restore pre-check ran against the live database | with a damaged live database the check refused every backup; a backup with an unusable database passed the check and failed only after the switch | the check runs the current release with the backup's configuration **and** its database, in a scratch directory | `RestoreTransactionTests.test_the_backup_is_checked_with_its_own_database`, lab steps 15 and 19 |
| 3 | Withdrawing only the e-mail link did not last | `sakura publication link off` was undone by the next `start` or `install`, which follow `install.json` | `sakura-reports email-link on\|off\|status` records the choice in `install.json` | `EmailLinkTests`, lab step 22 |
| 4 | 18 of the 43 registered checks had no rendering test | the review fixtures cover 25 checks; the others were tested only in the view model | `tests_web/test_every_check.py` renders every registered check from values that follow its contract: published whole, every field shown | `EveryCheckTests`, `LegacyAdapterTests` |
| 5 | Backups made in the same second had no reliable order | pruning to the newest ten could remove the backup just made (found when a test of fix 1 failed now and then on Python 3.12) | the backup just made is never pruned | `test_a_backup_made_in_the_same_second_as_others_is_never_the_one_pruned` |

The rendering test of item 4 found no defect in any of the 43 checks; it closes a gap in the evidence, not in the code.

## 3. Issue #41, item by item

### Functional scope

| Item | State | Evidence |
|---|---|---|
| Three views only: sign-in, list, report; no dashboard, admin panel, web settings | Met | routes in `sakura_reports_web/app.py`; `tests_web/test_web.py` (no other route, no JSON route) |
| List: Europe/Warsaw time, job or profile, scope and hosts, run status, highest finding separate, search, filters, newest first, paging | Met | `tests_web/test_listing.py` (46 tests), `list.test.mjs` |
| `/reports/<report-id>` from the list and from e-mail; back to the right report after sign-in; safe internal redirects only | Met | `tests_web/test_sessions.py` (`next` handling), `tests_web/test_email_link.py`, lab step 6 |
| Report details: summary, Requires attention with reason and recommendation, measurements, per host and check, tables, charts where justified, execution metadata, coverage | Met | `tests_web/test_report_view.py` (every fixture, every section) |
| Views per report kind (diagnostics, security, updates, TLS, systemd/OOM/journal, applications, backup, maintenance Before/After, composite profiles) and a safe generic renderer | Met | 29 dedicated renderers plus the generic one; every registered check rendered (`test_every_check.py`) |
| Disclosure sections, host and finding filters, OK/WARNING/ERROR/UNKNOWN/NA/not_run states; missing data is not zero or success; no invented statistics | Met | `tests/test_reporting_view.py` (property tests), `charts.test.mjs`, `report.test.mjs` |
| Stored assessment and findings with rules version and measurement link; deterministic recommendations; older reports marked not assessed | Met | `HistoricalReportTests`, `tests/test_reporting_presentation.py` (never recalculated) |

### Integration and storage

| Item | State | Evidence |
|---|---|---|
| Inventory of formats; existing IDs used; no forced reports | Met | `docs/REPORTING-V2.md`, DESIGN.md section 8 |
| Stored JSON stays the source of truth; old formats without migration; additive, versioned contract | Met | `tests/test_reporting_contracts.py`, `CompatibilityTests` (stage 9a), ADR 0001 |
| Separate publication directory with validated data only; atomic, idempotent, size limits, robust to bad files; no raw output, secrets, `no_log`, inventory or settings | Met | `tests/test_reporting_publish.py`, `tests_web/test_review.py` |
| Separate system account; no Vault, SSH, SMTP or controller files; cannot run playbooks | Met | unit `InaccessiblePaths=`, `sakura-reports check`, lab step 4 (checked inside the service's mount namespace), `tests/test_reports_web_isolation.py` |
| Configurable base URL; link only for a published report with integration on; failure never blocks report or mail; retry does not rerun or change the ID | Met | `tests/test_report_link.py`, lab steps 6, 7 and 21 |
| Retention aligned with the report policy; 404/410 after sign-in; backup/restore and rebuild; no implicit deletion | Met | `tests/test_publication_ops.py`, `tests/test_backup.py`, lab steps 8 to 10 |

### Sign-in and security

| Item | State | Evidence |
|---|---|---|
| Keycloak OIDC with PKCE, separate client, client role checked on the server; issuer, audience, signature, exp, state, nonce; TLS | Met, LIVE test open (G1 to G4) | `tests_web/test_oidc.py` (64 tests), live Keycloak 25.0.6 (10 tests) |
| Local accounts in SQLite, Argon2id, no registration, no account panel, no default passwords | Met | `tests_web/test_accounts.py`, `test_accounts_review.py` |
| Account CLI (`user add/list/passwd/disable/enable/delete`, plus `audit`); password at the terminal only; audit without credentials | Met | `CommandTests`, `AuditTests`, `RefusalAuditTests` |
| Read-only for every account; every view, link and download authorised; no anonymous reports, no tokens in URLs, no public JSON | Met | `tests_web/test_web.py`, `test_sessions.py` |
| Sessions: Secure, HttpOnly, SameSite, rotation, expiry, sign-out, end on disable; throttling; CSRF; XSS; traversal and symlinks; headers; no public caching; maximum delay for a removed SSO role | Met | `test_sessions.py` (85 tests), hostile-content tests, `test_review.py`; role removal takes effect within `recheck_minutes` (default 5) |
| SSO configuration and secrets only through CLI and restricted files; no secrets or real reports in Git | Met | install copies the secret to a 0400 file; `git ls-files` holds no key, secret or database; fixtures are synthetic |

### Extensibility

| Item | State | Evidence |
|---|---|---|
| Playbooks discovered from the registry; no playbook names in routes, templates or JavaScript | Met | `NoFrontEndChangeTests`, CI guard |
| Optional declarative `display` block from closed vocabularies; accepted chart types only | Met | registry self-check, `tests/test_reporting_presentation.py` |
| Generic renderer with kind-based defaults; data table, accessibility, 20-row cap, host filter for every chart | Met | `tests_web/test_charts.py`, `charts.test.mjs` |
| Threshold policies and `metric.threshold`, rules v4; stored assessments not recalculated | Met | ADR 0001, `AssessmentTests` |
| Optional dedicated renderers see only allow-listed data | Met | `RendererTests`, publication allow-list |
| Safe fallback for unregistered playbooks; non-conforming values withheld and counted; unregistered keys never published | Met | `ContractTests`, `test_rejected_values_appear_nowhere` |
| Append-only, versioned fields; views use the run's contract version | Met | `test_fields_are_versioned_and_retired_fields_still_validate_old_runs`, `CompatibilityTests` |
| A typical playbook changes only the playbook, the registry entry and fixtures; CI checks it | Met | `test_playbooks_added_on_the_branch_need_no_front_end_code` |
| `docs/REPORTING-PLAYBOOKS.md` | Met | checked against the stage 9a playbook |
| Publication re-validates every event with `validate_operation` at the run's contract version | Met | `tests/test_reporting_publish.py` |

### Acceptance criteria

| Criterion | State | Evidence |
|---|---|---|
| Runner, CLI/TUI, schedules and SMTP without regression, also with the viewer off or absent | Met | controller suite (515); lab steps 7, 16, 17, 19 and 21 |
| E-mail before/after: the link is the only addition, HTML and text, for an available report | Met; F1 to F3 waived, F4 and F5 LIVE test open | `test_on_the_link_is_the_only_difference`, `test_off_by_default_every_message_is_exactly_as_before` |
| SSO user with role and active local account see reports; anonymous, no role, disabled and direct access refused | Met, LIVE test open (G1, G2) | `test_oidc.py`, `test_sessions.py`, live Keycloak tests |
| The e-mail link opens exactly that report after sign-in and is not a bearer token | Met | `test_email_link.py`, lab step 6 |
| Legacy/v2, single and composite, partial, Before/After, duplicates, bad JSON, unknown fields, missing data, expired reports | Met | `test_report_view.py`, `test_reporting_view_edges.py`, `test_review.py`, `test_every_check.py` |
| Security tests: file and secret isolation, traversal, symlinks, XSS, CSRF, bad OIDC tokens, sessions and revocation, sign-in limits | Met | see "Sign-in and security" |
| Integration tests on isolated data; real smoke test only after owner approval | Integration met; **smoke test open** | systemd lab (22 steps); deployment guide step 8 |
| Documentation: install, accounts CLI, Keycloak, proxy, retention, backup/restore, rollback, disabling | Met | operations, deployment and withdrawal guides; `test_docs_commands.py` parses every command they show |
| Approved mock-ups and verified UI before deployment | Met; manual checks A, B, C, D1 to D3 and E waived | mock-ups approved in PR #43; browser suite; stage 12 visual audit (section 4.3) |
| Extensibility acceptance test through the real pipeline | Met | `tests_web/test_acceptance.py` (44 tests, real `ansible-playbook` run) |

## 4. Audits by area

### 4.1 Security and isolation

- Code review for dangerous constructs in the viewer and the publication
  modules: no `shell=True`, `eval`, `exec`, `pickle` or unsafe YAML; no
  `innerHTML` or dynamic code in JavaScript. The only `|safe` in templates is
  the template's own constant SVG glyph table. Data embedded in pages goes
  through `json_script`, which escapes `<`, `>`, `&`, U+2028 and U+2029.
- Process isolation, verified as root in the lab: the service account cannot
  read the controller's home, working directory, repository, the viewer's
  backups or the backup key, checked from inside the service's mount namespace
  (step 4). `systemd-analyze security`: 1.1. Loopback only. With local sign-in
  only, no outbound connections.
- Fail-closed behaviour on real systemd: a damaged accounts database stops the
  viewer from starting (exit 2, no restart loop), and the proxy shows no
  report (step 19). A locked database gives "Sign-in unavailable" (503), never a
  report (step 19).
- Dependencies: `pip-audit` (both locks) and `npm audit` found nothing.
- No secret, key, database or real report is tracked in Git.

### 4.2 Local and Keycloak sign-in

- Local: Argon2id, 8-character minimum, common-password refusal, throttling,
  CSRF, rotation, idle and absolute expiry, end on disable or password change
  (`test_sessions.py`, `test_accounts*.py`).
- Keycloak: Authorization Code with PKCE; issuer, audience, signature, expiry,
  `state` and `nonce` checked; role required on the server; recheck interval
  (`test_oidc.py`, live Keycloak 25.0.6).
- Keycloak unreachable, on real systemd: Keycloak sign-in returns to the
  sign-in page with "SSO sign-in could not be completed" and no provider
  detail; local accounts and reports keep working (step 20).

### 4.3 Visual audit of the whole application

Method: the real viewer (`tests_web.preview`, synthetic data: 37 review
fixtures, 2 scale reports, 2 stage 9a runs, and one damaged file) driven by
Playwright (Chromium): sign-in, every list page, every one of the 41 reports in
the light theme at 1440 px, a sample in the dark theme and at 390 and 320 px,
the 404 page, forced colours (emulated) and print to PDF. Every page was
scrolled through so that each chart was drawn.

Results:

- no horizontal page scrolling at any width; no JavaScript error or warning
  (the only console messages were the intended 404 responses);
- the damaged report is left out of the list, with the warning that one
  published report could not be read;
- charts draw in both themes and keep their own surface under forced colours;
- layout, hierarchy and states match the approved mock-ups
  (`design/sakura-reports/screenshots/`).

Emulation is not a real contrast theme, a real printer or a real phone; those
are manual checks D, E and A, waived by the owner and not tested.

### 4.4 Every kind of report and chart

- The 39 review and scale fixtures render every section (`FixturePageTests`).
- Every registered check renders: 35 operations checks from values that
  follow their contracts, and the 4 fixed-projection checks that no fixture
  holds (`test_every_check.py`). Every field appears on the page; no value is
  withheld.
- Every declared chart is present with its question, data table and 20-row cap
  (`test_charts.py`, `charts.test.mjs`).

### 4.5 Extensibility

The stage 9a test-only playbook runs through real `ansible-playbook`,
validation, assessment, publication, the view model and the page, with
declared statistics, charts, a threshold finding and its recommendation, and no
front-end change. An unregistered metric appears nowhere (44 tests).

### 4.6 E-mail integration

Off by default; with the link on, the link in the HTML and plain-text parts is
the only difference, and only for a published report. A publication failure
sends the message without the link. An SMTP retry keeps the report ID and
carries the link (`tests/test_report_link.py`). On real systemd: an
unreachable SMTP server is recorded as a delivery failure while the report
stays published (step 21). The second delivery in that step is captured by a
stand-in for the SMTP client, not sent; real delivery is covered by the
`ssh-smtp` CI job (aiosmtpd), and a real message is a LIVE test (production
runbook, phases 9 and 10).

### 4.7 Updating an existing Sakura Ansible installation

Step 1 of the lab installs Sakura Ansible at `origin/main` with `install.sh`,
saves reports, and updates it to the tested revision with its own guarded
`sakura update`; the history is kept. The production procedure is
[SAKURA-REPORTS-DEPLOYMENT.md](SAKURA-REPORTS-DEPLOYMENT.md) step 3.

### 4.8 Installation on a clean system

The lab installs on a fresh Ubuntu 24.04 container (locally) and a fresh
GitHub-hosted runner (CI): a failed install (port taken) is undone completely
(step 2), then install, a second install that changes nothing (step 3), and
later a purge and a fresh install with a full restore (step 17).

### 4.9 Backups, restore, rollback and retention

Steps 8 to 17 and 19: retention with 410 and a lasting removal register; an
older controller backup keeps later removals; a damaged register refused, not
read as empty; automatic rollback after a failed update, with the database when
the schema changed; manual rollback; the administrative lock; encrypted backups
with no hash, name or token in clear; mismatched and failing restores refused
untouched; recovery from a damaged database.

### 4.10 Failures

| Failure | Where verified | Result |
|---|---|---|
| Application killed | lab step 18 | systemd restarts it; a report saved meanwhile is published and linked |
| Application refuses to start | lab step 19 | exit 2 not retried; proxy 502; no report shown |
| SQLite locked | lab step 19 | 503 "Sign-in unavailable", then normal |
| SQLite damaged | lab step 19, `FailClosedTests` | viewer stays down; `backup` refuses with the way out; `restore` recovers |
| Keycloak unreachable | lab step 20, `test_oidc.py` | Keycloak sign-in fails cleanly; local sign-in and reports work; SSO sessions end at the next recheck |
| SMTP unreachable | lab step 21, `test_report_link.py` | failure recorded; report published; retry keeps the ID and the link |
| Publication directory unavailable or damaged | `tests/test_publication_ops.py`, `test_review.py` | reports still saved and mailed (without the link); removals queued |

### 4.11 Documentation against the real commands

`tests_web/test_docs_commands.py` takes every `sakura-reports` and `sakura`
command from the operations, deployment, withdrawal, release-notes,
manual-acceptance and Keycloak guides and the viewer README, and parses it
with the parser that would run it. All pass. The lab runs the same commands
for real.

### 4.12 Deployment, withdrawal and release notes

- [SAKURA-REPORTS-DEPLOYMENT.md](SAKURA-REPORTS-DEPLOYMENT.md): decisions,
  pre-flight, controller backup and guarded update, install, proxy and
  accounts, history publication, smoke test after approval, the e-mail link
  last.
- [SAKURA-REPORTS-ROLLBACK.md](SAKURA-REPORTS-ROLLBACK.md): five levels, from
  the link alone to a full removal, each with its way back.
- [SAKURA-REPORTS-1.1-RELEASE-NOTES.md](SAKURA-REPORTS-1.1-RELEASE-NOTES.md).

## 5. DESIGN.md and IMPLEMENTATION-PLAN.md

| Reference | State |
|---|---|
| D1 English interface | Met |
| D2 visual direction (plum accent, mauve-grey neutrals, IBM Plex, flat panels) | Met |
| D3 report status, highest finding and coverage separate | Met |
| D4 findings grouped by rule and severity, linked to the measurement | Met |
| D5 ECharts 6.1.0, reduced local build | Accepted by the owner on 2026-12-16; DESIGN.md updated |
| D6 check display names and finding titles | Met |
| D7 thresholds from the saved assessment | ADR 0001 (named policies, rules v4, historical assessments never recalculated), confirmed by the owner on 2026-12-16; DESIGN.md updated |
| D8 25 per page | Met |
| D9 server-side rendering, progressive JavaScript | Met (list and report work without JavaScript) |
| D10 `/reports/<id>` | Met |
| D11 visual summary after Requires attention, collapsible groups | Met |
| D12 readable maintenance titles with "Stored as" | Met |
| Section 7 accessibility commitments | Met in automated checks (contrast in both themes, focus, skip link, headings, chart text equivalents and tables, keyboard, status not by colour, 320 px reflow, reduced motion, print); manual checks A, B, D and E open |
| Section 10: screen readers and a physical phone at the implementation stage | **Waived by owner** (manual checks A and B, 2026-12-16); not tested |
| Plan stages 0 to 11 | Done, PRs #44 to #58 |
| Plan stage 12 | This audit, the guides and the checklist; the controller smoke test after owner approval is **open** |

## 6. State and open items

The owner accepted Sakura Reports 1.1 as a Release Candidate on 2026-12-16,
confirmed D5 and D7, and waived the manual checks on phones, screen readers,
Safari, high contrast, paper and different e-mail clients. Those checks were
not tested; they no longer block the release.

Open, before issue #41 is closed:

1. The owner's decisions and approval for the production deployment
   ([SAKURA-REPORTS-PRODUCTION-RUNBOOK.md](SAKURA-REPORTS-PRODUCTION-RUNBOOK.md),
   "Decisions the owner takes before installation").
2. Production Keycloak client, role and group; DNS; certificate; proxy, by
   their owners.
3. The deployment and its LIVE tests (runbook phases 1 to 10), with the
   results recorded.
