# Sakura Reports 1.1: production implementation plan (issue #41)

Status: **proposal**. This plan follows the accepted mock-ups (`DESIGN.md`
section 9). It starts nothing: each stage begins only after the owner approves
it, and nothing is merged or deployed without review.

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
| 1 | **Publication module** (`sakura_report_publish.py`) | After `Store.save_report`, an allow-list projection of the report goes to a separate publication directory. Only registered checks and fields go in: no stdout/stderr, callbacks, `no_log` data, inventory or settings. Writes are atomic and idempotent, with a size limit. A publication failure is logged without secrets and never blocks the report or the mail. | Unit tests: every fixture publishes; unknown fields are dropped; malformed, oversized and duplicate files are refused; path traversal and symlinks are refused; re-publishing is a no-op; legacy reports are accepted without migration; with the module off, `save_report` behaves exactly as before. |
| 2 | **View model** (`sakura_reports_view.py`, pure Python) | A port of the prototype's `buildModel`: per-pair state, finding groups, coverage, `NOT_RECORDED` and `NA` semantics, the "urgent" open rule, chart series with the 20-row cap. No web code. | Golden tests: the view model of all 37 fixtures and the 2 scale reports is compared with reviewed JSON snapshots. Property tests: a missing measurement is never counted as zero or OK; overlapping update categories are never summed. |
| 3 | **Web skeleton** | FastAPI app bound to localhost, Jinja2, static assets (the vendored ECharts bundle with its licences, IBM Plex). Security headers and a strict CSP (`script-src 'self'`, no inline script; chart data in `<script type="application/json">`). Report ID validation, plus 404, 410 and invalid-report pages. The app refuses to start without an auth configuration. | TestClient: headers and CSP present; malformed and path-like IDs give 404; no route serves raw JSON; startup without auth fails closed. |
| 4 | **Local accounts and CLI** | SQLite with Argon2id. `sakura-reports user add/list/passwd/disable/enable/delete`. Passwords are read interactively without echo, never from argv. Account changes are written to an audit log without credentials. No default accounts. | CLI tests: every command, refusal of argv passwords, and an audit log free of secrets. File permissions on the database: 0600, owned by the service account. |
| 5 | **Sessions and local sign-in** | Secure, HttpOnly, SameSite cookies, rotated on sign-in, with expiry and sign-out. CSRF on forms and a sign-in rate limit. Error messages follow `DESIGN.md` section 6. `next` accepts only `/reports` and `/reports/<valid id>`. Disabling an account ends its sessions. | Tests: CSRF rejection, rate limit, open-redirect attempts, session end after `disable`, and one generic message for a wrong password or a disabled account. |
| 6 | **Keycloak OIDC** | Authorization Code with PKCE, a separate client, and the role `sakura-reports-viewer` checked on the server. Issuer, audience, signature, `exp`, `state` and `nonce` are validated. Role checks repeat on a set interval, so a removed role takes effect within that interval (value for the owner to set). | Tests against a local test IdP with generated keys: bad signature, wrong audience, expired token, missing role, replayed state, revoked role after revalidation. |
| 7 | **Report list** (server-rendered) | The accepted list: Europe/Warsaw times, status and highest finding kept separate, search, filters, newest first, 25 per page. It works without JavaScript. | Template tests on the fixtures, paging and filter edge cases, the empty and unreadable-index states, and escaping of hostile titles. |
| 8 | **Report view** (server-rendered) | Every accepted section and per-check renderer, plus a generic safe renderer for other registered checks. Data tables are server-rendered, so the whole report reads without JavaScript. | HTML snapshots per fixture, an XSS fixture with hostile strings in every field, legacy and v2 reports, partial measurements, Before/After, 404/410. |
| 9 | **Progressive JavaScript** | Disclosure, finding and host filters, chart groups, ECharts drawn from the embedded JSON, lazy start, `ResizeObserver` and disposal, keyboard readout. Charts enhance the server-rendered tables (D5, D9). | The prototype's Playwright click-through and axe suite, ported to the real app, in both themes at 1440, 390 and 320 px. Screenshots compared with the approved set. Manual checks with NVDA, VoiceOver and a physical phone. |
| 10 | **E-mail link** | Configurable base URL. A link to `/reports/<id>` goes in the HTML and the plain text, only for a successfully published report with the integration on. A retry does not run a playbook or change the ID. | Before/after comparison of e-mail output: the link is the only difference. No link when publication failed or the module is off. The link alone grants nothing without sign-in. |
| 11 | **Operations** | A dedicated system account with read access to the publication directory only (no Vault, SSH, SMTP or controller configuration). A systemd unit and an Nginx HTTPS example. CLI commands `install/status/logs/restart/disable`. Retention aligned with `sakura_report_lifecycle`, showing 410 after pruning. Backup/restore and guarded update. | Install, disable and uninstall in an isolated lab VM. With the module disabled, runner tests pass unchanged. Restore rebuilds the publication directory. |
| 12 | **Documentation and acceptance** | Install, accounts CLI, Keycloak, proxy, retention, backup/restore, rollback and disable guides. An integration run on isolated data. Then, after owner approval only, a smoke test on the controller. | Acceptance criteria of issue #41, checked one by one. Review before any merge or deployment. |

## Order and dependencies

- **Stage 0 decides the thresholds** for stages 2 and 8.
- **Stage 1 can start in parallel** with stage 0, because it does not depend on
  the threshold decision.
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
