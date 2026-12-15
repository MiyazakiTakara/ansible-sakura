"""Stage 2 review (issue #41): edge cases of the report view model.

Synthetic, test-only playbooks registered for the duration of a test. Nothing
here is a real report.
"""
import json
import time
import unittest
from unittest.mock import patch

import sakura_report_publish as publish
import sakura_report_registry as registry
import sakura_report_rules as rules
import sakura_reports_view as view
from sakura_report_model import stamp
from sakura_report_registry import Chart, Field, display

DEMO = "sakura-demo-edges.yml"
REPORT_ID = "20261215T070030-0123456789ab"
TEMP = rules.Policy("demo_temp", "celsius", "outside_range", [10, 30], [5, 40], [0, 50], "demo.temperature",
                    "Temperature outside range", "Check the cooling and the sensor on the host.")
SPARE = rules.Policy("demo_spare", "percent", "lower_is_worse", 20, 10, None, "demo.spare",
                     "Spare capacity low", "Free capacity or add storage on the host.")


def demo_check(**overrides):
    fields = {
        "Role": Field("Role", "status", labels=(("primary", "Primary"), ("replica", "Replica"))),
        "Maintenance mode": Field("Maintenance mode", "bool"),
        "Sensor state": Field("Sensor state", "status"),
        "Temperature celsius": Field("Temperature", "celsius", policy="demo_temp"),
        "Spare percent": Field("Spare capacity", "percent", policy="demo_spare"),
        "Latency ms": Field("Latency", "ms"),
        "Probe seconds": Field("Probe time", "s"),
        "Rx bytes per s": Field("Received", "B/s"),
        "Rx bits per s": Field("Received (bits)", "bit/s"),
    }
    stats = overrides.pop("stats", (("Temperature celsius", "above"), ("Spare percent", "min"),
                                     ("Spare percent", "above"), ("Role", "count_by_value")))
    charts = overrides.pop("charts", (
        Chart("state", "Role", "Which role does each host have?"),
        Chart("state", "Maintenance mode", "Which hosts are in maintenance mode?"),
        Chart("stacked", "Sensor state", "What state do the sensors report?"),
        Chart("bar", "Temperature celsius", "Which hosts run outside the temperature range?"),
        Chart("bar", "Spare percent", "Which hosts have the least spare capacity?"),
        Chart("bar", "Latency ms", "Which hosts answer slowest?")))
    return registry.Check(
        "application", "operations",
        fields=(("Role", "enum"), ("Maintenance mode", "bool"), ("Sensor state", "enum"),
                ("Temperature celsius", "decimal"), ("Spare percent", "percent"), ("Latency ms", "count"),
                ("Probe seconds", "count"), ("Rx bytes per s", "count"), ("Rx bits per s", "count")),
        required_ok=("Role",),
        choices=(("Role", ("primary", "replica")), ("Sensor state", ("ok", "degraded", "absent"))),
        display=display("Demo edges", fields, stats=stats, charts=charts), **overrides)


def metrics(i):
    return {"Role": "primary" if i % 3 == 0 else "replica", "Maintenance mode": i % 4 == 0,
            "Sensor state": ("ok", "degraded", "absent")[i % 3], "Temperature celsius": [20, 34, 3, 45, 60, 25][i % 6],
            "Spare percent": [50, 15, 5, 30, 8, 70][i % 6], "Latency ms": 10 * i, "Probe seconds": i,
            "Rx bytes per s": 1000 * i, "Rx bits per s": 8000 * i}


def run(hosts, run_id, values=metrics, extra=None):
    events = [{"type": "operations", "host": h, "status": "OK", "metrics": values(i)} for i, h in enumerate(hosts)]
    events += extra or []
    return {"run_id": run_id, "task": DEMO, "playbook": DEMO, "rc": 0, "expected_hosts": hosts,
            "metric_contract_version": 1, "note": "",
            "events": events + [{"type": "stats", "hosts": {h: {"ok": 2} for h in hosts}}]}


def report(runs=None, application_checks=None, assess=True):
    r = {"title": "Demo edges", "target": "demo", "status": "OK", "started": "2026-12-15T07:00:00+00:00",
         "finished": "2026-12-15T07:00:30+00:00", "delivery": {"status": "Nie wysłano"},
         "runs": runs or [], "application_checks": application_checks or []}
    stamp(r, REPORT_ID)
    if assess:
        r["assessment"] = rules.assessment(r)
    return view.build(publish.project(r, REPORT_ID))


