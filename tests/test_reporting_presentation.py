"""Stage 1a (issue #41): registry-driven presentation, versioned contracts, rules v4."""
import copy
import json
import math
from pathlib import Path
import re
import tempfile
import os
import unittest
from unittest.mock import patch

import sakura_report_format as fmt
import sakura_report_publish as publish
import sakura_report_registry as registry
import sakura_report_rules as rules
from sakura_console import render
from sakura_report_html import report_html
from sakura_report_model import stamp
from sakura_report_registry import Chart, Field, Stat, display

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = sorted((ROOT / "design" / "sakura-reports" / "fixtures" / "reports").glob("*.json")) + sorted(
    (ROOT / "design" / "sakura-reports" / "fixtures" / "scale").glob("*.json"))
SNAPSHOT = json.loads((ROOT / "tests" / "data" / "metric-contract-v1.json").read_text())
DEMO = "sakura-demo-metrics.yml"


def demo_check(display_block=None):
    """A synthetic, test-only playbook registration (never in production CHECKS)."""
    return registry.Check(
        "application", "operations",
        fields=(("Queue depth", "count"), ("Heap used percent", "percent"), ("Heap bytes", "count"),
                ("Role", "text"), ("Temperature celsius", "decimal"), ("Leader address", "ip"),
                ("Engine version", "version"), ("Mode", "enum")),
        patterns=((r"Volume " + registry.PATH + " percent", "percent"),),
        required_ok=("Queue depth", "Heap used percent"),
        display=display_block, choices=(("Mode", ("primary", "replica")),))


def demo_display(**overrides):
    fields = {
        "Queue depth": Field("Queue depth", "count", noun="jobs"),
        "Heap used percent": Field("Heap used", "percent", policy="memory"),
        "Heap bytes": Field("Heap size", "bytes"),
        "Role": Field("Role", "text"),
        "Temperature celsius": Field("Temperature", "celsius", policy="demo_temperature"),
        r"Volume " + registry.PATH + " percent": Field("Volume {match}", "percent"),
    }
    fields.update(overrides.pop("fields", {}))
    args = dict(stats=(("Heap used percent", "max"), ("Queue depth", "sum")),
                charts=(Chart("bullet", "Heap used percent", "Which hosts use the most heap?"),
                        Chart("bar", "Queue depth", "Which hosts have the longest queues?")))
    args.update(overrides)
    return display("Demo metrics", fields, **args)


DEMO_POLICY = rules.Policy("demo_temperature", "celsius", "higher_is_worse", 70, 85, None, "demo.temperature",
                           "Temperature above threshold", "Review cooling and sustained load on the host.")


def event(metrics, status="OK", host="node"):
    return {"type": "operations", "host": host, "status": status, "metrics": metrics}


def report(playbook, *events):
    hosts = sorted({e["host"] for e in events})
    r = {"title": "Synthetic", "target": "linux", "started": "2026-12-14T07:00:00+00:00",
         "finished": "2026-12-14T07:00:05+00:00", "status": "OK", "delivery": {"status": "Nie wysłano"},
         "runs": [{"task": playbook, "playbook": playbook, "rc": 0, "expected_hosts": hosts,
                   "metric_contract_version": 1, "note": "",
                   "events": list(events) + [{"type": "stats", "hosts": {h: {"ok": 2} for h in hosts}}]}]}
    stamp(r, "20261214T070005-0123456789ab")
    return r


