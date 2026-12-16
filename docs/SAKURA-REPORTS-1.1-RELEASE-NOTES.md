# Sakura Reports 1.1: release notes

Sakura Reports 1.1 adds an optional, read-only web viewer for the reports that
Sakura Ansible saves, and an optional "View full report" link in report
e-mail. It implements issue #41.

**Status: Release Candidate, accepted by the owner on 2026-12-16. Not yet
deployed.** Production Keycloak, DNS, the certificate and the reverse proxy,
and the LIVE tests in production, are still to be done, following
[SAKURA-REPORTS-PRODUCTION-RUNBOOK.md](SAKURA-REPORTS-PRODUCTION-RUNBOOK.md).
The manual checks on physical phones, screen readers, Safari, high contrast,
real print and different e-mail clients were waived by the owner and not
tested ([SAKURA-REPORTS-MANUAL-ACCEPTANCE.md](SAKURA-REPORTS-MANUAL-ACCEPTANCE.md)).
See the readiness report
[SAKURA-REPORTS-1.1-READINESS.md](SAKURA-REPORTS-1.1-READINESS.md).

## For people who read reports

- Three views: sign-in, the report list, and one report at a permanent
  address `/reports/<report ID>`. Nothing else: no dashboard, no settings, no
  administration pages.
- The list shows the time (Europe/Warsaw), the job or profile, scope and
  hosts, the run status and the highest finding as separate columns. Search,
  filters, newest first, 25 per page. It works without JavaScript.
- A report shows its summary, "Requires attention" (findings from the saved
  assessment, grouped, each with its recommendation and a link to the
  measurement), a visual summary, results per check and host, hosts,
  coverage and execution details.
- Charts are drawn only where the data calls for them, at most 20 rows, each
  with a data table, a text summary and keyboard reading. Missing data is
  shown as missing, never as zero or OK. Reports saved before assessments
  existed are marked as not assessed.
- Light and dark themes, usable at 320 px, by keyboard, with forced colours
  and in print.

## Sign-in and security

- Local accounts (Argon2id, at least 8 characters, no default accounts, no
  self-registration) and Keycloak OIDC (Authorization Code with PKCE, a
  separate client, the client role `sakura-reports-viewer` checked on the
  server). Either or both.
- A Keycloak role or account removed is noticed within the recheck interval
  (default 5 minutes, configurable 1 to 60).
- Server-side sessions with Secure, HttpOnly and SameSite cookies, rotation,
  idle (30 minutes) and absolute (12 hours) expiry; sign-in throttling; CSRF
  protection; strict Content Security Policy; `no-store`; HSTS.
- A report link in e-mail grants nothing by itself: it leads to sign-in and
  then to exactly that report.
- Every account can read every published report and nothing else.

## For administrators

- `sakura-reports` manages everything as root: `install`, `status`, `check`,
  `start`, `stop`, `restart`, `disable`, `logs`, `update`, `rollback`,
  `backup`, `restore`, `email-link`, `uninstall`. Local accounts:
  `sakura-reports user add|list|passwd|disable|enable|delete|audit` (passwords
  only at the terminal). Publication: `sakura publication ...` as the
  controller account.
- The viewer runs as its own system account under a sandboxed systemd unit
  (`systemd-analyze security` 1.1 in the lab), on loopback only, behind an
  HTTPS reverse proxy (an Nginx example is written by install). It cannot read
  the controller's files, Vault, SSH keys or SMTP settings, and it cannot run
  playbooks.
- The controller publishes an allow-listed copy of each report into a separate
  directory. Only registered checks and fields go in; raw output, `no_log`
  data, inventory and settings never do.
- Install and restore are transactional; update checks the new release before
  switching and rolls back by itself, with the database when its schema
  changed; one administrative lock serialises operations.
- Encrypted viewer backups (accounts, configuration, Keycloak client secret;
  never sessions or tokens), with restore checked against the installation
  before anything changes.
- Retention: reports removed by the controller's retention answer "410 Report
  removed" for 365 days; a lasting removal register keeps them from ever being
  published again, also after recovering an older backup.
- Guides: [deployment](SAKURA-REPORTS-DEPLOYMENT.md),
  [production runbook for the Semaphore server](SAKURA-REPORTS-PRODUCTION-RUNBOOK.md),
  [withdrawal](SAKURA-REPORTS-ROLLBACK.md),
  [operations](SAKURA-REPORTS-OPERATIONS.md),
  [Keycloak](keycloak-setup.md), [viewer](../sakura_reports_web/README.md).

## For playbook authors

- A new playbook appears in the viewer through its existing registry entry
  in `sakura_report_registry.py`, with an optional declarative `display` block
  (labels, units, formats, statistics, charts) and optional threshold
  policies. No route, template or JavaScript changes; CI checks this.
- See [REPORTING-PLAYBOOKS.md](REPORTING-PLAYBOOKS.md).

## What does not change

- Playbooks, schedules, the runner, CLI/TUI and SMTP behave as before.
- With publication and the link off (the default), messages are exactly as
  before. With the link on, the link in the HTML and plain-text parts is the
  only difference, and only for a report that was published.
- Stored report JSON remains the source of truth; contract changes are
  additive and versioned (rules v4 adds threshold policies, ADR 0001). No
  stored report is rewritten.

## Upgrade

From a 1.0 controller: the controller's guarded `sakura update`, then the
viewer's `install`, following the deployment guide (for the existing
Semaphore server: the production runbook). Nothing is enabled
until install has finished and the viewer is healthy.

## Known limits

- Not tested, by the owner's decision (waived): physical phones, screen
  readers, Safari itself, high-contrast themes, real print and different
  e-mail clients. The automated checks cover the browser engines (Chromium,
  Firefox, WebKit), accessibility rules (axe-core), keyboard use, emulated
  forced colours and print media.
- Production Keycloak, the proxy, TLS and real messages are tested LIVE at
  deployment.
- Downgrading the controller's code below 1.1 has not been tested; the
  supported way back is the withdrawal guide, which leaves the controller at
  1.1 with publication off.
- In a damaged-database recovery, account changes made after the backup are
  lost; the damaged file is kept for inspection.
- One viewer per controller; no multi-controller archive (out of scope for
  1.1).

## Changes, by stage

| Stage | Pull request |
|---|---|
| Design: mock-ups and prototype | #43 |
| 0: ADR D7, threshold policies | #44 |
| 1: publication module | #45 |
| 1a: registry presentation contract, rules v4 | #46 |
| 2: view model | #47 |
| 3: web skeleton, fail-closed | #48 |
| 4: local accounts and CLI | #49 |
| 5: local sign-in and sessions | #50 |
| 6: Keycloak sign-in | #51 |
| 7: report list | #52 |
| 8: report view | #53 |
| Fix: intermittent 503 (SQLite auxiliary files) | #54 |
| 9: interactive charts and report tools | #55 |
| 9a: registry-driven acceptance test | #56 |
| 10: e-mail link | #57 |
| 11: installation, operations and life cycle | #58 |
| 12: final acceptance and release preparation | #59 |