def figures(out):
    return {f["title"]: f for g in out["summary"]["groups"] for f in g["figures"]}


class Base(unittest.TestCase):
    def setUp(self):
        for p in (TEMP, SPARE):
            rules._POLICIES[p.name] = p
            self.addCleanup(rules._POLICIES.pop, p.name, None)
        self.register(demo_check())
        self.addCleanup(registry._checks.pop, DEMO, None)
        self.addCleanup(registry._CONTRACTS.clear)

    def register(self, check):
        registry._checks[DEMO] = check
        registry._CONTRACTS.clear()
        self.assertEqual(registry.display_errors(DEMO, check, rules.POLICY_UNITS), [])


class CategoryChartTests(Base):
    """1. Declared charts of enum, bool and text status values are never sorted as numbers."""

    def test_enum_bool_and_status_charts(self):
        hosts = [f"node-{i:02d}" for i in range(7)]
        out = report([run(hosts, "run-0001")])
        figs = figures(out)
        role = figs["Which role does each host have?"]
        self.assertEqual([(c["label"], c["count"]) for c in role["categories"]], [("Primary", 3), ("Replica", 4)])
        self.assertEqual([r["text"] for r in role["rows"]], ["Primary"] * 3 + ["Replica"] * 4)
        self.assertEqual([r["label"] for r in role["rows"][:3]], ["node-00", "node-03", "node-06"])  # host order
        self.assertIsNone(role["axis"])
        self.assertIsNone(role["bands"])
        mode = figs["Which hosts are in maintenance mode?"]
        self.assertEqual({c["label"]: c["count"] for c in mode["categories"]}, {"No": 5, "Yes": 2})
        sensors = figs["What state do the sensors report?"]
        self.assertEqual([c["value"] for c in sensors["categories"]], ["absent", "degraded", "ok"])  # by name
        self.assertEqual(sensors["table"]["head"], ["Host", "Sensor state"])
        tiles = {(t["label"], t["stat"]): t for g in out["summary"]["groups"] for t in g["tiles"]}
        self.assertEqual(tiles["Role", "count_by_value"]["value"], {"primary": 3, "replica": 4})

    def test_more_than_twenty_category_rows_are_capped_without_ranking(self):
        hosts = [f"node-{i:02d}" for i in range(30)]
        role = figures(report([run(hosts, "run-0001")]))["Which role does each host have?"]
        self.assertEqual((role["cap"]["shown"], role["cap"]["total"]), (20, 30))
        self.assertEqual(role["cap"]["order"], "grouped by value")
        self.assertEqual(len(role["table"]["rows"]), 30)


class RepeatedRunTests(Base):
    """2. The same playbook run twice for a host: both runs kept, nothing picked silently."""

    def test_two_runs_for_the_same_host(self):
        def later(i):
            return {**metrics(i), "Spare percent": 90 - i}

        out = report([run(["node-00", "node-01"], "run-0001"), run(["node-00"], "run-0002", later)])
        block = next(c for cat in out["results"] for c in cat["checks"] if c["file"] == DEMO)
        rows = {(r["host"], r["run_id"]): r for r in block["rows"]}
        self.assertEqual(len(rows), 3)
        anchors = [r["anchor"] for r in block["rows"]]
        self.assertEqual(len(anchors), len(set(anchors)))
        self.assertEqual(rows["node-00", "run-0001"]["anchor"], "m-sakura-demo-edges--node-00--run-0001")
        self.assertEqual(rows["node-01", "run-0001"]["anchor"], "m-sakura-demo-edges--node-01")
        self.assertEqual(rows["node-00", "run-0002"]["label"], "node-00 (run-0002)")
        spare = figures(out)["Which hosts have the least spare capacity?"]
        self.assertEqual(sorted((r["label"], r["value"]) for r in spare["rows"]),
                         [("node-00 (run-0001)", 50), ("node-00 (run-0002)", 90), ("node-01", 15)])
        matrix = next(r for r in out["matrix"]["rows"] if r["file"] == DEMO)
        cell = next(c for c in matrix["cells"] if c["host"] == "node-00")
        self.assertIsNone(cell["anchor"])
        self.assertEqual([x["run_id"] for x in cell["runs"]], ["run-0001", "run-0002"])

    def test_disagreeing_runs_show_the_worst_state_and_every_run(self):
        failed = run(["node-00"], "run-0002")
        failed["events"] = [{"type": "unreachable", "host": "node-00"},
                            {"type": "stats", "hosts": {"node-00": {"ok": 0, "unreachable": 1}}}]
        failed["rc"] = 4
        out = report([run(["node-00"], "run-0001"), failed])
        cell = next(c for c in next(r for r in out["matrix"]["rows"] if r["file"] == DEMO)["cells"])
        self.assertEqual(cell["state"], "FAILED")
        self.assertEqual({x["run_id"]: x["state"] for x in cell["runs"]}, {"run-0001": "OK", "run-0002": "FAILED"})
        for g in out["findings"]["groups"]:
            for item in g["items"]:
                if item["check"] == DEMO and item["host"]:
                    self.assertTrue(item["goto"].endswith("--run-0001") or item["goto"].endswith("--run-0002"))

    def test_duplicate_events_in_one_run_are_ambiguous(self):
        dup = {"type": "operations", "host": "node-00", "status": "OK", "metrics": {**metrics(0), "Spare percent": 1}}
        out = report([run(["node-00", "node-01"], "run-0001", extra=[dup])])
        spare = figures(out)["Which hosts have the least spare capacity?"]
        self.assertEqual([r["label"] for r in spare["rows"]], ["node-01"])
        self.assertEqual([(m["host"], m["reason"]) for m in spare["missing"]], [("node-00", "ambiguous")])
        block = next(c for cat in out["results"] for c in cat["checks"] if c["file"] == DEMO)
        row = next(r for r in block["rows"] if r["host"] == "node-00")
        self.assertTrue(row["ambiguous"])
        self.assertEqual(row["values"], {})
        self.assertIn("measurement.missing_or_ambiguous", {g["rule_id"] for g in out["findings"]["groups"]})


