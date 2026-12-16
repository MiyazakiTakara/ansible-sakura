"""Stage 2 (issue #41): the report view model, compared with the accepted prototype.

tests/data/prototype-view/ holds what the accepted prototype shows for every
fixture report, extracted by design/sakura-reports/tools/extract_view.js.
tests/data/view-golden.json is a reviewed digest of this view model per
report; regenerate it with SAKURA_UPDATE_GOLDEN=1 after a deliberate change.
"""
import copy
import dataclasses
import json
import os
from pathlib import Path
import re
import unittest
from unittest.mock import patch

import sakura_report_publish as publish
import sakura_report_registry as registry
import sakura_report_rules as rules
import sakura_reports_view as view
from sakura_report_model import stamp
from sakura_report_registry import Chart, Field, display

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = sorted((ROOT / "design" / "sakura-reports" / "fixtures" / "reports").glob("*.json")) + sorted(
    (ROOT / "design" / "sakura-reports" / "fixtures" / "scale").glob("*.json"))
PROTOTYPE = ROOT / "tests" / "data" / "prototype-view"
GOLDEN = ROOT / "tests" / "data" / "view-golden.json"

# Prototype figure titles whose chart is now declared in the registry, with its question.
RENAMED = {
    "Is memory use within the rule thresholds?": "Which hosts use the most memory?",
    "Which filesystems are filling up?": "Which filesystems are fullest?",
    "How busy was the CPU during the check?": "Which hosts were busiest at measurement time?",
    "How long until each certificate expires?": "Which certificates expire soonest?",
    "Did heartbeat age change across the maintenance?": "Did the measured duration change across the maintenance?",
}
# Prototype figures that are not a set of independent registered fields. They
# belong to the optional dedicated renderers of stage 8 (plan, section 5).
DEDICATED = {
    "How loaded is each host?", "Which hosts stand out on memory and disk?", "Where do the hosts listen?",
    "How many updates wait on each host?", "Does the simulated upgrade cover every candidate?",
    "Are any candidates held?", "Did package changes match the plan?", "Did failed units change?",
    "Did each archive pass verification?",
}
DEDICATED_GROUPS = {"updates"}
UNITS = {"B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3, "TiB": 1024**4}


def published(path):
    return publish.project(json.loads(path.read_text()), path.stem)


def numbers(text):
    return [float(x) for x in re.findall(r"[-−]?\d+(?:\.\d+)?", str(text).replace(",", "").replace("−", "-"))]


def seconds(text):
    """Seconds from a prototype duration such as "28 d 0 h", "5 min" or "48 s"."""
    total = 0
    for amount, unit in re.findall(r"(\d+(?:\.\d+)?) ?(d|h|min|s)\b", text):
        total += float(amount) * {"d": 86400, "h": 3600, "min": 60, "s": 1}[unit]
    return total


def size(text):
    amount, unit = re.fullmatch(r"([\d.,]+)\s(B|KiB|MiB|GiB|TiB)", text.replace(" ", " ")).groups()
    return float(amount.replace(",", "")) * UNITS[unit]


def figures_of(out):
    figs = {f["title"]: f for g in out["summary"]["groups"] for f in g["figures"]}
    if out["execution"]["timeline"]:
        figs[out["execution"]["timeline"]["title"]] = out["execution"]["timeline"]
    return figs


class Cases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = []
        for path in FIXTURES:
            report = published(path)
            cls.cases.append((path.stem, report, view.model(report), view.build(report),
                              json.loads((PROTOTYPE / (path.stem + ".json")).read_text())))

    def each(self):
        return self.cases


class PrototypeComparisonTests(Cases):
    """Every fixture: the view model shows what the accepted prototype showed."""

    def test_all_39_reports_are_compared(self):
        self.assertEqual(len(self.cases), 39)
        self.assertEqual(len(list(PROTOTYPE.glob("*.json"))), 39)

    def test_header_hosts_assessment_and_coverage(self):
        for rid, _, m, out, proto in self.each():
            with self.subTest(rid):
                self.assertEqual(out["hosts"], proto["hosts"])
                self.assertEqual(out["verdict"]["highest"], proto["highest"])
                self.assertEqual(out["verdict"]["coverage"], proto["coverage"])
                self.assertEqual((out["kind"], out["title"]), (proto["kind"], proto["title"]))
                self.assertEqual((out["assessed"], out["legacy"]), (proto["assessed"], proto["legacy"]))

    def test_every_host_and_check_pair_has_the_same_state(self):
        for rid, _, m, out, proto in self.each():
            with self.subTest(rid):
                states = {f: {h: (view.pair_state(m, f, h) or {}).get("key") for h in m["hosts"]} for f in m["checks"]}
                self.assertEqual(states, proto["pairs"])

    def test_verdict(self):
        for rid, _, m, out, proto in self.each():
            with self.subTest(rid):
                v = out["verdict"]
                if v["assessed"]:
                    self.assertEqual(str(v["total"]), proto["verdict"]["total"])
                self.assertEqual([f"{n} {level}" for level, n in v["severity_counts"]], proto["verdict"]["sevcounts"])
                if v["coverage"]:
                    parts = [f"{p['count']} {p['label']}" for p in v["coverage_parts"]]
                    parts += [f"{v['skipped']} skipped by plan"] if v["skipped"] else []
                    self.assertEqual(parts, proto["verdict"]["coverage"])
                hosts = (f"{view.plural(len(v['troubled_hosts']), 'host')} failed or did not respond: "
                         f"{', '.join(v['troubled_hosts'])}" if v["troubled_hosts"] else "Every host responded to Ansible.")
                self.assertEqual(hosts, proto["verdict"]["hosts"])

    def test_finding_groups_order_wording_and_rows(self):
        for rid, _, m, out, proto in self.each():
            with self.subTest(rid):
                ours = [(g["severity"], g["title"], g["where"], g["recommendation"], g["quiet"],
                         [[i["host"] or "All", i["check_name"] + (f" ({i['phase']})" if i["phase"] else "")]
                          for i in g["items"]]) for g in out["findings"]["groups"]]
                theirs = [(g["level"], g["title"], g["where"], g["recommendation"], g["quiet"],
                           [r[:2] for r in g["rows"]]) for g in proto["findings"]]
                self.assertEqual(ours, theirs)

    def test_finding_values_and_the_levels_of_the_report(self):
        compared = 0
        for rid, _, m, out, proto in self.each():
            with self.subTest(rid):
                for g, pg in zip(out["findings"]["groups"], proto["findings"]):
                    for item, row in zip(g["items"], pg["rows"]):
                        shown = row[2]
                        if item["value"] is None:
                            self.assertTrue(shown == "No single value" or ": " not in shown, shown)
                            continue
                        value = item["value"]
                        expected = numbers(shown.split(": ", 1)[1]) if ": " in shown else []
                        if isinstance(value["value"], (int, float)) and not isinstance(value["value"], bool):
                            flat = [value["value"]] + [x for level in value["levels"]
                                                       for x in (level if isinstance(level, list) else [level])]
                            # The prototype showed warning and high only; a declared critical level is added.
                            self.assertEqual(flat[:len(expected)], expected, shown)
                            self.assertLessEqual(len(expected), len(flat))
                            compared += 1
        self.assertGreater(compared, 40)

    def test_check_blocks_open_rule_and_tallies(self):
        for rid, _, m, out, proto in self.each():
            with self.subTest(rid):
                ours = [(c["anchor"], c["open"], c["problem"], c["category"],
                         ([view.plural(c["findings"], "finding")] if c["worst"] else []) + [t["text"] for t in c["tally"]])
                        for cat in out["results"] for c in cat["checks"]]
                theirs = [(c["id"], c["open"], c["problem"], c["category"], c["tally"]) for c in proto["checks"]]
                self.assertEqual(ours, theirs)
                names = [n for cat in out["results"] for n in cat["not_configured"]]
                if proto["not_configured"]:
                    self.assertEqual(", ".join(names), re.search(r"so not run: (.*)\. Details", proto["not_configured"])[1])
                else:
                    self.assertEqual(names, [])

    def test_before_and_after_pairs(self):
        word = {"OK": "OK", "WARNING": "Warning", "ERROR": "Error", "UNKNOWN": "Unknown", "NA": "Not applicable"}
        for rid, _, m, out, proto in self.each():
            with self.subTest(rid):
                ours = [(p["anchor"], p["host"], word[p["before"]] if p["before"] else "No data",
                         word[p["after"]] if p["after"] else "Not checked", p["change"]) for p in out["before_after"]["pairs"]]
                theirs = [(r["id"], r["cells"][0], r["cells"][2], r["cells"][3], r["cells"][4]) for r in proto["before_after"]]
                self.assertEqual([x[:4] for x in ours], [x[:4] for x in theirs])
                for o, t in zip(ours, theirs):
                    self.assertTrue(t[4].startswith(o[4]), (o[4], t[4]))

    def test_chart_groups_and_which_open_by_default(self):
        for rid, _, m, out, proto in self.each():
            with self.subTest(rid):
                ours = {g["id"]: g["open"] for g in out["summary"]["groups"]}
                for group in proto["groups"]:
                    if group["id"] in DEDICATED_GROUPS:
                        continue
                    self.assertIn(group["id"], ours)
                    self.assertEqual(ours[group["id"]], group["open"], group["id"])
                # A group the prototype did not draw may only hold registry charts it had no generic code for.
                for g in out["summary"]["groups"]:
                    if g["id"] not in {x["id"] for x in proto["groups"]}:
                        self.assertTrue(all("check" in f for f in g["figures"]), g["id"])

    def test_every_prototype_chart_is_produced_or_belongs_to_a_dedicated_renderer(self):
        for rid, _, m, out, proto in self.each():
            with self.subTest(rid):
                figs = figures_of(out)
                for f in proto["figures"]:
                    if f["hidden"] or f["title"] in DEDICATED:
                        continue
                    self.assertIn(RENAMED.get(f["title"], f["title"]), figs, f["title"])

    def test_generic_charts_match_exactly(self):
        exact = ("How severe are the findings?", "Which areas do the findings come from?",
                 "Which hosts carry the findings?", "What did each host return?", "What did each check return?",
                 "How full are the filesystems overall?", "How long did each execution take?")
        compared = 0
        for rid, _, m, out, proto in self.each():
            with self.subTest(rid):
                figs = figures_of(out)
                for f in proto["figures"]:
                    if f["title"] in exact and not f["hidden"]:
                        ours = figs[f["title"]]
                        self.assertEqual(ours["table"]["head"], f["head"], f["title"])
                        self.assertEqual([[str(c) for c in r] for r in ours["table"]["rows"]], f["rows"], f["title"])
                        cap = (ours.get("cap") or {}).get("text")
                        self.assertEqual(cap, f["cap"], f["title"])
                        compared += 1
        self.assertGreater(compared, 60)

    def test_registry_charts_carry_the_prototype_values(self):
        compared = 0
        for rid, _, m, out, proto in self.each():
            with self.subTest(rid):
                figs = figures_of(out)
                for f in proto["figures"]:
                    title = RENAMED.get(f["title"], f["title"])
                    if f["hidden"] or title not in figs or f["title"] in DEDICATED:
                        continue
                    ours = figs[title]
                    compared += 1
                    if f["title"] in ("Is memory use within the rule thresholds?", "How full is the root filesystem?"):
                        got = [(r["label"], r["value"]) for r in ours["rows"]]
                        self.assertEqual(got, [(r[0], numbers(r[1])[0]) for r in f["rows"]])
                        if len(f["head"]) == 3:
                            self.assertEqual([r[2] for r in ours["table"]["rows"]], [r[2] for r in f["rows"]])
                    elif f["title"] == "Which filesystems are filling up?":
                        self.assertEqual(sorted((r["label"], r["value"]) for r in ours["rows"]),
                                         sorted((r[0], numbers(r[1])[0]) for r in f["rows"]))
                        self.assertEqual([r["value"] for r in ours["rows"]], [numbers(r[1])[0] for r in f["rows"]])
                    elif f["title"] == "How busy was the CPU during the check?":
                        # Ranked highest first like every ranking chart; the prototype kept host order up to 20.
                        self.assertEqual(sorted((r["label"], r["value"]) for r in ours["rows"]),
                                         sorted((r[0], numbers(r[1])[0]) for r in f["rows"]))
                    elif f["title"] == "How long since each host restarted?":
                        self.assertEqual({r["label"] for r in ours["rows"]}, {r[0] for r in f["rows"]})
                        expected = {r[0]: seconds(r[1]) for r in f["rows"]}
                        for r in ours["rows"]:
                            self.assertLess(abs(r["value"] - expected[r["label"]]), 3600, r)
                    elif f["title"] == "How long until each certificate expires?":
                        plotted = [(r[0], r[1], numbers(r[2])[0] * (-1 if "Expired" in r[2] else 1))
                                   for r in f["rows"] if numbers(r[2])]
                        self.assertEqual(sorted((r["item"], r["host"], r["value"]) for r in ours["rows"]), sorted(plotted))
                    elif f["title"] == "How large is each archive?":
                        expected = {r[0]: size(r[2]) for r in f["rows"]}
                        for r in ours["rows"]:
                            self.assertLess(abs(r["value"] - expected[r["label"]]), expected[r["label"]] * 0.01 + 1, r)
                    elif f["title"] == "Did application checks change after maintenance?":
                        self.assertEqual([r[:3] for r in ours["table"]["rows"]], [r[:3] for r in f["rows"]])
                    elif f["title"] == "Did heartbeat age change across the maintenance?":
                        self.assertEqual(len(ours["rows"]), len(f["rows"]))
                        for o, t in zip(ours["rows"], f["rows"]):
                            self.assertLess(abs(o["before"] - seconds(t[1])), 60)
                            self.assertLess(abs(o["after"] - seconds(t[2])), 60)
                    else:
                        compared -= 1
                    if f["cap"]:
                        shown, total = numbers(f["cap"])[:2]
                        self.assertEqual((ours["cap"]["shown"], ours["cap"]["total"]), (shown, total), f["title"])
        self.assertGreater(compared, 40)


def digest(out):
    """The reviewed shape of one view model: what is shown, in which order, with which counts."""
    return {
        "verdict": {k: out["verdict"][k] for k in ("total", "groups", "highest", "status", "skipped",
                                                    "troubled_hosts")},
        "findings": [[g["severity"], g["rule_id"], g["where"], len(g["items"])] for g in out["findings"]["groups"]],
        "checks": [[c["anchor"], c["open"], [t["text"] for t in c["tally"]], c["withheld"]]
                   for cat in out["results"] for c in cat["checks"]],
        "figures": [[g["id"], g["open"], f["title"], f.get("type"), len(f.get("rows") or f.get("bins") or
                                                                        f.get("items") or f.get("categories") or []),
                     (f.get("cap") or {}).get("shown"), f.get("bands"), len(f.get("missing") or [])]
                    for g in out["summary"]["groups"] for f in g["figures"]],
        "tiles": [[t["label"], t["stat"], t["text"], t["missing"]] for g in out["summary"]["groups"] for t in g["tiles"]],
        "before_after": [[p["anchor"], p["before"], p["after"], p["change"], p["comparable"], len(p["values"])]
                         for p in out["before_after"]["pairs"]],
    }


class GoldenTests(Cases):
    def test_view_models_match_the_reviewed_digest(self):
        current = {rid: digest(out) for rid, _, _, out, _ in self.cases}
        text = json.dumps(current, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
        if os.environ.get("SAKURA_UPDATE_GOLDEN") == "1":
            GOLDEN.write_text(text)
        golden = json.loads(GOLDEN.read_text())
        self.assertEqual(set(golden), set(current))
        for rid in current:
            with self.subTest(rid):
                self.assertEqual(json.loads(json.dumps(current[rid])), golden[rid])

    def test_the_view_model_is_plain_json_and_deterministic(self):
        for rid, report, _, out, _ in self.each():
            with self.subTest(rid):
                text = json.dumps(out, sort_keys=True)
                self.assertEqual(text, json.dumps(view.build(copy.deepcopy(report)), sort_keys=True))


class MissingMeasurementTests(Cases):
    """A missing measurement is never counted as zero or OK."""

    def test_chart_rows_hold_only_recorded_values(self):
        for rid, _, m, out, _ in self.each():
            with self.subTest(rid):
                for g in out["summary"]["groups"]:
                    for f in g["figures"]:
                        for row in f.get("rows") or []:
                            if "value" in row:
                                self.assertIsNotNone(row["value"], f["title"])
                        plotted = {r.get("host") for r in f.get("rows") or [] if "host" in r}
                        for missing in f.get("missing") or []:
                            self.assertNotIn(missing["host"], plotted, f["title"])
                            self.assertNotIn(missing["state"], ("OK", "NA"), f["title"])

    def test_hosts_without_a_measurement_are_listed_as_missing(self):
        listed = 0
        for rid, _, m, out, _ in self.each():
            with self.subTest(rid):
                for g in out["summary"]["groups"]:
                    for f in g["figures"]:
                        if "check" not in f or f.get("pattern"):
                            continue
                        for row in m["checks"][f["check"]]["rows"]:
                            state = view.pair_state(m, f["check"], row["host"])["key"]
                            if state in ("FAILED", "UNKNOWN", "NOT_RUN"):
                                self.assertIn(row["host"], {x["host"] for x in f["missing"]}, f["title"])
                                listed += 1
        self.assertGreater(listed, 0)

    def test_statistics_never_count_missing_values(self):
        for rid, _, m, out, _ in self.each():
            with self.subTest(rid):
                for g in out["summary"]["groups"]:
                    for t in g["tiles"]:
                        if not t["hosts"]:
                            self.assertIn(t["text"], ("No data", "Not assessed"), t)  # never 0 for nothing measured
                        self.assertEqual(len(set(t["missing"])), len(t["missing"]))

    def test_stacked_state_charts_count_each_pair_once(self):
        for rid, _, m, out, _ in self.each():
            with self.subTest(rid):
                figs = figures_of(out)
                per_host = figs.get("What did each host return?")
                if per_host:
                    for host, total in zip(per_host["categories"], per_host["totals"]):
                        pairs = [view.pair_state(m, f, host) for f in m["checks"] if m["checks"][f]["rows"]]
                        self.assertEqual(total, sum(1 for s in pairs if s and s["key"] != "SKIPPED"))
                hosts = figs.get("Which hosts carry the findings?")
                if hosts:
                    for host, total in zip(hosts["categories"], hosts["totals"]):
                        self.assertEqual(total, sum(1 for f in m["findings"] if f.get("host") == host))


    def test_overlapping_update_categories_are_never_summed(self):
        """Security, regular and held updates overlap; no chart, tile or total adds them up."""
        audits = ("aktualizacje-audyt-szczegolowy.yml", "aktualizacje-audyt.yml", "aktualizacje-security.yml")
        seen = 0
        for rid, _, m, out, _ in self.each():
            with self.subTest(rid):
                if not any(f in m["checks"] for f in audits):
                    continue
                seen += 1
                for g in out["summary"]["groups"]:
                    self.assertFalse([f["title"] for f in g["figures"] if f.get("check") in audits])
                    self.assertFalse([t for t in g["tiles"] if t["field"] in
                                      {k for a in audits if a in registry.CHECKS for k, _ in registry.CHECKS[a].fields}])
        self.assertGreater(seen, 0)


class HistoricalReportTests(Cases):
    def test_reports_without_an_assessment_have_no_levels(self):
        legacy = [c for c in self.cases if not c[3]["assessed"]]
        self.assertGreater(len(legacy), 0)
        for rid, _, m, out, _ in legacy:
            self.assertEqual(out["verdict"]["highest"], "unassessed")
            for g in out["summary"]["groups"]:
                for f in g["figures"]:
                    self.assertFalse(f.get("bands"), f["title"])
                    for row in f.get("rows") or []:
                        self.assertIsNone(row.get("severity"))

    def test_rules_v3_reports_use_the_frozen_history_levels(self):
        for rid, _, m, out, _ in self.each():
            with self.subTest(rid):
                if out["rules_version"] == 3:
                    for f in figures_of(out).values():
                        if f.get("policy") == "memory":
                            self.assertEqual(f["bands"], [85, 95])
                        if f.get("policy") == "tls":
                            self.assertEqual(f["bands"], [30, 7, 0])

    def test_changing_current_policies_does_not_change_an_old_report(self):
        rid, report = self.cases[-1][0], self.cases[-1][1]
        before = json.dumps(view.build(report), sort_keys=True)
        saved = dict(rules._POLICIES)
        try:
            rules._POLICIES["memory"] = dataclasses.replace(rules.POLICIES["memory"], warning=50, high=60)
            rules._POLICIES["disk"] = dataclasses.replace(rules.POLICIES["disk"], warning=40, high=50)
            self.assertEqual(json.dumps(view.build(report), sort_keys=True), before)
        finally:
            rules._POLICIES.clear()
            rules._POLICIES.update(saved)

    def test_a_rules_v4_report_uses_the_levels_it_stored(self):
        report = json.loads(FIXTURES[0].read_text())
        report["assessment"] = rules.assessment({k: v for k, v in report.items() if k != "assessment"})
        for p in report["assessment"]["policies"]:
            if p["name"] == "disk":
                p["warning"], p["high"] = 70, 80  # as if a v4 report had been saved with other levels
        out = view.build(publish.project(report, FIXTURES[0].stem))
        root = figures_of(out)["How full is the root filesystem?"]
        self.assertEqual(root["bands"], [70, 80])

    def test_withheld_measurements_are_counted_without_keys_or_values(self):
        path = next(p for p in FIXTURES if '"type": "operations"' in p.read_text())
        report = json.loads(path.read_text())
        run = next(r for r in report["runs"] if any(e["type"] == "operations" for e in r["events"]))
        event = next(e for e in run["events"] if e["type"] == "operations")
        event["metrics"]["Api token"] = "abc"
        out = view.build(publish.project(report, path.stem))
        block = next(c for cat in out["results"] for c in cat["checks"] if c["file"] == run["playbook"])
        self.assertEqual(block["withheld"], {"invalid": 1})
        self.assertNotIn("Api token", json.dumps(out))


class BeforeAfterTests(unittest.TestCase):
    def report(self, *checks):
        r = {"title": "aktualizacje-pakiety.yml | Apply", "target": "node", "status": "OK",
             "started": "2026-12-14T07:00:00+00:00", "finished": "2026-12-14T07:10:00+00:00",
             "delivery": {"status": "Nie wysłano"}, "runs": [], "application_checks": list(checks),
             "maintenance_attempted": True}
        stamp(r, "20261214T071000-0123456789ab")
        r["assessment"] = rules.assessment(r)
        return view.build(publish.project(r, r["report_id"]))

    def record(self, phase, age, version=1, status="OK"):
        return {"host": "node", "playbook": "moodle-diagnostyka.yml", "phase": phase, "status": status, "note": "",
                "metric_contract_version": version,
                "metrics": {"HTTP status": 200, "HTTP check": "Response received", "Service checks": "Configured units",
                            "Cron heartbeat": "Recorded", "Cron heartbeat age seconds": age,
                            "Cron heartbeat maximum age seconds": 900}}

    def test_measured_values_are_compared_at_equal_versions(self):
        out = self.report(self.record("Before", 400), self.record("After", 30))
        pair, = out["before_after"]["pairs"]
        self.assertTrue(pair["comparable"])
        age = next(v for v in pair["values"] if v["key"] == "Cron heartbeat age seconds")
        self.assertEqual((age["before"], age["after"], age["delta"]), (400, 30, -370))
        fig = figures_of(out)["Did the measured duration change across the maintenance?"]
        self.assertEqual([r["key"] for r in fig["rows"]], ["Cron heartbeat age seconds"])  # the unchanged limit is not drawn

    def test_different_contract_versions_are_not_compared(self):
        with patch.object(registry, "VERSION", 2):
            out = self.report(self.record("Before", 400, 1), self.record("After", 30, 2))
        pair, = out["before_after"]["pairs"]
        self.assertFalse(pair["comparable"])
        self.assertEqual(pair["values"], [])
        self.assertEqual(pair["not_compared"], "Recorded under different metric contract versions")

    def test_missing_after_and_worse_status(self):
        out = self.report(self.record("Before", 400))
        self.assertEqual(out["before_after"]["pairs"][0]["change"], "No After check recorded")
        out = self.report(self.record("Before", 400), self.record("After", 30, status="ERROR"))
        self.assertEqual(out["before_after"]["pairs"][0]["change"], "Worse after maintenance")
        self.assertFalse(out["before_after"]["all_after_ok"])


DEMO = "sakura-demo-metrics.yml"
DEMO_POLICY = rules.Policy("demo_heap", "percent", "higher_is_worse", 80, 90, None, "demo.heap",
                           "Heap use above threshold", "Review heap sizing and sustained load on the host.")


def demo_check(with_display=True):
    return registry.Check(
        "application", "operations",
        fields=(("Queue depth", "count"), ("Heap used percent", "percent"), ("Heap bytes", "count"), ("Role", "text")),
        patterns=((r"Volume " + registry.PATH + " percent", "percent"),),
        required_ok=("Queue depth", "Heap used percent"),
        display=display("Demo metrics", {
            "Queue depth": Field("Queue depth", "count", noun="jobs"),
            "Heap used percent": Field("Heap used", "percent", policy="demo_heap"),
            "Heap bytes": Field("Heap size", "bytes"),
            "Role": Field("Role", "text"),
            r"Volume " + registry.PATH + " percent": Field("Volume {match}", "percent"),
        }, stats=(("Heap used percent", "max"), ("Heap used percent", "above"), ("Queue depth", "sum")),
            charts=(Chart("bullet", "Heap used percent", "Which hosts use the most heap?"),
                    Chart("bar", "Queue depth", "Which hosts have the longest queues?"))) if with_display else None)


class NewPlaybookTests(unittest.TestCase):
    """A future playbook appears through its registry entry only, with no view code."""

    def setUp(self):
        registry._checks[DEMO] = demo_check()
        rules._POLICIES[DEMO_POLICY.name] = DEMO_POLICY
        self.addCleanup(registry._checks.pop, DEMO, None)
        self.addCleanup(rules._POLICIES.pop, DEMO_POLICY.name, None)

    def report(self, hosts=40):
        events = []
        for i in range(hosts):
            host = f"app-{i:02d}"
            if i == 3:
                events.append({"type": "operations", "host": host, "status": "UNKNOWN", "metrics": {}})
            elif i == 4:
                events.append({"type": "unreachable", "host": host})
            else:
                metrics = {"Queue depth": i, "Heap used percent": 50 + i, "Heap bytes": 2**30 + i,
                           "Role": "primary", "Volume /data percent": 10 + i}
                if i == 5:
                    metrics["Api token"] = "SyntheticSecret-7f3a"
                events.append({"type": "operations", "host": host, "status": "OK", "metrics": metrics})
        names = [f"app-{i:02d}" for i in range(hosts)]
        r = {"title": "Demo", "target": "apps", "status": "OK", "started": "2026-12-14T07:00:00+00:00",
             "finished": "2026-12-14T07:00:30+00:00", "delivery": {"status": "Nie wysłano"},
             "runs": [{"task": DEMO, "playbook": DEMO, "rc": 0, "expected_hosts": names, "metric_contract_version": 1,
                       "note": "", "events": events + [{"type": "stats", "hosts": {
                           h: ({"ok": 0, "unreachable": 1} if h == "app-04" else {"ok": 2}) for h in names}}]}]}
        stamp(r, "20261214T070030-0123456789ab")
        r["assessment"] = rules.assessment(r)
        return r

    def test_declared_charts_statistics_and_findings(self):
        out = view.build(publish.project(self.report(), "20261214T070030-0123456789ab"))
        figs = figures_of(out)
        heap = figs["Which hosts use the most heap?"]
        self.assertEqual((heap["type"], heap["unit"], heap["bands"], heap["check_name"]),
                         ("bullet", "percent", [80, 90], "Demo metrics"))
        self.assertEqual(heap["cap"]["shown"], 20)
        self.assertEqual(heap["cap"]["total"], 37)  # 40 hosts less UNKNOWN, unreachable and the withheld event
        self.assertEqual(len(heap["table"]["rows"]), 37)
        self.assertEqual(heap["rows"][0]["label"], "app-39")
        self.assertEqual({m["host"] for m in heap["missing"]}, {"app-03", "app-04", "app-05"})
        queue = figs["Which hosts have the longest queues?"]
        self.assertEqual(queue["table"]["rows"][0], ["app-39", "39\u00a0jobs"])
        group = next(g for g in out["summary"]["groups"] if heap in g["figures"])
        self.assertEqual(group["id"], "results")  # application checks chart with measurement results
        tiles = {(t["label"], t["stat"]): t for t in group["tiles"]}
        self.assertEqual(tiles["Heap used", "max"]["value"], 89)
        self.assertEqual(tiles["Heap used", "above"]["text"], "10 of 37")  # 80 % and above: hosts 30 to 39
        self.assertEqual(tiles["Queue depth", "sum"]["missing"], ["app-03", "app-04", "app-05"])
        found = {g["rule_id"] for g in out["findings"]["groups"]}
        self.assertIn("demo.heap", found)
        heap_group = next(g for g in out["findings"]["groups"] if g["rule_id"] == "demo.heap")
        self.assertEqual(heap_group["title"], "Heap use above threshold")  # the declared policy's own title
        self.assertIn("measurement.invalid", found)
        self.assertNotIn("SyntheticSecret", json.dumps(out))
        self.assertNotIn("Api token", json.dumps(out))

    def test_without_display_the_view_falls_back_to_neutral_defaults(self):
        registry._checks[DEMO] = demo_check(with_display=False)
        out = view.build(publish.project(self.report(), "20261214T070030-0123456789ab"))
        figs = [f for g in out["summary"]["groups"] for f in g["figures"] if f.get("check") == DEMO]
        self.assertEqual([f["field"] for f in figs], ["Heap used percent", "Heap bytes"])  # counts stay in the table
        for f in figs:
            self.assertTrue(f["default"])
            self.assertIsNone(f["bands"])
            self.assertEqual(len(f["table"]["head"]), 2)  # no threshold column
        group = next(g for g in out["summary"]["groups"] if g["id"] == "other")
        self.assertFalse(group["open"])
        block = next(c for cat in out["results"] for c in cat["checks"] if c["file"] == DEMO)
        self.assertEqual(block["name"], DEMO)
        self.assertEqual(block["rows"][0]["values"]["Heap bytes"]["unit"], "bytes")

    def test_an_unregistered_playbook_shows_no_metric(self):
        registry._checks.pop(DEMO)
        out = view.build(publish.project(self.report(6), "20261214T070030-0123456789ab"))
        block = next(c for cat in out["results"] for c in cat["checks"] if c["file"] == DEMO)
        self.assertFalse(block["registered"])
        self.assertTrue(all(row["values"] == {} for row in block["rows"]))
        self.assertNotIn("Queue depth", json.dumps(out))

    def test_names_and_categories_agree_with_the_registry(self):
        registry._checks.pop(DEMO)
        for name, check in registry.CHECKS.items():
            self.assertIn(name, view.NAMES)
            d = registry.presentation(name, rules.POLICY_UNITS)
            if d:
                self.assertEqual(d.title, view.NAMES[name])
            self.assertIn(check.category, view.CATEGORY)


class FormatterTests(unittest.TestCase):
    def test_a_recorded_non_zero_value_is_never_shown_as_zero(self):
        import sakura_report_format as fmt
        self.assertEqual(fmt.column("bytes", [47_923_200, 1022]), ["45.7 MiB", "0.001 MiB"])
        self.assertEqual(fmt.value("percent", 0.01), "0.01%")
        self.assertEqual(fmt.value("percent", 0), "0.0%")


if __name__ == "__main__":
    unittest.main()