class CompatibilityTests(unittest.TestCase):
    def test_stored_assessments_are_reproduced_exactly_by_rules_v4(self):
        compared = 0
        for path in FIXTURES:
            stored = json.loads(path.read_text())
            if "assessment" not in stored:
                continue
            fresh = copy.deepcopy(stored)
            fresh.pop("assessment")
            new = rules.assessment(fresh)
            self.assertEqual(new["rules_version"], 4)
            for key in ("checks", "findings", "severity_counts"):
                self.assertEqual(new[key], stored["assessment"][key], path.name + " " + key)
            compared += 1
        self.assertEqual(compared, 38)

    def test_saved_assessments_are_never_recalculated_for_display_or_publication(self):
        stored = json.loads(FIXTURES[-1].read_text())
        with patch("sakura_report_rules.assessment", side_effect=AssertionError("recalculated")):
            levels = rules.policies_for(stored["assessment"])
            with tempfile.TemporaryDirectory() as d:
                target = Path(os.path.realpath(d)) / "p"
                target.mkdir(mode=0o750)
                publish.publish_file(FIXTURES[-1], target)
                out = json.loads((target / FIXTURES[-1].name).read_text())
        self.assertEqual(out["assessment"]["findings"], stored["assessment"]["findings"])
        self.assertEqual(stored["assessment"]["rules_version"], 3)
        self.assertEqual(levels["disk"]["warning"], 75)  # from the frozen history table

    def test_history_table_is_frozen_and_matches_rules_v1_to_v3(self):
        expected = {"disk": (75, 90, None, "higher_is_worse"), "inode": (75, 90, None, "higher_is_worse"),
                    "memory": (85, 95, None, "higher_is_worse"), "tls": (30, 7, 0, "lower_is_worse")}
        for version in (1, 2, 3):
            table = {p["name"]: (p["warning"], p["high"], p["critical"], p["direction"])
                     for p in rules.HISTORICAL_POLICIES[version]}
            self.assertEqual(table, expected)
        for name, p in rules.POLICIES.items():
            self.assertEqual((p.warning, p.high, p.critical, p.direction), expected[name])
        self.assertEqual(dict(rules.THRESHOLDS), {k: v[:2] for k, v in expected.items()})

    def test_unknown_or_missing_rules_version_gets_no_levels(self):
        self.assertIsNone(rules.policies_for(None))
        self.assertIsNone(rules.policies_for({"rules_version": 99, "findings": []}))
        new = rules.assessment(report("oom-audyt.yml", event({"OOM kills last 24h": 0, "Victims": []})))
        self.assertEqual(rules.policies_for(new), {})

    def test_v4_records_the_policies_it_applied(self):
        r = report("diagnostyka-rozszerzona.yml", event({
            "CPU busy percent": 5, "Memory total MiB": 4096, "Memory used percent": 50, "Swap total MiB": 0,
            "Swap used MiB": 0, "Uptime seconds": 100, "Disk percent /": 80}))
        a = rules.assessment(r)
        self.assertEqual([p["name"] for p in a["policies"]], ["disk", "memory"])
        self.assertEqual([f["rule_id"] for f in a["findings"]], ["disk.capacity"])
        self.assertEqual(a["policies"][0], {"name": "disk", "unit": "percent", "direction": "higher_is_worse",
                                            "warning": 75, "high": 90, "critical": None,
                                            "rule_id": "disk.capacity", "title": "Filesystem usage above threshold",
                                            "fields": [["diagnostyka-rozszerzona.yml",
                                                        "Disk percent " + registry.PATH]]})

    def test_email_and_text_output_are_identical_under_v3_and_v4(self):
        for path in FIXTURES:
            stored = json.loads(path.read_text())
            fresh = copy.deepcopy(stored)
            fresh["assessment"] = rules.assessment({k: v for k, v in fresh.items() if k != "assessment"})
            self.assertEqual(report_html(fresh), report_html(stored), path.name)
            self.assertEqual(render(fresh), render(stored), path.name)

    def test_contract_v1_snapshot_is_unchanged(self):
        self.assertEqual(SNAPSHOT["version"], 1)
        self.assertEqual(set(SNAPSHOT["checks"]), set(registry.CHECKS))
        for name, check in registry.CHECKS.items():
            snap = SNAPSHOT["checks"][name]
            self.assertEqual(check.adapter, snap["adapter"], name)
            fields = registry.contract_fields(check, 1)
            for key, kind in snap["fields"].items():
                self.assertEqual(fields.get(key), kind, name + ": " + key + " changed or disappeared")
            self.assertEqual([list(p) for p in check.patterns], snap["patterns"], name)
            self.assertEqual(list(check.required_ok), snap["required_ok"], name)

    def test_split_disk_and_inode_patterns_accept_exactly_the_original_keys(self):
        original = r"(?:Disk|Inode) percent " + registry.PATH
        patterns = [p for p, _ in registry.CHECKS["diagnostyka-rozszerzona.yml"].patterns]
        for key in ("Disk percent /", "Inode percent /var/lib", "Disk percent", "Disk percent var",
                    "Disks percent /", "Inode percent /" + "a" * 159, "Inode percent /" + "a" * 160,
                    "Disk percent /tmp<x>", "disk percent /"):
            self.assertEqual(bool(re.fullmatch(original, key)),
                             any(re.fullmatch(p, key) for p in patterns), key)

    def test_v2_kinds_leave_every_v1_event_unchanged(self):
        events = 0
        for path in FIXTURES:
            for run in json.loads(path.read_text())["runs"]:
                for e in run["events"]:
                    if e["type"] == "operations":
                        events += 1
                        self.assertTrue(registry.validate_operation(run["playbook"], e))
                        self.assertTrue(registry.validate_operation(run["playbook"], e, 1))
        self.assertGreater(events, 1000)

    def test_unknown_future_contract_version_is_not_guessed(self):
        e = event({"OOM kills last 24h": 0, "Victims": []})
        self.assertFalse(registry.validate_operation("oom-audyt.yml", e, registry.VERSION + 1))
        self.assertFalse(registry.validate_operation("oom-audyt.yml", e, "1"))

    def test_fields_are_versioned_and_retired_fields_still_validate_old_runs(self):
        check = demo_check()
        versioned = registry.Check(check.category, check.adapter, check.fields, required_ok=check.required_ok,
                                   choices=check.choices, revisions=((2, registry.Revision(
                                       add=(("New field", "count"),), retire=("Role",))),))
        with patch.object(registry, "VERSION", 2):
            self.assertNotIn("New field", registry.contract_fields(versioned, 1))
            self.assertIn("Role", registry.contract_fields(versioned, 1))
            self.assertIn("New field", registry.contract_fields(versioned, 2))
            self.assertNotIn("Role", registry.contract_fields(versioned, 2))