def app(host, phase, status, version=1, **values):
    return {"host": host, "playbook": DEMO, "phase": phase, "status": status, "note": "",
            "metric_contract_version": version, "metrics": {**metrics(1), **values}}


class BeforeAfterTests(Base):
    def test_not_applicable_is_never_shown_as_ok(self):
        """3. NA stays Not applicable and is not placed on the OK to Error scale."""
        out = report(application_checks=[app("node-00", "Before", "NA"), app("node-00", "After", "OK"),
                                          app("node-01", "Before", "OK"), app("node-01", "After", "NA")])
        fig = figures(out)["Did application checks change after maintenance?"]
        self.assertEqual([(r["before"], r["after"]) for r in fig["rows"]],
                         [("Not applicable", "OK"), ("OK", "Not applicable")])
        self.assertEqual([r["plotted"] for r in fig["rows"]], [[False, True], [True, False]])
        self.assertNotIn("OK", [r[2] for r in fig["table"]["rows"]][1:])
        pairs = out["before_after"]["pairs"]
        self.assertEqual([p["change"] for p in pairs], ["Changed", "Changed"])
        self.assertFalse(any(p["worse"] for p in pairs))
        self.assertFalse(out["before_after"]["all_after_ok"])

    def test_missing_after_is_not_success(self):
        """4. No After record means not every check passed."""
        out = report(application_checks=[app("node-00", "Before", "OK")])
        ba = out["before_after"]
        self.assertFalse(ba["all_after_ok"])
        self.assertEqual((ba["after_ok"], ba["missing_after"]), (0, 1))
        out = report(application_checks=[app("node-00", "Before", "OK"), app("node-00", "After", "OK"),
                                          app("node-01", "Before", "OK")])
        self.assertFalse(out["before_after"]["all_after_ok"])
        out = report(application_checks=[app("node-00", "Before", "OK"), app("node-00", "After", "OK")])
        self.assertTrue(out["before_after"]["all_after_ok"])
        self.assertFalse(view.before_after(view.model({"runs": []}))["all_after_ok"])  # no pairs at all

    def test_duplicate_phase_records_are_ambiguous(self):
        out = report(application_checks=[app("node-00", "Before", "OK"), app("node-00", "After", "OK"),
                                          app("node-00", "After", "ERROR")])
        pair, = out["before_after"]["pairs"]
        self.assertTrue(pair["ambiguous"])
        self.assertEqual(pair["records"]["After"], ["OK", "ERROR"])
        self.assertIsNone(pair["after"])
        self.assertEqual(pair["values"], [])
        self.assertFalse(out["before_after"]["all_after_ok"])
        row = figures(out)["Did application checks change after maintenance?"]["rows"][0]
        self.assertEqual(row["after"], "Ambiguous")

    def test_measured_changes_are_grouped_by_unit_family(self):
        """5. ms and s share one chart in seconds; B/s and bit/s never share one."""
        out = report(application_checks=[
            app("node-00", "Before", "OK", **{"Latency ms": 1500, "Probe seconds": 4, "Rx bytes per s": 100,
                                             "Rx bits per s": 800}),
            app("node-00", "After", "OK", **{"Latency ms": 500, "Probe seconds": 2, "Rx bytes per s": 300,
                                            "Rx bits per s": 2400})])
        figs = figures(out)
        duration = figs["Did the measured duration change across the maintenance?"]
        self.assertEqual(duration["unit"], "s")
        self.assertEqual({r["key"]: (r["before"], r["after"]) for r in duration["rows"]},
                         {"Latency ms": (1.5, 0.5), "Probe seconds": (4, 2)})
        self.assertEqual(figs["Did the measured throughput (B/s) change across the maintenance?"]["unit"], "B/s")
        self.assertEqual(figs["Did the measured throughput (bit/s) change across the maintenance?"]["unit"], "bit/s")


