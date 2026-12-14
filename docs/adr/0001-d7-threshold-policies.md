# ADR 0001 (D7): where the viewer gets thresholds and direction

- Status: accepted by the owner on 2026-12-14 (Sakura Reports, issue #41, stage 0).
- Scope: the assessment snapshot (RF-03), the future report viewer, rules v4.
  No change to e-mail, the TUI, playbooks, schedules or report status.

## Context

The viewer draws threshold bands and "above threshold" wording, for example on
disk, inode, memory and certificate charts. It needs the levels that were used
for each saved report.

Facts from the repository (`origin/main`, 7d5c574):

- **Fixed thresholds.** `sakura_report_rules.py` has a fixed table,
  `THRESHOLDS = {"disk": (75, 90), "inode": (75, 90), "memory": (85, 95),
  "tls": (30, 7)}`. The direction is implicit: the first three are "higher is
  worse", `tls` is "lower is worse".
- **Identical across versions.** The git history shows the same table in rules
  v1 (ce0c8e9), v2 (3992aa5) and v3 (838c6c4). Only the rule set changed.
- **What is saved.** Every saved assessment stores `rules_version`, the
  findings (`rule_id`, `severity`, `recommendation`, `metric`) and the severity
  counts. It does not store the levels.
- **Nothing else reads the assessment.** E-mail (`sakura_report_html.py`), the
  TUI and the console do not read it. `sakura_jobs.py` reads only
  `assessment.checks` for the scheduled-profile coverage check.
- **No recalculation.** The approved plan forbids recalculating historical
  assessments. Thresholds must come from an explicitly declared policy, never
  from a metric's type or unit.

## Options

| | (a) Additive `assessment.policies` from rules v4 | (b) Viewer table keyed by `rules_version` |
|---|---|---|
| Source of truth | The saved report itself | Code in the viewer |
| Old reports (v1 to v3) | No levels stored; needs a fallback | Works through the table |
| New policies (registry `display`, rules v4+) | Stored with the report that used them | Every change needs a viewer release and a table entry |
| Second source of definitions | No | Yes: the viewer duplicates the rules module |
| Per-host or overridden levels in future | Recorded as used | Cannot be represented |
| E-mail and TUI | Unchanged (they ignore the assessment) | Unchanged |
| Size cost | A few hundred bytes per report | None |

## Decision

**Option (a), with a frozen history table for v1 to v3 kept in the rules
module.** This is not a viewer table.

1. **Policy model in `sakura_report_rules.py`.** Each policy has:
   - a name;
   - a unit from the catalogue;
   - a direction: `higher_is_worse`, `lower_is_worse` or `outside_range`;
   - `warning` and `high` levels (a range for `outside_range`);
   - its `rule_id`, title and recommendation.

   The current four policies are expressed this way, with unchanged values.
   Registry `display` blocks (stage 1a) may reference a policy by name only.
2. **Rules v4 stores the policies it applied.** Each assessment gets
   `assessment.policies`: one entry per policy, with the name, unit, direction
   and levels. Findings are unchanged, apart from new rules added in v4. The
   assessment also records the policies whose fields were evaluated without
   producing a finding, so the viewer can draw "within threshold" bands.
3. **History table.** The rules module gets
   `HISTORICAL_POLICIES = {1: ..., 2: ..., 3: ...}`, built from the values
   verified above. It is frozen and covered by a snapshot test. The viewer
   reads levels from `assessment.policies` when present, otherwise from this
   table by `rules_version`. It never reads the current rules for an old
   report.
4. **Fallback.** A report with no assessment, an unknown `rules_version` or an
   unknown policy name shows findings as saved, with neutral charts: no bands,
   no warning colours, no threshold wording.
5. **Saved assessments are never recalculated.** Publication (stage 1) copies
   the stored assessment after validating its shape, and never calls
   `assessment()` on an old report.

## Consequences

- **E-mail, TUI and job checks.** E-mail and the TUI are unaffected, and the
  `sakura_jobs.py` coverage check reads only `checks`. Tests assert that the
  e-mail bytes stay identical for the same report under rules v3 and v4.
- **Upgrade test.** `tests/reporting_upgrade.py` and `test_reporting_rules.py`
  assert `rules_version == 3` today, so rules v4 updates those assertions.
  Reports saved with v3 stay as they are.
- **Size.** Each new report grows by the policies block, under 1 KiB.
- **When rules v4 ships.** It ships with stage 1a, the first change that
  needs declared policies. Stage 1 (publication) does not depend on it: it
  validates and passes through `policies` when present.

## Tests required when v4 ships

- History snapshot: `HISTORICAL_POLICIES` equals the git-verified values for
  v1 to v3.
- A v4 assessment contains `policies`, and findings for existing fixtures are
  identical to v3 except for the version number.
- E-mail and TUI output is byte-identical between v3 and v4 for the same
  report.
- A policy with `lower_is_worse` (tls) and one with `outside_range` produce
  the right findings. A field without a policy produces no threshold finding
  and no band.
- A stored v3 report is published and displayed with levels from the history
  table, and is never recalculated.