class ExtensibilityTests(unittest.TestCase):
    def setUp(self):
        registry._checks[DEMO] = demo_check(demo_display())
        rules._POLICIES[DEMO_POLICY.name] = DEMO_POLICY

    def tearDown(self):
        registry._checks.pop(DEMO, None)
        rules._POLICIES.pop(DEMO_POLICY.name, None)

    def test_production_registry_and_policies_pass_the_self_check(self):
        registry._checks.pop(DEMO)
        rules._POLICIES.pop(DEMO_POLICY.name)
        self.assertEqual(rules.self_check(), [])

    def test_every_registered_field_resolves_to_a_presentation(self):
        self.assertEqual(rules.self_check(), [])
        for name, check in registry.CHECKS.items():
            for key, kind in check.fields:
                spec = registry.field_spec(name, key, rules.POLICY_UNITS)
                self.assertIn(spec["unit"], registry.UNITS, name + key)
                self.assertIn(kind, registry.UNITS[spec["unit"]].kinds, name + key)
        self.assertIsNone(registry.field_spec("unknown.yml", "x"))
        self.assertIsNone(registry.field_spec(DEMO, "Unregistered key"))

    def test_new_playbook_is_assessed_with_its_declared_policies_only(self):
        hot = {"Queue depth": 7, "Heap used percent": 96, "Heap bytes": 2**31, "Role": "primary",
               "Temperature celsius": 72.5, "Leader address": "2001:db8::1", "Engine version": "7.2.4",
               "Mode": "primary", "Volume /data percent": 99}
        r = report(DEMO, event(hot), event({**hot, "Heap used percent": 10, "Temperature celsius": 40.0}, host="b"),
                   event({}, "UNKNOWN", host="c"))
        a = rules.assessment(r)
        found = [(f["host"], f["rule_id"], f["severity"], f.get("metric")) for f in a["findings"]]
        self.assertEqual(found, [("c", "measurement.incomplete", "medium", None),
                                 ("node", "memory.pressure", "high", "Heap used percent"),
                                 ("node", "demo.temperature", "medium", "Temperature celsius")])
        # The volume field has no policy: 99 percent produces no finding (neutral).
        self.assertEqual({p["name"] for p in a["policies"]}, {"memory", "demo_temperature"})
        self.assertEqual(registry.field_spec(DEMO, "Volume /data percent", rules.POLICY_UNITS)["label"],
                         "Volume /data")

    def test_new_playbook_publishes_with_its_policy_recommendation(self):
        r = report(DEMO, event({"Queue depth": 1, "Heap used percent": 50, "Temperature celsius": 90.0}))
        r["assessment"] = rules.assessment(r)
        with tempfile.TemporaryDirectory() as d:
            target = Path(os.path.realpath(d)) / "p"
            target.mkdir(mode=0o750)
            publish.publish(r, target)
            out = json.loads((target / (r["report_id"] + ".json")).read_text())
        finding, = out["assessment"]["findings"]
        self.assertEqual(finding["recommendation"], DEMO_POLICY.recommendation)
        self.assertEqual(out["withheld"]["recommendations"], 0)
        self.assertEqual(out["runs"][0]["events"][0]["metrics"]["Temperature celsius"], 90.0)

    def test_removing_the_display_block_falls_back_to_neutral_kind_defaults(self):
        registry._checks[DEMO] = demo_check(None)
        spec = registry.field_spec(DEMO, "Heap used percent", rules.POLICY_UNITS)
        self.assertEqual(spec, {"label": "Heap used percent", "unit": "percent", "format": "auto",
                                "policy": None, "kind": "percent", "declaration": "Heap used percent"})
        self.assertEqual(registry.field_spec(DEMO, "Heap bytes")["unit"], "bytes")  # registered suffix
        self.assertEqual(registry.field_spec(DEMO, "Queue depth")["unit"], "count")
        a = rules.assessment(report(DEMO, event({"Queue depth": 1, "Heap used percent": 99})))
        self.assertEqual(a["findings"], [])  # no threshold without a declared policy
        self.assertEqual(a["policies"], [])

    def test_policy_directions(self):
        low = rules.Policy("x", "days_remaining", "lower_is_worse", 30, 7, 0, "x.y", "T", "R")
        self.assertEqual([rules.evaluate(low, v) for v in (31, 30, 8, 7, 1, 0, -5)],
                         [None, "medium", "medium", "high", "high", "critical", "critical"])
        rng = rules.Policy("x", "celsius", "outside_range", (10, 30), (5, 40), None, "x.y", "T", "R")
        self.assertEqual([rules.evaluate(rng, v) for v in (20, 10, 9.9, 41, 4)],
                         [None, None, "medium", "high", "high"])
        high = rules.POLICIES["memory"]
        self.assertEqual([rules.evaluate(high, v) for v in (84.9, 85, 95, None, "95", math.nan)],
                         [None, "medium", "high", None, None, None])

    def test_formatter_boundaries(self):
        cases = [
            ("bytes", 1023, "1,023 B"), ("bytes", 1024, "1.00 KiB"), ("bytes", 1024**5, "1.00 PiB"),
            ("MiB", 1300, "1.27 GiB"), ("s", 59, "59 s"), ("s", 60, "1 min"),
            ("s", 86400, "1 d"), ("s", 277200, "3 d 5 h"), ("ms", 250, "250 ms"),
            ("ms", 7.25, "7.25 ms"), ("ms", 0.5, "0.50 ms"), ("ms", 12.34, "12.3 ms"), ("ms", 0, "0 ms"),
            ("days_remaining", -3, "−3 d"), ("percent", 88.64, "88.6%"),
            ("celsius", 61.5, "61.5 °C"), ("bit/s", 94_200_000, "94.2 Mbit/s"),
            ("B/s", 1536, "1.50 KiB/s"), ("Hz", 2.4e9, "2.40 GHz"), ("count", 12483, "12,483"),
            ("per_s", 12.5, "12.5/s"), ("iops", 3420, "3,420 IOPS"), ("load", 2.371, "2.37"),
            ("ip", "2001:0db8:0000::0001", "2001:db8::1"),
            ("timestamp", "2026-12-14T04:40:00+00:00", "14 Dec 2026, 05:40"),
            ("timestamp", "2026-07-14T04:40:00+00:00", "14 Jul 2026, 06:40"),
            ("bool", False, "No"), ("list", [], "None"), ("percent", None, fmt.NO_DATA),
            ("version", "7.2.4", "7.2.4"),
        ]
        for unit, raw, expected in cases:
            with self.subTest(unit=unit, raw=raw):
                self.assertEqual(fmt.value(unit, raw), expected)
        self.assertEqual(fmt.value("count", 12483, field=Field("x", "count", noun="packages")), "12,483 packages")
        self.assertEqual(fmt.value("points", 72, field=Field("x", "points", range=(0, 100))), "72 / 100")
        self.assertEqual(fmt.value("bool", True, field=Field("x", "bool", labels=((True, "Applied"),))), "Applied")
        self.assertEqual(fmt.value("load", 2.0), "2.00")

    def test_one_unit_per_column_and_threshold_safe_rounding(self):
        self.assertEqual(fmt.column("MiB", [512, 1300, None]), ["0.50 GiB", "1.27 GiB", fmt.NO_DATA])
        self.assertEqual(fmt.value("percent", 74.96), "75.0%")
        self.assertEqual(fmt.value("percent", 74.96, thresholds=(75,)), "74.96%")
        self.assertEqual(fmt.value("percent", 75, thresholds=(75,)), "75.0%")
        self.assertEqual(fmt.exact("MiB", 1300), "1,300 MiB")
        axis = fmt.axis("bytes", [1, 5 * 1024**3])
        self.assertEqual((axis["unit"], axis["decimals"]), ("GiB", 2))
        self.assertAlmostEqual(5 * 1024**3 * axis["factor"], 5)
        self.assertEqual(fmt.compact(12483), "12k")

    def test_tables_and_axes_share_the_formatter(self):
        values = [2**20, 3 * 2**30]
        axis = fmt.axis("bytes", values)
        table = fmt.column("bytes", values)
        for raw, text in zip(values, table):
            shared = fmt.number(raw * axis["factor"], axis["decimals"])
            amount, unit = text.split("\u00a0")
            self.assertEqual(unit, axis["unit"])  # one unit and factor for the column and its axis
            if float(shared) == 0:
                # A recorded non-zero value gets the decimals it needs instead of reading as zero.
                self.assertNotEqual(float(amount), 0)
                self.assertAlmostEqual(float(amount), raw * axis["factor"], places=len(amount.split(".")[1]))
            else:
                self.assertEqual(amount, shared)