class UnitTests(unittest.TestCase):
    """5. Values are converted to one unit before aggregation; other families are left out."""

    def records(self, *items):
        return [{"host": f"h{i}", "label": f"h{i}", "value": v, "unit": u, "policy": None}
                for i, (v, u) in enumerate(items)]

    def test_statistics_convert_within_a_family(self):
        recs = self.records((1500, "ms"), (2, "s"), (1, "min"))
        stat = view.statistic(None, DEMO, "x", "max", recs, unit="s")
        self.assertEqual((stat["value"], stat["unit"], stat["excluded"]), (60, "s", []))
        stat = view.statistic(None, DEMO, "x", "sum", self.records((1, "KiB"), (1024, "bytes")), unit="KiB")
        self.assertEqual((stat["value"], stat["unit"]), (2048, "bytes"))

    def test_other_families_are_excluded_not_mixed(self):
        stat = view.statistic(None, DEMO, "x", "sum", self.records((100, "B/s"), (800, "bit/s")), unit="B/s")
        self.assertEqual((stat["value"], stat["excluded"]), (100, ["h1"]))
        stat = view.statistic(None, DEMO, "x", "max", self.records((5, "s"), (90, "percent")), unit="s")
        self.assertEqual((stat["value"], stat["excluded"]), (5, ["h1"]))

    def test_same_unit_is_left_as_recorded(self):
        unit, rows, excluded = view.normalise(self.records((3, "MiB"), (5, "MiB")), "MiB")
        self.assertEqual((unit, [r["value"] for r in rows], excluded), ("MiB", [3, 5], []))

    def test_families(self):
        self.assertEqual({u: view.family(u) for u in ("ms", "d", "GiB", "B/s", "bit/s", "percent", "count")},
                         {"ms": "s", "d": "s", "GiB": "bytes", "B/s": "B/s", "bit/s": "bit/s",
                          "percent": "percent", "count": "count"})
        policy = {"direction": "higher_is_worse", "warning": 1, "high": 2, "critical": None}
        self.assertEqual(view.convert_policy(policy, "MiB")["warning"], 2**20)
        self.assertIs(view.convert_policy(policy, "bytes"), policy)


