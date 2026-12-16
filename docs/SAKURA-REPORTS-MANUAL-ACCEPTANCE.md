# Sakura Reports 1.1: manual acceptance checklist

These checks need people, real devices, real assistive technology or paper.
The automated suites cannot run them. **None of them has been run.**

**Owner decision, 2026-12-16 (Release Candidate acceptance).** The checks on
physical phones (A), with screen readers (B), in Safari (C), with high
contrast (D1 to D3), on real paper (E) and in different e-mail clients (F1 to
F3) are **Waived by owner**. They were not tested and are not passed; they no
longer block the release. Keycloak, the reverse proxy, TLS and real reports
and messages are tested LIVE in production (rows marked "LIVE test in
production", and the LIVE tests of
[SAKURA-REPORTS-PRODUCTION-RUNBOOK.md](SAKURA-REPORTS-PRODUCTION-RUNBOOK.md)).

Statuses: **Waived by owner** (not tested, by decision), **Not run**, or after
a check **Pass**, **Fail** (with the issue number) or **Blocked** (with the
reason). Change a row only after doing the check, and write who ran it, when,
on what (device, browser and version, screen reader and version) and the
result. A waived check that is run later gets its real result.

What the automated suites already cover, so the manual checks can focus on
real hardware and real assistive technology:

- Chromium, Firefox and WebKit engines (Playwright, not Safari itself), both
  themes, 1440, 390 and 320 px, axe-core with no violations;
- emulated `forced-colors: active` and print media (emulation only switches
  the media query; it does not apply a real system palette or print);
- keyboard paths, focus order, disclosure widgets, chart keyboard readout;
- reflow without horizontal page scrolling at 320 px.

Use the review data or a production report approved for the check. Do not put
real report content in an issue or a screenshot attached to one.

## How to record a result

| Field | Example |
|---|---|
| Status | Pass |
| Run by | initials |
| Date | 2026-12-20 |
| Environment | iPhone 13, iOS 18.2, Safari |
| Notes / issue | none, or `#NN` |

## A. Physical phones

| # | Check | Status | Run by | Date | Environment | Notes / issue |
|---|---|---|---|---|---|---|
| A1 | iPhone, Safari: sign in, list, open a report from the list, back to the list | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| A2 | iPhone: open the "View full report" link from the Mail app; sign in; the same report opens | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| A3 | Android phone, Chrome: A1 | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| A4 | Android: open the link from the Gmail app; sign in; the same report opens | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| A5 | Portrait and landscape: no horizontal page scrolling; wide tables scroll inside their own box | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| A6 | Tap targets: filters, disclosure rows, chart host chips and "Data table" open with one tap, no wrong neighbour hit | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| A7 | The on-screen keyboard never covers the focused username or password field | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| A8 | Text size at the largest system setting: nothing clipped or overlapping | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| A9 | Charts: a tap shows the value; the data table matches the chart | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| A10 | Dark mode of the phone: the dark theme is used and readable | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |

## B. Screen readers

| # | Check | Status | Run by | Date | Environment | Notes / issue |
|---|---|---|---|---|---|---|
| B1 | NVDA with Firefox or Chrome (Windows): sign-in form labels, errors announced, focus lands on the first error | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| B2 | NVDA: report list read as a table or list with status and highest finding announced separately; paging announced | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| B3 | NVDA: report page headings navigable (H key); verdict band read in order: findings, report status, coverage, hosts | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| B4 | NVDA: finding groups expand and collapse, state announced; severity filter chips announce checked state | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| B5 | NVDA: a chart is announced with its title and summary; the keyboard readout gives values; "Data table" opens the same values | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| B6 | VoiceOver with Safari (macOS): B1 to B5 | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| B7 | VoiceOver on iPhone: sign in, open a report, expand a finding group, read a data table with swipe gestures | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| B8 | TalkBack on Android: the same as B7 | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| B9 | Status is never conveyed by colour alone: OK, Warning, Error, Unknown, Not applicable and Not run are read as words | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| B10 | The 404, 410, 503 and "no access" pages are announced with their heading and text | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |

## C. Safari (real browser, not the WebKit engine)

| # | Check | Status | Run by | Date | Environment | Notes / issue |
|---|---|---|---|---|---|---|
| C1 | macOS Safari, current version: sign in with a local account; session survives a reload; sign out ends it | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| C2 | Safari: Keycloak sign-in completes and returns to the requested report (the cookie flow across the identity provider) | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| C3 | Safari: charts draw, resize with the window, tooltips and keyboard readout work | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| C4 | Safari: no console error and no blocked resource (Content Security Policy) on list, report and sign-in | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| C5 | Safari with "Prevent cross-site tracking" on (the default): C1 and C2 still pass | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |

## D. High contrast and zoom

| # | Check | Status | Run by | Date | Environment | Notes / issue |
|---|---|---|---|---|---|---|
| D1 | Windows contrast theme (for example "Night sky" and "Desert") in Edge or Chrome: text, borders, focus rings and selected filter chips visible | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| D2 | Windows contrast theme: charts keep their own surface and stay readable; "Data table" gives every value | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| D3 | macOS "Increase contrast" and "Reduce transparency": nothing disappears | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| D4 | Browser zoom 200% and 400% on a desktop: reflow without horizontal page scrolling; nothing clipped | Not run | | | | LIVE test in production |
| D5 | "Reduce motion" on: no animation beyond instant state changes | Not run | | | | LIVE test in production |

## E. Real print

| # | Check | Status | Run by | Date | Environment | Notes / issue |
|---|---|---|---|---|---|---|
| E1 | Print a large report (40 hosts) to paper, A4, black and white: navigation and controls absent; every section present | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| E2 | Printed findings: all groups printed expanded, with recommendations | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| E3 | Printed figures: each chart printed as static values or its data table; values readable without colour | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| E4 | Page breaks do not cut a table row or a heading from its content | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| E5 | Print from Safari and from Chrome or Firefox: E1 to E4 hold in both | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| E6 | After printing, the screen view is as before (filters, open groups) | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |

## F. E-mail clients

| # | Check | Status | Run by | Date | Environment | Notes / issue |
|---|---|---|---|---|---|---|
| F1 | Outlook (desktop or web): the link is visible in the HTML message and opens the report after sign-in | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| F2 | Gmail web: F1 | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| F3 | A plain-text client or "view as plain text": the link is on its own line and complete | Waived by owner | | 2026-12-16 | | Not tested; waived at Release Candidate acceptance |
| F4 | Before/after comparison on a real message: apart from the link, the message is the same as before 1.1 | Not run | | | | LIVE test in production |
| F5 | A message of a report that was not published (for example publication off): no link | Not run | | | | LIVE test in production |

## G. Production identity and network (after deployment, with owner approval)

| # | Check | Status | Run by | Date | Environment | Notes / issue |
|---|---|---|---|---|---|---|
| G1 | Production Keycloak: an account with `sakura-reports-viewer` signs in | Not run | | | | LIVE test in production |
| G2 | Production Keycloak: an account without the role is refused and sees no report | Not run | | | | LIVE test in production |
| G3 | Role removed in Keycloak: access ends within the recheck interval (default 5 minutes) | Not run | | | | LIVE test in production |
| G4 | Account disabled in Keycloak: the session ends within the recheck interval | Not run | | | | LIVE test in production |
| G5 | Through the production proxy: HSTS, Content Security Policy and `Cache-Control: no-store` present on report pages | Not run | | | | LIVE test in production |
| G6 | Sign-in throttling sees real client addresses through the proxy: after 20 failed sign-ins from one workstation, another workstation still signs in | Not run | | | | LIVE test in production |

## Sign-off

| Role | Name | Date | Decision |
|---|---|---|---|
| Owner | | 2026-12-16 | Sections A, B, C, D1 to D3, E and F1 to F3 waived; not tested |
| LIVE tests in production | | | |

A row marked Fail or Blocked needs an owner decision before the release is
called accepted: fix first, or accept with a recorded reason.
