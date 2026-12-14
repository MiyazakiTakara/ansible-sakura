# Sakura Reports design stage (issue #41)

Mock-ups and a clickable prototype for the optional read-only report viewer.
Design only: nothing here is installed, imported by the controller or used by
e-mail, playbooks or schedules.

- `DESIGN.md`: design assumptions, design system and decisions for approval
- `AUDIT.md`: UX, accessibility and readability audit
- `REVIEW.md`: review guide (PL): local preview, every variant, the charts, questions for D5, D6, D11 and D12
- `prototype/index.html`: catalogue of every screen and state; open it in a browser
- `screenshots/`: light and dark screenshots (20 views each)
- `prototype/vendor/echarts/`: vendored chart engine, rebuilt with `tools/echarts/`
- `fixtures/build_fixtures.py`: regenerate the synthetic reports
  (`python3 design/sakura-reports/fixtures/build_fixtures.py`)
- `tools/`: optional Playwright checks (`npm install` in `tools/`, then
  `node audit.js <abs path to prototype> <report ids…>`)

All data is synthetic: invented host names, `example.edu` endpoints and values.
