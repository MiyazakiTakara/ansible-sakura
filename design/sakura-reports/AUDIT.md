# Sakura Reports prototype: UX, accessibility and readability audit

Date: 2026-12-14. Scope: `prototype/` on the synthetic fixtures, Chromium
(Playwright) at 1440, 390 and 320 px, light and dark theme. Iteration 3 is the
last design iteration: chart groups, shorter default length, chart lifecycle
and a 40-host scale check. Its results come first. Iterations 2 and 1 are kept
below for reference.

## Iteration 3: results

| Check | Tool | Coverage | Result |
|---|---|---|---|
| Automated accessibility | axe-core 4, rule sets `wcag2a`, `wcag2aa`, `wcag21aa`, `best-practice`; every `<details>` (closed chart groups included) and every folded row opened before the scan | 20 screens (10 report variants and 2 reports on 40 hosts) × 2 themes × 3 widths = 120 scans | **0 violations** (one `region` finding on the scale banner fixed, see H6) |
| Reflow and overflow | `scrollWidth` compared with the viewport, everything opened | the same 120 loads, plus the 40-host reports with groups expanded | **none** |
| Runtime errors | `pageerror` and console errors | the list and all 37 reports, plus the 2 scale reports | **none** (one found and fixed, H5) |
| Interaction | `tools/clickthrough.js` | 77 behaviours (26 new) | **77/77 pass** |
| Chart lifecycle | `Sakura.viz.stats()` in the click-through | open, close, Expand all and Collapse all groups; resize; rotation | charts exist only in open groups, closing disposes them, and resize and rotation redraw at the new width |
| Contract and fixtures | `build_fixtures.py` and `build_scale.py` in `.venv` with ansible-core 2.20 | every operation event validated with `validate_operation`, assessment by `sakura_report_rules` | the 37 review reports rebuild byte for byte (no drift); 2 scale reports pass |
| Repository tests | `python -m unittest discover -s tests` in `.venv` | whole suite | **291 run, OK, 0 skipped** (before: 287 run, 2 errors and 16 skipped without `ansible`) |
| Chart dependencies | `npm ci`, `npm audit`, GitHub Advisory Database, licence fields, rebuild hash | echarts 6.1.0, zrender 6.1.0, tslib 2.3.0, esbuild 0.25.12 | 0 vulnerabilities; none in an affected range; reproducible build (SHA-256 `f8e9aa3e…`); zrender and tslib licences added to the vendor folder |
| New colour pairs | `contrast-check.py` | scope note on `--accent-soft`, scale banner on `--warn-bg`, both themes | ≥ 11.9:1 |
| Visual review | 48 screenshots plus crops, read one by one | every report type, both themes, 390 px, 40 hosts | issues below fixed |

### Click-through evidence (new steps)

```
PASS  Findings and the report's own group open, the rest closed
PASS  Charts in closed groups are not initialised ({"figures":17,"live":6})
PASS  Closed group has no chart SVG
PASS  Opening a group initialises its charts (6 -> 13)
PASS  Chart drawn at its real width after opening
PASS  Closing a group disposes its charts (13 -> 6)
PASS  Expand all groups opens every chart group
PASS  Collapse all groups closes them and frees every chart
PASS  Window resize redraws charts at the new width (ResizeObserver) (574 -> 818)
PASS  Scope note: filter states it affects Visual summary only
PASS  Filtered state named in text and on every group header
PASS  Host filter leaves Requires attention untouched
PASS  Unfiltered: group headers carry no scope note
PASS  A lone chart in a row spans the full width
PASS  Long report opens only urgent checks
PASS  Every chart, open or closed, has an accessible name
PASS  Rotation to landscape: charts follow the new width, no overflow
PASS  Rotation back to portrait: phone layout restored
PASS  Scale set: banner says the data is the scale-test set
PASS  Scale set: 40 host chips sit behind Choose hosts
PASS  Scale set: plain OK rows fold behind a button
PASS  Scale set: the button reveals every folded row of its table (32 rows)
PASS  Scale set: hosts with findings are never folded
PASS  Scale set: ranking charts draw at most 20 rows and say so
PASS  Scale set: the data table still lists every mount
PASS  Back to review fixtures removes the banner
```

### Problems found and fixed in iteration 3

