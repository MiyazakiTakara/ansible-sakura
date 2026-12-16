# Sakura Reports 1.1: deployment readiness

Prepared at the end of stage 12 for the owner's go/no-go decision. The detailed
evidence is in [SAKURA-REPORTS-1.1-ACCEPTANCE.md](SAKURA-REPORTS-1.1-ACCEPTANCE.md).

## Verdict

**Ready for a production deployment decision, not yet accepted.**

The code, the installer and the operating procedures have passed every
automated gate and the full systemd lab. The stage 12 audit found five defects,
all in operations or test evidence, none in report content, sign-in or
isolation; all five are fixed and covered by tests. What is left needs people
or production and cannot be done from the repository:

1. the manual acceptance checklist (not run);
2. the owner's decisions and approval (deployment guide, section 0);
3. the production deployment and its smoke test (not run).

Nothing has been deployed. No production Keycloak, DNS or reverse proxy has
been configured.

## Gates

| Gate | State |
|---|---|
| All stage PRs (#43 to #58) merged into `main` | done |
| Stage 12 PR merged | **pending owner** (Draft) |
| Controller, viewer, acceptance, concurrency and browser suites | pass |
| Live Keycloak 25.0.6 tests | pass |
| Systemd lab, 22 steps, locally and in CI | pass |
| Dependency audits (`pip-audit`, `npm audit`) | no known vulnerabilities |
| Documentation commands parse against the real parsers | pass |
| Visual audit (all 41 synthetic reports, light, dark, 1440, 390 and 320 px, forced colours, print to PDF) | pass, emulated only |
| Manual acceptance: phones, screen readers, Safari, contrast themes, real print, e-mail clients, production Keycloak | **not run** |
| Owner decisions 1 to 9 of the deployment guide | **not taken** |
| Production smoke test (deployment guide, step 8) | **not run** |

The final counts are in the stage 12 PR description.

## Decisions the owner needs to take

From [SAKURA-REPORTS-DEPLOYMENT.md](SAKURA-REPORTS-DEPLOYMENT.md), section 0:
the revision to deploy, the window, the host name and certificate, the sign-in
methods, the Keycloak client and role (if used), when to turn the e-mail link
on, the first accounts, and retention. In addition:

- **DESIGN.md D5** (ECharts 6.1.0, reduced local build): in use since stage 3,
  still marked "awaiting confirmation" in DESIGN.md.
- **DESIGN.md D7**: decided by ADR 0001 (accepted 2026-12-14), but still listed
  as open in DESIGN.md.

Both need only the table updated once the owner confirms them; the code does
not depend on the wording.

## Risks and how they are contained

| Risk | Likelihood | Containment |
|---|---|---|
| A behaviour seen only on real devices or assistive technology (phone keyboard, VoiceOver, NVDA, Windows contrast themes, real print) | medium | manual checklist before or right after go-live; the viewer is read-only, so a defect affects presentation, not data |
| Production Keycloak differs from the tested 25.0.6 lab (realm settings, mappers, clock) | medium | install checks the issuer before enabling; local accounts keep working if Keycloak fails (lab step 20); level 1 or 3 of the withdrawal guide |
| The e-mail link reaches people before the viewer is proven | low | the link is turned on last (deployment step 9) and can be withdrawn alone and permanently with `email-link off` (lab step 22) |
| Controller update regresses runs, schedules or mail | low | 515 controller tests; lab steps 1, 7, 16 and 21; the controller backup in deployment step 2 |
| Accounts database damaged | low | the viewer stays down rather than showing reports; restore from an encrypted backup (lab step 19) |
| Two backups in the same second | very low | fixed in stage 12; the backup just made is never pruned |
| Going back below 1.1 on the controller | n/a | not tested and not supported; withdrawal leaves the controller at 1.1 with publication off |

## Go/no-go

Go, when all of these hold:

- the stage 12 PR is merged and CI is green on the revision chosen in
  decision 1;
- decisions 1 to 5 are recorded (6 if Keycloak is used);
- the manual checklist has been run at least for A (phone) and B1 to B4 (one
  screen reader on the sign-in, the list and a report) with no open blocker, or
  the owner accepts going live with those checks pending and records that;
  section G needs production and is run as part of the smoke test, before the
  e-mail link is turned on;
- someone who can follow the withdrawal guide is available during the window.

No-go, or stop and withdraw, when any check of the deployment guide fails, the
smoke test fails, or the controller's runs, schedules or mail change in any way
other than the added link.

## What happens next

1. The owner reviews the stage 12 PR and this report.
2. The manual checklist is run and recorded in
   [SAKURA-REPORTS-MANUAL-ACCEPTANCE.md](SAKURA-REPORTS-MANUAL-ACCEPTANCE.md).
3. With approval, the deployment guide is followed in one window.
4. After the smoke test, the e-mail link is turned on, and issue #41 can be
   closed with the recorded results.