class GroupAndThresholdTests(Base):
    def test_a_group_with_statistics_but_no_chart_is_shown(self):
        """6. Statistic tiles alone keep their group."""
        self.register(demo_check(charts=()))
        out = report([run(["node-00", "node-01"], "run-0001")])
        group = next(g for g in out["summary"]["groups"] if g["tiles"])
        self.assertEqual(group["figures"], [])
        self.assertEqual(group["id"], "results")

    def test_above_separates_assessed_unassessed_and_missing(self):
        """7. Judged against a stored level, with no level, and with no value are three counts."""
        hosts = ["node-00", "node-01", "node-02", "node-03"]

        def values(i):
            v = metrics(i)
            return {k: x for k, x in v.items() if not (i == 3 and k == "Spare percent")}

        out = report([run(hosts, "run-0001", values)])
        tiles = {(t["label"], t["stat"]): t for g in out["summary"]["groups"] for t in g["tiles"]}
        spare = tiles["Spare capacity", "above"]
        # 50, 15 and 5 recorded; 15 and 5 are at or below 20.
        self.assertEqual((spare["flagged"], spare["assessed"], spare["unassessed"], spare["missing_count"]),
                         (2, 3, 0, 1))
        self.assertEqual(spare["text"], "2 of 3")
        self.assertEqual(spare["missing"], ["node-03"])
        recs = [{"host": "a", "value": 50, "unit": "percent", "policy": rules.policy_for(None, DEMO, "x") or
                 {"direction": "lower_is_worse", "warning": 20, "high": 10, "critical": None}},
                {"host": "b", "value": 5, "unit": "percent", "policy": None},
                {"host": "c", "value": None, "unit": None, "policy": None}]
        stat = view.statistic(None, DEMO, "x", "above", recs, unit="percent")
        self.assertEqual((stat["flagged"], stat["assessed"], stat["unassessed"], stat["missing_count"]), (0, 1, 1, 1))
        self.assertEqual(stat["text"], "0 of 1, 1 not assessed")
        stat = view.statistic(None, DEMO, "x", "above", recs[1:], unit="percent")
        self.assertEqual((stat["value"], stat["text"]), (None, "Not assessed"))

    def test_unassessed_report_has_no_assessed_values(self):
        out = report([run(["node-00", "node-01"], "run-0001")], assess=False)
        tiles = {(t["label"], t["stat"]): t for g in out["summary"]["groups"] for t in g["tiles"]}
        self.assertEqual(tiles["Spare capacity", "above"]["text"], "Not assessed")
        self.assertEqual(tiles["Spare capacity", "above"]["unassessed"], 2)

    def test_ranking_follows_the_policy_direction(self):
        """8. Lowest first for lower_is_worse, furthest outside first for outside_range."""
        hosts = [f"node-{i:02d}" for i in range(6)]
        figs = figures(report([run(hosts, "run-0001")]))
        spare = figs["Which hosts have the least spare capacity?"]
        self.assertEqual([r["value"] for r in spare["rows"]], [5, 8, 15, 30, 50, 70])
        temp = figs["Which hosts run outside the temperature range?"]
        # warning range 10 to 30: 60 is 30 outside, 45 is 15, 3 is 7, 34 is 4, then 25 and 20 inside.
        self.assertEqual([r["value"] for r in temp["rows"]], [60, 45, 3, 34, 25, 20])
        self.assertEqual([r["severity"] for r in temp["rows"]], ["critical", "high", "high", "medium", None, None])
        self.assertEqual(temp["bands"], [[10, 30], [5, 40], [0, 50]])
        latency = figs["Which hosts answer slowest?"]
        self.assertEqual([r["value"] for r in latency["rows"]], [50, 40, 30, 20, 10, 0])  # no policy: highest

    def test_ranking_cap_note_names_the_order(self):
        hosts = [f"node-{i:02d}" for i in range(24)]
        figs = figures(report([run(hosts, "run-0001")]))
        self.assertEqual(figs["Which hosts have the least spare capacity?"]["cap"]["order"], "lowest")
        self.assertEqual(figs["Which hosts run outside the temperature range?"]["cap"]["order"],
                         "furthest outside the range")


class PerformanceTests(Base):
    """10. The view model stays fast for a large report."""

    def test_four_hundred_hosts_in_well_under_two_seconds(self):
        hosts = [f"node-{i:03d}" for i in range(400)]
        r = {"title": "Demo edges", "target": "demo", "status": "OK", "started": "2026-12-15T07:00:00+00:00",
             "finished": "2026-12-15T07:00:30+00:00", "delivery": {"status": "Nie wysłano"},
             "runs": [run(hosts, f"run-{n:04d}") for n in range(1, 4)], "application_checks": []}
        stamp(r, REPORT_ID)
        r["assessment"] = rules.assessment(r)
        projection = publish.project(r, REPORT_ID)
        start = time.perf_counter()
        out = view.build(projection)
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, 2.0)
        self.assertEqual(len(out["hosts"]), 400)
        json.dumps(out)

    def test_all_fixture_reports_build_quickly(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1] / "design" / "sakura-reports" / "fixtures"
        projections = [publish.project(json.loads(p.read_text()), p.stem)
                       for p in sorted(root.glob("reports/*.json")) + sorted(root.glob("scale/*.json"))]
        self.assertEqual(len(projections), 39)
        start = time.perf_counter()
        for projection in projections:
            view.build(projection)
        self.assertLess(time.perf_counter() - start, 3.0)



if __name__ == "__main__":
    unittest.main()