| # | Problem | Found by | Fix |
|---|---|---|---|
| H1 | Every check of an unreachable host opened by default (each carries `execution.*` and `measurement.missing_or_ambiguous` findings), so the Security report barely got shorter | Measuring open panels | Those findings, and failed-execution rows, no longer open a panel. They stay grouped in Requires attention, Hosts and Coverage. |
| H2 | At 40 hosts the filesystem chart had 80 bars (over 1,200 px), and other ranking charts were as long | Scale screenshots | At most 20 rows, with a note naming which 20; the data table keeps all rows. |
| H3 | Scatter labels piled up at 40 points | Scale screenshots | Over 12 points, only points beyond a threshold are named. |
| H4 | Folding OK rows first hid hosts whose status was OK but that had findings (disk or memory above a threshold) | Click-through on scale data | A row with a finding for that host and check, or a flagged cell or gauge, never folds. |
| H5 | The Updates report crashed: findings without a `check` fed the fold rule | Smoke run | Findings without a check are ignored by the fold rule. |
| H6 | The scale banner sat outside the landmarks (axe `region`) | axe | The banner moved into the header. |
| H7 | A 648 px ranking chart sat next to a 280 px scatter, leaving a large empty card | Scale screenshots | Charts pair only when their heights are within 1.8×; otherwise each spans the row. |
| H8 | Cards in one row had different heights | Visual review | Grid rows stretch, content stays at the top. |

### Open issues, status

| # | Issue | Status |
|---|---|---|
| N1 | Phone rotation kept the phone layout until the next render | Fixed: the 720 px breakpoint rebuilds the options, and a shared `ResizeObserver` resizes the charts (tested) |
| N2, O5 | No NVDA, VoiceOver or physical phone test | Open: stage 9 of `IMPLEMENTATION-PLAN.md` |
| N3 | Chart bundle loaded on every page | Open: production loads it only on report pages (stage 9) |
| N4 | Comprehensive report too long | Fixed: collapsible groups and the urgent-only open rule (−24% desktop, −28% phone) |
| O4 | Nothing renders without JavaScript | Open: D9, stage 8 renders server-side |
| O6 | Thresholds held in a UI-side table | Open: D7, stage 0 |
| N5 | The scale-test fixture selector uses `document.write` in `app.html` | Prototype only; production has no fixture switch |

### Anti-slop delivery gate, iteration 3 (antislop, mode: during)

- **Hard gate:** no em dashes in new copy; no overflow (120 scans). The cap
  notes name what is drawn, so no numbers are invented. The scale data is
  labelled as synthetic on every screen. Every new control does what it says
  (26 new click-through steps), and both themes were audited. PASS.
- **Purpose gate:** no new colours apart from existing tokens; no new chart
  types or modules; no animation. PASS.
- **Liveliness:** dials unchanged (1/2/1). Shorter default pages make the key
  figures band and Requires attention dominate the first screens. PASS.

## Iteration 2: results

| Check | Tool | Coverage | Result |
|---|---|---|---|
| Automated accessibility | axe-core 4, `wcag2a`, `wcag2aa`, `wcag21aa`, `best-practice`, every `<details>` opened (chart data tables included) | 18 screens (10 report variants) × 2 themes × 3 widths = 108 scans | **0 violations** |
| Reflow and overflow | `scrollWidth` vs viewport, all disclosures open | the same 108 loads | **none** |
| Runtime errors | `pageerror` and console errors/warnings | list plus all 37 reports, chart builders included | **none** |
| Interaction | `tools/clickthrough.js` | 51 behaviours (20 new) | **51/51 pass** |
| Chart palettes | dataviz `validate_palette.js` | categorical and status, both themes | pass, two documented warnings with relief |
| Text on chart marks (SVG, not seen by axe) | `contrast-check.py` and a ramp scan | heatmap labels at 101 points per theme, state cells | ≥ 4.6:1 after fixes |
| Visual review | 40 screenshots plus crops, read one by one | every report type, both themes, 390 px | issues below fixed |
| Bundle | esbuild, `npm audit` | ECharts 6.1.0 reduced | 625 KB, 213 KB gzip, 0 vulnerabilities |

### Chart palette validation