class SecurityTests(unittest.TestCase):
    def errors(self, block, check=None):
        check = check or demo_check(block)
        return registry.display_errors(DEMO, registry.Check(
            check.category, check.adapter, check.fields, check.patterns, check.required_ok,
            display=block, choices=check.choices), {"memory": "percent", "demo_temperature": "celsius"})

    def test_the_demo_declaration_is_valid(self):
        self.assertEqual(self.errors(demo_display()), [])

    def test_invalid_presentation_declarations_are_rejected(self):
        heap = "Heap used percent"
        cases = {
            "unknown unit": dict(fields={heap: Field("Heap", "furlongs")}),
            "unknown format": dict(fields={heap: Field("Heap", "percent", format="fancy")}),
            "unknown chart type": dict(charts=(Chart("pie", heap, "Share?"),)),
            "unknown policy": dict(fields={heap: Field("Heap", "percent", policy="nonexistent")}),
            "unit incompatible with kind": dict(fields={"Role": Field("Role", "bytes")}),
            "policy unit differs": dict(fields={heap: Field("Heap", "percent", policy="demo_temperature")}),
            "policy on text": dict(fields={"Role": Field("Role", "text", policy="memory")}),
            "sum of percentages": dict(stats=((heap, "sum"),)),
            "unknown statistic": dict(stats=((heap, "median"),)),
            "above without policy": dict(stats=(("Queue depth", "above"),)),
            "stat on undeclared field": dict(stats=(("Engine version", "count"),)),
            "unregistered field": dict(fields={"Api token": Field("Token", "text")}),
            "script in label": dict(fields={heap: Field("<script>alert(1)</script>", "percent")}),
            "label too long": dict(fields={heap: Field("x" * 81, "percent")}),
            "unknown placeholder": dict(fields={r"Volume " + registry.PATH + " percent": Field("{path}", "percent")}),
            "placeholder on plain field": dict(fields={heap: Field("Heap {match}", "percent")}),
            "duplicate chart": dict(charts=(Chart("bar", "Queue depth", "Q?"), Chart("bar", "Queue depth", "Q?"))),
            "too many charts": dict(charts=tuple(Chart(t, heap, "Q?") for t in
                                                 ("bar", "bullet", "histogram", "heatmap", "scatter", "bar")) +
                                    (Chart("bar", "Queue depth", "Q?"),)),
            "chart type not allowed for unit": dict(charts=(Chart("state", "Queue depth", "Q?"),)),
            "chart on text": dict(charts=(Chart("bar", "Role", "Q?"),)),
            "question without question mark": dict(charts=(Chart("bar", "Queue depth", "Queue depth"),)),
            "mono on a number": dict(fields={"Queue depth": Field("Queue", "count", format="mono")}),
            "points without range": dict(fields={"Queue depth": Field("Queue", "points")}),
            "noun on percent": dict(fields={heap: Field("Heap", "percent", noun="units")}),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.assertNotEqual(self.errors(demo_display(**change)), [], name)

    def test_invalid_declaration_falls_back_at_run_time_without_data(self):
        registry._checks[DEMO] = demo_check(demo_display(fields={"Api token": Field("Token", "text")}))
        try:
            with self.assertLogs("sakura.reports.registry", "WARNING") as logs:
                spec = registry.field_spec(DEMO, "Heap used percent", rules.POLICY_UNITS)
            self.assertEqual(spec["policy"], None)  # neutral: the broken block is ignored entirely
            self.assertEqual(spec["label"], "Heap used percent")
            self.assertNotIn("Api token", "".join(logs.output))
            a = rules.assessment(report(DEMO, event({"Queue depth": 1, "Heap used percent": 99})))
            self.assertEqual(a["findings"], [])
        finally:
            registry._checks.pop(DEMO, None)

    def test_unregistered_fields_are_still_rejected(self):
        registry._checks[DEMO] = demo_check(demo_display())
        try:
            for metrics in ({"Queue depth": 1, "Heap used percent": 5, "Api token": "abc"},
                            {"Queue depth": 1, "Heap used percent": 5, "Volume data percent": 5}):
                self.assertFalse(registry.validate_operation(DEMO, event(metrics)))
        finally:
            registry._checks.pop(DEMO, None)

    def test_new_value_kinds_are_strict(self):
        valid = registry.valid_value
        self.assertTrue(valid("decimal", 61.5))
        for bad in (math.nan, math.inf, -math.inf, 10**16, True, "1.5"):
            self.assertFalse(valid("decimal", bad), bad)
        self.assertTrue(valid("ip", "192.0.2.10") and valid("ip", "2001:db8::1"))
        for bad in ("fe80::1%eth0", "192.0.2.300", "example.org", " 192.0.2.1", 3232235521):
            self.assertFalse(valid("ip", bad), bad)
        self.assertTrue(valid("version", "1:2.3.4-1ubuntu0.1"))
        for bad in ("", "1 2", "<1>", "v" * 65):
            self.assertFalse(valid("version", bad), bad)
        self.assertTrue(valid("timestamp", "2026-12-14T07:00:00+01:00"))
        for bad in ("2026-12-14T07:00:00", "1999-12-31T23:00:00+00:00", "2999-01-01T00:00:00+00:00", "today"):
            self.assertFalse(valid("timestamp", bad), bad)
        self.assertTrue(valid("enum", "primary", ("primary", "replica")))
        self.assertFalse(valid("enum", "leader", ("primary", "replica")))
        self.assertFalse(valid("enum", "primary"))
        self.assertFalse(valid("unknown-kind", "x"))

    def test_presentation_never_changes_validation_or_execution_rights(self):
        for name, check in registry.CHECKS.items():
            self.assertEqual(name in registry.OPERATIONS_CONTROLLED, check.controlled and check.adapter == "operations")
        self.assertEqual(len(registry.OPERATIONS_READ_ONLY), 28)
        self.assertEqual(len(registry.OPERATIONS_CONTROLLED), 7)


if __name__ == "__main__":
    unittest.main()
