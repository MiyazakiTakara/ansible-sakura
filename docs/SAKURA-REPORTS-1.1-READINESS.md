# Sakura Reports 1.1: deployment readiness

Prepared at the end of stage 12. The detailed evidence is in
[SAKURA-REPORTS-1.1-ACCEPTANCE.md](SAKURA-REPORTS-1.1-ACCEPTANCE.md); the
procedure for the production server is
[SAKURA-REPORTS-PRODUCTION-RUNBOOK.md](SAKURA-REPORTS-PRODUCTION-RUNBOOK.md).

## Verdict

**Release Candidate, accepted by the owner on 2026-12-16. Not deployed.**

The code, the installer and the operating procedures passed every automated
gate and the full systemd lab. The stage 12 audit found five defects, all in
operations or test evidence, none in report content, sign-in or isolation;
all five are fixed and covered by tests.

Owner decisions of 2026-12-16:

- D5 (Apache ECharts 6.1.0) and D7 (ADR 0001: named threshold policies,
  rules v4, historical assessments kept as saved) are confirmed; DESIGN.md is
  updated.
- The manual checks on physical phones, screen readers, Safari, high
  contrast, real print and different e-mail clients are **waived by owner**.
  They were not tested and are not reported as passed; they no longer block
  the release.
- Keycloak, the reverse proxy, TLS and real reports and messages are tested
  LIVE in production.

What is left needs the owner or production:

1. the decisions listed in the runbook ("Decisions the owner takes before
   installation") and the approval to deploy;
2. Keycloak, DNS, certificate and proxy by their owners;
3. the deployment and its LIVE tests (runbook phases 1 to 10).

Nothing has been deployed. No production Keycloak, DNS or reverse proxy has
been configured.

## Gates

| Gate | State |
|---|---|
| All stage PRs (#43 to #59) merged into `main` | see the stage 12 PR |
| Controller, viewer, acceptance, concurrency and browser suites | pass |
| Live Keycloak 25.0.6 tests (lab) | pass |
| Systemd lab, 22 steps, locally and in CI | pass |
| Dependency audits (`pip-audit`, `npm audit`) | no known vulnerabilities |
| Documentation commands parse against the real parsers | pass |
| Visual audit (all 41 synthetic reports, light, dark, 1440, 390 and 320 px, forced colours, print to PDF) | pass, emulated only |
| Manual checks A, B, C, D1 to D3, E, F1 to F3 | **waived by owner**, not tested |
| Owner decisions of the runbook | **not taken** |
| LIVE tests in production (runbook phase 8, G1 to G6, D4, D5, F4, F5) | **not run** |

## Risks and how they are contained

| Risk | Likelihood | Containment |
|---|---|---|
| A defect that only real devices, assistive technology, Safari, contrast themes or paper would show (checks waived) | medium | the automated browser, accessibility and print checks pass; the viewer is read-only, so such a defect affects presentation, not data; a waived check can be run later and get its real result |
| Production Keycloak differs from the tested 25.0.6 lab (realm settings, mappers, clock) | medium | install checks the issuer before enabling; the emergency local account keeps access if Keycloak fails (lab step 20); LIVE tests L4 to L8 before the link is turned on |
| The viewer's Nginx site disturbs Semaphore's site | low | own `server_name` and own file; `nginx -t` before reload; Semaphore checked before and after; the proxy configuration is backed up in phase 2 |
| The e-mail link reaches people before the viewer is proven | low | the link is turned on last (phase 10) and can be withdrawn alone and permanently with `email-link off` (lab step 22) |
| Controller update regresses runs, schedules or mail | low | 515 controller tests; lab steps 1, 7, 16 and 21; timers compared before and after; the controller backup of phase 2 |
| Accounts database damaged | low | the viewer stays down rather than showing reports; restore from an encrypted backup (lab step 19) |
| Going back below 1.1 on the controller | n/a | not tested and not supported; withdrawal leaves the controller at 1.1 with publication off |

## Go/no-go for the window

Go, when all of these hold:

- PR #59 is merged and CI is green on the revision chosen for deployment;
- the owner has approved the window and taken decisions 1 to 8 of the
  runbook;
- Keycloak, DNS and the certificate are ready (runbook phase 4 checks pass);
- someone who can follow the withdrawal (runbook phase 11) is available.

Stop, and withdraw if needed, when any check of the runbook fails, a LIVE
test fails, Semaphore stops answering, or the controller's runs, schedules or
mail change in any way other than the added link.

## What happens next

1. The owner takes the runbook's decisions and approves the window.
2. The runbook is followed in one window; the LIVE results are recorded.
3. After the LIVE tests, the e-mail link is turned on (phase 10).
4. Issue #41 is closed by the owner with the recorded results.