```
Categorical light #8B3457 #C07A12 #008CA6 #5A4FB0 #3E8A3A on #FFFFFF
  PASS lightness band, chroma floor, CVD (worst adjacent dE 13.5 deutan),
  normal-vision floor (17.7), contrast >= 3:1
Categorical dark  #D06A97 #C28420 #1AA6C2 #7F74E0 #4AA548 on #1D191D
  PASS all five checks (worst adjacent CVD dE 10.0, normal 16.7)
Status light ok/warn/err/unknown #2F8A5B #C98A10 #B3364F #5A62A8
  PASS; WARN contrast: warn #C98A10 is 2.95:1 on white -> relief: every
  warning mark has a printed value or label, a legend and a data table
Status dark #3FA56F #C38F2A #E0607A #8A92E0
  PASS; WARN CVD ok/warn dE 7.2 (protan, inside the 6-8 floor band) -> legal
  with secondary encoding: legend order, printed counts, status words in tables
```

### Text on chart marks

| Pair | Light | Dark |
|---|---|---|
| Heatmap label, lower half of ramp (ink) | ≥ 4.86 | ≥ 4.83 |
| Heatmap label, upper half (inverse ink) | ≥ 4.63 | ≥ 4.66 |
| Backup grid OK / Error / Not performed (tag pairs) | 6.96 / 6.86 / 6.26 | 7.94 / 7.52 / 6.58 |
| Threshold label on warning band | 6.01 | 5.80 |

### Click-through evidence (new steps)

```
PASS  Hero shows findings total
PASS  Every rendered chart has an SVG and an accessible name
PASS  Every chart has a data table twin
PASS  Arrow key on a chart announces the exact value ("1 of 33. Extended diagnostics, OK: 6. Press Enter to open the check")
PASS  Enter on a chart point opens the check (check-diagnostyka-rozszerzona-yml)
PASS  Data table opens under the chart
PASS  Host chip removes that host from charts and tables (6 -> 5)
PASS  At least one host always stays selected
PASS  All hosts restores every host
PASS  Expand all opens every visible check
PASS  Collapse all closes every check
PASS  Execution runs are collapsed by default
PASS  Short report ID shown, full ID on the copy button
PASS  Copy ID copies the full ID and says so
PASS  Sticky section index does not cover the section heading (index ends at 45 px, heading at 64 px)
PASS  Phone: finding filters start folded
PASS  Phone: Filter findings opens the filters
PASS  Phone: no horizontal overflow
PASS  Phone: list filters start folded
PASS  List shows readable maintenance title
```

The 31 steps of iteration 1 still pass.

### Problems found and fixed in iteration 2

| # | Finding | Severity | Fix |
|---|---|---|---|
| G1 | Updates "Composition" bar stacked held packages next to security and other, although both are subsets of candidates and overlap | High (honesty) | Removed; chart stacks security vs other, held is its own chart |
| G2 | Heatmap labels below 4.5:1 on mid-ramp cells in both themes; no ink switch point fixes a continuous ramp | High | Ramp with a luminance step at the midpoint (new token `viz-seq-1b`) |
| G3 | Backup grid: white text on green "OK" cells, 4.28:1 light and lower in dark (SVG, missed by axe) | High | Cells use the status tag pairs |
| G4 | Charts in a one-column grid grew to the width of their data tables: up to 412 px sideways scroll at 320 px | High | `minmax(0, 1fr)` on the chart grid and the figure |
| G5 | Group regions named like the result categories ("Backup", "Updates") | Medium | Regions named "Visual summary: …" |
| G6 | Run timeline heading skipped a level under Execution | Medium | Level 3 heading |
| G7 | Matrix "not in scope" and "not applicable" words faded with opacity to 3.96:1 | Medium | Secondary ink, no opacity |
| G8 | Charts drawn for one finding, one host or one state (a 100% single bar) | Medium | Data-justified rule: such charts are left out, facts become tiles |
| G9 | "Host failed or unreachable" painted in measurement red | Medium (axes) | Execution states use the dark neutral |
| G10 | Threshold labels overprinted ("7 d" and "30 d", "75%" and "90%") and rotated on desktop | Medium | Labels above the line on desktop, rotated only on phones |
| G11 | Phones: heatmap headers and value-axis ticks collided; CPU column chart dropped host names | Medium | Wrapped headers, fewer ticks with overlap hiding, CPU as horizontal bars |
| G12 | Archive size axis printed raw bytes (10,000,000) | Low | Axis uses the same byte format as the labels |
| G13 | Before marker hidden under After when both were equal | Low | Before is a ring, After a smaller diamond inside it |
| G14 | Donut legend touched the ring on phones | Low | Legend below the ring under 720 px |
| G15 | Histogram used category bins, thresholds fell inside a bin | Low | Value-axis bins of 5%, thresholds on bin edges |

### Iteration 1 open issues, status

| # | Issue | Status |
|---|---|---|
| O1 | Phone filters fill the first screen | Fixed: folded behind a button under 720 px |
| O2 | Host × check matrix scrolls sideways on phones | Improved: transposed (checks in rows), sticky header and column, glyph-only cells on phones |
| O3 | Long Execution table | Fixed: runs table collapsed, timeline above it |
| O4 | Nothing renders without JavaScript | Open, production decision D9 (charts would enhance server-rendered tables) |
| O5 | No NVDA/VoiceOver or physical phone test | Open, implementation acceptance |
| O6 | Thresholds as a UI-side table | Open, D7 |

### New open issues

| # | Issue | Impact | Proposal |
|---|---|---|---|
| N1 | Charts are built for the viewport width at render time; rotating a phone keeps the phone layout until the next render | Low | Rebuild on breakpoint change in production |
| N2 | Screen-reader experience of the arrow-key chart readout not tested with NVDA/VoiceOver | Medium | Part of O5 |
| N3 | The prototype loads the chart bundle on every page, the production page would load it only on report pages | Low | D9 |
| N4 | Comprehensive report is long (16 charts plus all evidence) | Medium for review | Visual review decides whether to fold some chart groups by default (D11) |

## Anti-slop delivery gate, iteration 2 (antislop, mode: during)

Hard gate: no em dashes in new copy; no overflow at 320/390 px (108 scans); no
invented numbers (every chart value is a stored fixture field produced by the
repository's code; no history is generated, line/area/sparkline are only
described); every chart and control does something (51-step click-through);
empty states: groups without justifying data are omitted, failed probes and
untimed runs are listed; text on marks measured; both themes audited. PASS.

Purpose gate: chart colour only for state, severity, magnitude or identity, each
role validated; no gradients or glow; no animation (MOTION 1). PASS.

Liveliness: dials unchanged (1/2/1); the key-figures band is the focal point and
the findings total its one 48-px number; plum stays the one accent. PASS.

# Iteration 1 (reference)

## Method

| Check | Tool | Coverage |
|---|---|---|
| Automated accessibility | axe-core 4, rule sets `wcag2a`, `wcag2aa`, `wcag21aa`, `best-practice`, all `<details>` opened before scanning | 15 screens × 2 themes × 3 widths = 90 scans |
| Reflow and overflow | `scrollWidth` vs viewport | the same 90 page loads |
| Contrast of design tokens | antislop `contrast-check.py` (WCAG 2.x formula) | 27 token pairs, both themes |
| Interaction | scripted click-through (`tools/clickthrough.js`) | 31 behaviours, keyboard included |
| Runtime errors | `pageerror` and console listeners | every scripted page |
| Visual review | full-page screenshots, read one by one | all report variants, both themes, mobile |
| Data honesty | fixtures built with the repository's own validator and rules v3 | 36 reports |

## Results

**axe-core: 0 violations** after fixes (90 scans). **Overflow: none** at 1440,
390 and 320 px. **Runtime errors: none.** **Click-through: 31/31 pass.**

### Contrast (computed, not estimated)

| Pair | Light | Dark |
|---|---|---|
| ink on page | 13.81 | 15.44 |
| secondary text on surface | 7.39 | 7.60 |
| accent text / button | 7.70 | 7.37 (button text 7.54) |
| OK tag | 6.96 | 7.94 |
| Warning tag | 6.49 | 8.96 |
| Error tag | 6.86 | 7.52 |
| Unknown tag | 7.69 | 7.63 |
| Not applicable tag | 6.26 | 6.58 |
| severity high / medium text on surface | 7.17 / 5.93 | 8.28 / 10.66 |

Decorative rules (`line`, `line-strong`) are below 3:1 by design; every
control boundary uses the separate `control` token (3:1).

### Click-through evidence

```
PASS  Deep link without session redirects to sign-in with next
PASS  Sign-in names the report it will open
PASS  Empty local form shows field errors
PASS  Focus moves to first invalid field
PASS  Wrong password shows generic sign-in error, next kept
PASS  Local sign-in returns to the exact report
PASS  Sign out ends session and shows notice
PASS  External or malformed next is replaced by /reports
PASS  Theme toggle switches theme and keeps focus on toggle
PASS  List shows 15 rows on page 1
PASS  Pagination Next opens page 2
PASS  Status filter keeps only Error rows
PASS  Clear filters resets the list
PASS  Search filters by host and keeps focus in the field
PASS  No-match state explains and offers Clear filters
PASS  Order Oldest first puts the legacy report first
PASS  Clicking anywhere on a row opens the report
PASS  Unchecking Medium hides medium findings (16 -> 10)
PASS  Host filter keeps only findings for that host
PASS  Enter on a finding expands affected items
PASS  View measurement opens the check and highlights the row
PASS  Matrix cell jumps to its measurement
PASS  Section index scrolls to Coverage
PASS  Only checks with problems hides clean checks (22 -> 12)
PASS  Check summary toggles its details
PASS  Expired report shows 410 page
PASS  Invalid report shows validation page
PASS  Path-like report ID is treated as not found
PASS  First Tab reaches Skip to content
PASS  Skip link moves focus to main
PASS  No JavaScript errors during click-through
```

## Problems found and fixed during the audit

| # | Finding | Severity | Fix |
|---|---|---|---|
| F1 | Check panels grew to the width of their widest table: 130 px horizontal scroll on mobile (maintenance, timed-out report) | High | `grid-template-columns: minmax(0, 1fr)` on the check body |
| F2 | Wide tables scrollable but not reachable by keyboard (axe `scrollable-region-focusable`) | High | Table containers focusable |
| F3 | Pager overflowed by 1 px at 320 px | Medium | Pager wraps |
| F4 | Heading order skipped a level in Execution | Medium | Correct heading level |
| F5 | Verdict band and Coverage section both exposed as "Coverage" landmarks | Medium | Verdict cells are groups, not landmarks |
| F6 | Matrix glyphs inherited link colour, so all states looked the same; legend glyphs invisible | High | Status colour on cells and legend |
| F7 | Severity filter chips drew nested borders | Medium | Child selector |
| F8 | "Not applicable (nothing configured to check)" stated a reason the report does not contain | High (honesty) | "Reported as not applicable" |
| F9 | Heartbeat value shown as a bare number (5820) | Medium | Shown as age (1.6 h) with limit |
| F10 | Generic fallback findings ("Check reported an error") listed before concrete risks | Medium | Order: execution failures, concrete risks, fallbacks |
| F11 | Expired certificate titled "Certificate expiring" | Medium | "Certificate expired" for the critical case |
| F12 | Five application checks with zero applicable hosts took five panels | Low | One sentence per area, details under Coverage |
| F13 | "Not recorded" and "Not applicable" merged in the coverage bar | Medium | Separate segments and explanation in the check |
| F14 | Findings as separate cards produced a long, airy page | Medium | One ruled list |

## Open issues (not fixed, for decision)

| # | Issue | Impact | Proposal |
|---|---|---|---|
| O1 | On phones the four list filters fill the first screen | Medium | Collapse filters behind a "Filters" disclosure below 720 px |
| O2 | The host × check matrix with 27 checks scrolls sideways on phones | Low | Acceptable (sticky host column); alternatively a per-host list on phones |
| O3 | Comprehensive reports have a long Execution table (24 runs) | Low | Collapse after 10 rows |
| O4 | Prototype renders in the browser; without JavaScript nothing shows | High for production | Server-side rendering (decision D9) |
| O5 | Not tested with NVDA/VoiceOver or on a physical phone | Medium | Part of implementation acceptance |
| O6 | Thresholds are a UI-side table keyed by rules version | Medium | Store them additively in the assessment (D7) |

## Anti-slop delivery gate, iteration 1 (antislop, mode: during)

Hard gate: no em dashes in written copy; no overflow at 320/390 px; no
invented statistics (every number is a fixture value produced by the
repository's code, and fixtures are labelled synthetic); no testimonials or
people; no logo created (wordmark is text); no navigation to missing pages
(top bar has only Reports, theme and sign-out); all text ≥ 4.5:1; every
control does something (31-step click-through); empty, loading and error
states exist for list and report; keyboard and focus verified; both themes
audited; no claims about security or compliance. PASS.

Purpose gate: no gradients, glow or glass; icons are product-specific glyphs
for measurement states; monospace limited to identifiers; no badges without a
state; one shadow (sign-in card, the only floating element). PASS.

Liveliness: dials declared (1/2/1); one focal point per screen (verdict band,
sign-in card, list table); one accent (plum); identity motif (severity
meter). PASS.
