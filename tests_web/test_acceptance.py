"""Stage 9a: registry-driven reporting acceptance test (issue #41).

A typical new playbook (tests_web/acceptance) goes through the real pipeline: Ansible and the
sakura_report callback, the producer contract, the controller's report assembly, the assessment
with declared threshold policies, publication, the view model, and the authenticated HTTP pages.
The browser half is tests_web/browser/acceptance.test.mjs.

The last class proves the point of the stage: adding the playbook changes no route, template,
stylesheet or script of the web module.
"""
import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import sakura_report_format as fmt
import sakura_report_publish as publish
import sakura_report_registry as registry
import sakura_report_rules as rules
import sakura_reports_view as view
from sakura_report_registry import Chart, Field
from sakura_reports_web import renderers
from sakura_reports_web.app import create_app
from sakura_reports_web.store import ReportStore
from tests_web.acceptance import demo
from tests_web.test_report_view import FixturePageTests, fragment_links, ids, text
from tests_web.test_web import FIXTURES, Signed

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "sakura_reports_web"
SPEC = re.compile(r'<script type="application/json" data-chart-spec>(.*?)</script>', re.S)
FORBIDDEN = (demo.SECRET, "Api token", "<script>window.__demo", "__demo_xss", "/data;reboot", "reboot")
REQUIRED = os.environ.get("SAKURA_ACCEPTANCE_REQUIRED") == "1"  # CI: Ansible must be there, never skip
DECLARED = (("bullet", "Heap used percent", "Which hosts use the most heap?"),
            ("bar", "Queue depth", "Which hosts have the longest queues?"),
            ("histogram", "Latency ms", "How fast do the hosts answer?"))


FRONT_END = ("sakura_reports_web/app.py", "sakura_reports_web/charts.py", "sakura_reports_web/templates",
             "sakura_reports_web/static")


def references(names):
    """Ways front-end code could single out a playbook: its file name, its stem, its page anchors."""
    out = []
    for name in names:
        stem = name.rsplit(".", 1)[0]
        out.append(re.compile(r"(?<![\w-])(?:" + re.escape(name) + "|" + re.escape(stem) + r")(?![\w-])"
                              r"|check-" + re.escape(re.sub(r"[^a-z0-9]+", "-", name.lower()))
                              + r"|m-" + re.escape(re.sub(r"[^a-z0-9]+", "-", stem.lower())) + "--"))
    return out


def front_end_guard(root, base):
    """What a change adds, compared with ``base``: the playbooks it adds, the lines it adds to the
    front end that name one of them (must be none), and the front-end files it changes for any
    reason (allowed, only listed)."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout
    added = set()
    for line in git("diff", "--name-status", "-M", base + "...HEAD").splitlines():
        status, *paths = line.split("\t")
        if status[0] in "AR" and re.fullmatch(r"playbooks/[^/]+\.ya?ml|tests_web/acceptance/[^/]+\.ya?ml", paths[-1]):
            added.add(Path(paths[-1]).name)
    patterns = references(added)
    named = [line for line in git("diff", "-U0", base + "...HEAD", "--", *FRONT_END).splitlines()
             if line.startswith("+") and not line.startswith("+++") and any(p.search(line) for p in patterns)]
    changed = sorted(set(git("diff", "--name-only", base + "...HEAD", "--", *FRONT_END).split()))
    return sorted(added), named, changed


def accepted_values(hosts):
    """Oracle, independent of the viewer: metrics of each host whose event the registry accepted."""
    _, events = demo.recorded(hosts)
    return {e["host"]: e["metrics"] for e in events
            if e["type"] == "operations" and registry.validate_operation(demo.NAME, e, registry.VERSION)
            and e["status"] in ("OK", "WARNING")}


class Pipeline(unittest.TestCase):
    """The demo playbook registered for each test, and its reports published and served."""

    def setUp(self):
        self.enterContext(demo.registered())

    def publish(self, stored):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        source, out = Path(tmp.name) / "stored", Path(tmp.name) / "published"
        source.mkdir()
        out.mkdir(mode=0o750)
        os.chmod(out, 0o750)
        path = source / (stored["report_id"] + ".json")
        path.write_text(json.dumps(stored))
        self.assertEqual(publish.publish_file(path, out), "published")
        return out, out / path.name

    def client(self, out):
        store = ReportStore(out, os.getuid(), os.stat(out).st_gid, strict=False)
        return TestClient(create_app(FixturePageTests.config_for(out), Signed(), store), follow_redirects=False)

    def served(self, hosts, stored=None):
        stored = stored or demo.report(hosts)[0]
        out, path = self.publish(stored)
        client = self.client(out)
        page = client.get("/reports/" + stored["report_id"])
        self.assertEqual(page.status_code, 200)
        return page.text, client, json.loads(path.read_text())

    def model(self, hosts):
        _, published = self.publish(demo.report(hosts)[0])
        return view.build(json.loads(published.read_text()))

    @staticmethod
    def specs(page):
        return [json.loads(s) for s in SPEC.findall(page)]


class RegistrationTests(Pipeline):
    """Metric registration and the registry self-check, as the repository's own entries get."""

    def test_the_entry_passes_the_registry_self_check(self):
        policies = {p.name: p.unit for p in rules.POLICIES.values()}
        self.assertEqual([e for e in registry.registry_errors(policies) if e.startswith(demo.NAME)], [])
        self.assertEqual([e for p in demo.POLICIES for e in rules.policy_errors(p.name, p)], [])
        self.assertIs(registry.presentation(demo.NAME, policies), registry.CHECKS[demo.NAME].display)
        self.assertNotIn(demo.NAME, renderers.DEDICATED)  # the generic renderer, nothing written for it

    def test_every_key_resolves_to_its_declared_label_unit_and_policy(self):
        expected = {"Queue depth": ("Queue depth", "count", None), "Heap used percent": ("Heap used", "percent", "demo_heap"),
                    "Cache hit percent": ("Cache hit rate", "percent", "demo_cache"), "Heap bytes": ("Heap size", "bytes", None),
                    "Latency ms": ("Request latency", "ms", None), "Role": ("Role", "text", None),
                    "Volume /var percent": ("Volume /var", "percent", None)}
        for key, (label, unit, policy) in expected.items():
            with self.subTest(key=key):
                spec = registry.field_spec(demo.NAME, key)
                self.assertEqual((spec["label"], spec["unit"], spec["policy"]), (label, unit, policy))
        self.assertIsNone(registry.field_spec(demo.NAME, "Api token"))

    def test_invalid_declarations_are_refused_and_fall_back_to_kind_based_defaults(self):
        policies = {p.name: p.unit for p in rules.POLICIES.values()}
        base = demo.check()
        fields = dict(base.display.fields)
        broken = {
            "unknown unit": {**fields, "Queue depth": Field("Queue depth", "parsecs")},
            "policy on another unit": {**fields, "Queue depth": Field("Queue depth", "count", policy="demo_heap")},
            "unknown policy": {**fields, "Heap used percent": Field("Heap used", "percent", policy="nope")},
            "unregistered key": {**fields, "Api token": Field("Api token", "text")},
        }
        for reason, declared in broken.items():
            with self.subTest(reason=reason):
                check = base.__class__(**{**base.__dict__, "display": registry.Display(
                    base.display.title, tuple(declared.items()), base.display.stats, base.display.charts)})
                registry._checks[demo.NAME] = check
                self.assertNotEqual(registry.display_errors(demo.NAME, check, policies), [])
                self.assertIsNone(registry.presentation(demo.NAME, policies))
        for reason, chart in {"chart type not allowed for the unit": Chart("state", "Latency ms", "Is it on?"),
                              "chart of an undeclared field": Chart("bar", "Volume /x percent", "Which?")}.items():
            with self.subTest(reason=reason):
                check = base.__class__(**{**base.__dict__, "display": registry.Display(
                    base.display.title, base.display.fields, base.display.stats, base.display.charts + (chart,))})
                self.assertNotEqual(registry.display_errors(demo.NAME, check, policies), [])

    def test_the_policies_are_well_formed_and_point_the_right_way(self):
        heap, cache = demo.POLICIES
        self.assertEqual([rules.evaluate(heap, v) for v in (79.9, 80, 89.9, 90, None)],
                         [None, "medium", "medium", "high", None])
        self.assertEqual([rules.evaluate(cache, v) for v in (90.1, 90, 75.1, 75, math.nan)],
                         [None, "medium", "medium", "high", None])

    def test_the_playbook_is_test_only(self):
        self.assertFalse((ROOT / "playbooks" / demo.NAME).exists())
        registry._checks.pop(demo.NAME)
        self.assertNotIn(demo.NAME, registry.CHECKS)  # only the test overlay registers it


class PlaybookRunTests(unittest.TestCase):
    """The recorded runs are what the real playbook emits through the real callback."""

    def setUp(self):
        if not (shutil.which("ansible-playbook") and shutil.which("ssh")):
            if REQUIRED:
                self.fail("ansible-playbook and ssh are required (SAKURA_ACCEPTANCE_REQUIRED=1)")
            self.skipTest("Ansible not installed")

    def test_a_fresh_run_matches_the_recorded_fixtures(self):
        for hosts in (6, 40):
            with self.subTest(hosts=hosts), tempfile.TemporaryDirectory() as tmp:
                rc, events = demo.run_playbook(hosts, tmp)
                self.assertEqual((rc, demo.canonical(events)), demo.recorded(hosts))

    def test_the_playbook_is_read_only(self):
        for hosts in (6, 40):
            stats, = [e for e in demo.recorded(hosts)[1] if e["type"] == "stats"]
            self.assertEqual(sorted(stats["hosts"]), [demo.host_name(i) for i in range(1, hosts + 1)])
            self.assertTrue(all(s["changed"] == 0 for s in stats["hosts"].values()))


class ControllerPathTests(Pipeline):
    """The console's own path, not a report assembled in test code: run_manual, Store.run_one with
    ansible-playbook and the callback, Store.save_report with its ID, assessment and publication."""

    def setUp(self):
        super().setUp()
        if not (shutil.which("ansible-playbook") and shutil.which("ssh")):
            if REQUIRED:
                self.fail("ansible-playbook and ssh are required (SAKURA_ACCEPTANCE_REQUIRED=1)")
            self.skipTest("Ansible not installed")

    @staticmethod
    def found(report):
        return sorted((f["rule_id"], f.get("host"), f["severity"], f.get("metric")) for f in report["assessment"]["findings"])

    def test_the_controller_stores_publishes_and_serves_what_the_fixtures_describe(self):
        for hosts in (6, 40):
            with self.subTest(hosts=hosts), tempfile.TemporaryDirectory() as tmp:
                saved, store, published = demo.controller_run(hosts, tmp)
                stored_path, = store.reports()
                stored = json.loads(stored_path.read_text())
                self.assertEqual(stored, saved)
                self.assertEqual(stored_path.stem, saved["report_id"])
                rc, raw = demo.recorded(hosts)
                accepted, rejected = registry.adapt_events(demo.NAME, raw)
                run, = stored["runs"]
                self.assertEqual(demo.canonical(run["events"]), demo.canonical(accepted))
                self.assertEqual((run["rc"], run["metric_contract_version"]), (rc, registry.VERSION))
                self.assertEqual(run["note"], f"Report measurement contract rejected {rejected} event(s).")
                built, _ = demo.report(hosts)
                self.assertEqual(stored["status"], built["status"])
                self.assertEqual(self.found(stored), self.found(built))
                for value in FORBIDDEN:
                    self.assertNotIn(value, stored_path.read_text())
                status = json.loads((store.base / "publish-status.json").read_text())
                self.assertEqual((status["result"], status["report_id"]), ("published", saved["report_id"]))
                projection = json.loads((published / stored_path.name).read_text())
                figures = lambda model: [(f["type"], f["field"], [(r["host"], r["value"]) for r in f["rows"]])
                                         for g in model["summary"]["groups"] for f in g["figures"]
                                         if f.get("check") == demo.NAME]
                _, built_path = self.publish(built)
                self.assertEqual(figures(view.build(projection)),
                                 figures(view.build(json.loads(built_path.read_text()))))
                page = self.client(published).get("/reports/" + saved["report_id"])
                self.assertEqual(page.status_code, 200)
                self.assertIn("Which hosts use the most heap?", text(page.text))
                self.assertIn('id="m-sakura-demo-metrics--demo-01"', page.text)


class ContractTests(Pipeline):
    """Unsafe and unregistered values stop at the callback or the producer contract."""

    def test_the_callback_refuses_unsafe_values_before_anything_is_stored(self):
        try:
            from callback_plugins.sakura_report import operations_event
        except ModuleNotFoundError:
            if REQUIRED:
                raise
            self.skipTest("Ansible not installed (the recorded runs still show the refusals)")
        for i, reason in ((6, "markup in a text value"), (7, "NaN"), (11, "a key with unsafe characters")):
            with self.subTest(reason=reason):
                case = demo.host_values(i, 40)
                metrics = dict(case["values"])
                for key in case.get("nan", []):
                    metrics[key] = float("nan")
                self.assertIsNone(operations_event({"status": "OK", "metrics": metrics}))
                hosts = {e.get("host") for e in demo.recorded(40)[1] if e["type"] == "operations"}
                self.assertNotIn(demo.host_name(i), hosts)

    def test_the_registry_rejects_whole_events_against_the_contract(self):
        _, events = demo.recorded(40)
        by_host = {e["host"]: e for e in events if e["type"] == "operations"}
        for i, reason in ((5, "unregistered metric"), (8, "count sent as text"), (9, "percent above 100"),
                          (10, "OK without a required field")):
            with self.subTest(reason=reason):
                self.assertFalse(registry.validate_operation(demo.NAME, by_host[demo.host_name(i)], registry.VERSION))
        for i in (1, 2, 3, 12, 13):
            self.assertTrue(registry.validate_operation(demo.NAME, by_host[demo.host_name(i)], registry.VERSION))
        self.assertEqual([demo.report(h)[1] for h in (6, 40)], [1, 4])
        stored, _ = demo.report(40)
        self.assertEqual(stored["runs"][0]["note"], "Report measurement contract rejected 4 event(s).")
        self.assertEqual(stored["status"], "BŁĄD")  # rejected events and an unreachable host fail the run

    def test_rejected_values_appear_nowhere(self):
        for hosts in (6, 40):
            with self.subTest(hosts=hosts):
                stored, _ = demo.report(hosts)
                page, client, published = self.served(hosts, stored)
                listing = client.get("/reports").text
                for where, content in (("stored", json.dumps(stored)), ("published", json.dumps(published)),
                                       ("page", page), ("list", listing),
                                       ("chart specs", json.dumps(self.specs(page)))):
                    for value in FORBIDDEN:
                        self.assertNotIn(value, content, where)


class AssessmentTests(Pipeline):
    """Threshold policies produce findings and recommendations; missing data is never a pass."""

    def findings(self, hosts):
        return demo.report(hosts)[0]["assessment"]["findings"]

    def test_threshold_findings_follow_the_declared_policies(self):
        heap, cache = demo.POLICIES
        for hosts in (6, 40):
            with self.subTest(hosts=hosts):
                got = sorted((f["rule_id"], f["host"], f["severity"]) for f in self.findings(hosts)
                             if f["rule_id"].startswith("demo."))
                values = accepted_values(hosts)
                expected = sorted(
                    [(heap.rule_id, h, rules.evaluate(heap, m["Heap used percent"])) for h, m in values.items()
                     if rules.evaluate(heap, m["Heap used percent"])] +
                    [(cache.rule_id, h, rules.evaluate(cache, m["Cache hit percent"])) for h, m in values.items()
                     if rules.evaluate(cache, m["Cache hit percent"])])
                self.assertEqual(got, expected)
                self.assertIn(("demo.heap", "demo-01", "high"), got)
                self.assertIn(("demo.cache", "demo-01", "high"), got)
                self.assertIn(("demo.heap", "demo-02", "medium"), got)
                for f in self.findings(hosts):
                    if f["rule_id"] == heap.rule_id:
                        self.assertEqual(f["recommendation"], heap.recommendation)

    def test_missing_measurements_are_findings_not_zeros(self):
        found = {(f["host"], f["rule_id"]) for f in self.findings(40)}
        self.assertIn(("demo-03", "measurement.incomplete"), found)            # UNKNOWN
        self.assertIn(("demo-04", "execution.host_failed"), found)            # unreachable
        for i in (5, 6, 7, 8, 9, 10, 11):                                      # refused or rejected
            self.assertIn((demo.host_name(i), "measurement.missing_or_ambiguous"), found)
        self.assertFalse(any(h == "demo-12" for h, _ in found))               # NA is not a problem
        self.assertFalse(any(h in (demo.host_name(i) for i in range(3, 12)) and r.startswith("demo.")
                             for h, r in found))


class PublicationAndModelTests(Pipeline):
    def test_publication_keeps_the_assessment_byte_for_byte(self):
        stored, _ = demo.report(40)
        _, path = self.publish(stored)
        published = json.loads(path.read_text())
        self.assertEqual(json.dumps(published["assessment"], sort_keys=True),
                         json.dumps(stored["assessment"], sort_keys=True))

    def test_statistic_tiles_count_only_what_was_measured(self):
        for hosts in (6, 40):
            with self.subTest(hosts=hosts):
                values = accepted_values(hosts)
                measured = sorted(values)
                group, = [g for g in self.model(hosts)["summary"]["groups"] if any(
                    f.get("check") == demo.NAME for f in g["figures"])]
                tiles = {(t["field"], t["stat"]): t for t in group["tiles"]}
                self.assertEqual(set(tiles), {("Heap used percent", "max"), ("Heap used percent", "above"),
                                              ("Cache hit percent", "above"), ("Queue depth", "sum")})
                heap = [values[h]["Heap used percent"] for h in measured]
                self.assertEqual(tiles["Heap used percent", "max"]["text"], fmt.value("percent", max(heap)))
                self.assertEqual(tiles["Queue depth", "sum"]["text"],
                                 fmt.value("count", sum(values[h]["Queue depth"] for h in measured)))
                above = sum(v >= 80 for v in heap)
                below = sum(values[h]["Cache hit percent"] <= 90 for h in measured)
                self.assertEqual(tiles["Heap used percent", "above"]["text"], f"{above} of {len(measured)}")
                self.assertEqual(tiles["Cache hit percent", "above"]["text"], f"{below} of {len(measured)}")
                self.assertEqual(tiles["Cache hit percent", "above"]["direction"], "lower_is_worse")
                for tile in tiles.values():
                    self.assertEqual(tile["hosts"], len(measured))  # a missing value is never counted as zero
                missing = set(tiles["Heap used percent", "max"]["missing"])
                self.assertEqual(missing, {demo.host_name(i) for i in range(1, hosts + 1)} - set(measured)
                                 - ({"demo-12"} if hosts > 6 else set()))

    def test_exactly_the_declared_charts_with_bands_caps_and_complete_rows(self):
        for hosts in (6, 40):
            with self.subTest(hosts=hosts):
                values = accepted_values(hosts)
                figures = [f for g in self.model(hosts)["summary"]["groups"] for f in g["figures"]
                           if f.get("check") == demo.NAME]
                self.assertEqual([(f["type"], f["field"], f["title"]) for f in figures], list(DECLARED))
                bullet, bar, histogram = figures
                self.assertEqual((bullet["policy"], bullet["bands"]), ("demo_heap", [80, 90]))
                self.assertEqual((bar.get("policy"), bar.get("bands") or []), (None, []))  # no policy, no bands
                for f, key in ((bullet, "Heap used percent"), (bar, "Queue depth")):
                    self.assertEqual(sorted(r["host"] for r in f["rows"]), sorted(values))
                    for r in f["rows"]:
                        self.assertEqual(r["value"], values[r["host"]][key])
                missing = {m["host"]: m["state"] for m in bullet["missing"]}
                self.assertEqual((missing["demo-03"], missing["demo-04"]), ("UNKNOWN", "FAILED"))

    def test_the_view_model_is_plain_json(self):
        model = self.model(40)
        self.assertEqual(json.loads(json.dumps(model)), model)


class PageTests(Pipeline):
    """The authenticated pages, read as the server sends them."""

    def test_the_report_list_shows_both_runs(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / "published"
        out.mkdir(mode=0o750)
        os.chmod(out, 0o750)
        for path in demo.write_reports(tmp.name):
            self.assertEqual(publish.publish_file(path, out), "published")
        listing = self.client(out).get("/reports")
        self.assertEqual(listing.status_code, 200)
        for report_id in demo.REPORT_IDS.values():
            self.assertIn(f'href="/reports/{report_id}"', listing.text)
        self.assertIn(demo.TITLE, text(listing.text))

    def test_the_check_appears_in_its_category_with_declared_labels_and_formatted_values(self):
        for hosts in (6, 40):
            with self.subTest(hosts=hosts):
                page, _, _ = self.served(hosts)
                body = text(page)
                block = page.split('id="check-sakura-demo-metrics-yml"', 1)[1]
                self.assertIn("Applications", body)
                self.assertIn(demo.TITLE, body)
                for label in ("Queue depth", "Heap used", "Cache hit rate", "Heap size", "Request latency", "Role",
                              "Volume /data"):
                    self.assertIn(label, text(block))
                self.assertIn("512 MiB", block)   # Heap bytes of demo-01, bytes unit
                self.assertIn("7.25 ms", block)   # Latency of demo-01, three significant digits
                self.assertIn("92.5%", block)
                if hosts > 6:
                    self.assertIn("Volume /var", text(block))
                self.assertEqual(fragment_links(page) - ids(page) - {"main"}, set())

    def test_statistic_tiles_and_their_wording(self):
        body = text(self.served(6)[0])
        for line in ("Highest heap used 92.5%", "Heap used, at or above the warning level 2 of 2",
                     "Hosts at or above the warning level (80.0%)",
                     "Cache hit rate, at or below the warning level 1 of 2",
                     "Hosts at or below the warning level (90.0%); lower is worse",
                     "not recorded on demo-03, demo-04, demo-05, demo-06"):
            self.assertIn(line, body)

    def test_findings_link_to_their_measurement_with_the_recommendation(self):
        page, _, _ = self.served(6)
        attention = page.split('id="attention"', 1)[1].split('id="summary"', 1)[0]
        for title, recommendation in ((p.title, p.recommendation) for p in demo.POLICIES):
            self.assertIn(title, text(attention))
            self.assertIn(recommendation, text(attention))
        self.assertIn('href="#m-sakura-demo-metrics--demo-01"', attention)
        self.assertIn('id="m-sakura-demo-metrics--demo-01"', page)
        self.assertIn("demo-03", text(attention))  # UNKNOWN is listed for attention, not counted as zero

    def test_chart_specs_match_the_tables(self):
        for hosts in (6, 40):
            with self.subTest(hosts=hosts):
                page, _, _ = self.served(hosts)
                values = accepted_values(hosts)
                check, = [c for cat in self.model(hosts)["results"] for c in cat["checks"] if c["file"] == demo.NAME]
                table = {row["host"]: row["values"] for row in check["rows"]}
                specs = {s.get("summary", "").split("?")[0] + "?": s for s in self.specs(page)}
                for kind, key, question in DECLARED:
                    spec = specs[question]
                    self.assertEqual(spec["kind"], {"bullet": "bullet", "bar": "bars", "histogram": "histogram"}[kind])
                    if kind == "histogram":
                        self.assertEqual(sum(b["count"] for b in spec["bins"]), len(values))
                        continue
                    if hosts > 20:
                        self.assertEqual(spec["cap"], 20)
                    self.assertEqual(sorted(r["host"] for r in spec["rows"]), sorted(values))
                    self.assertEqual(sorted(spec["table_hosts"]), sorted(values))
                    figure = page.split(f">{question}</h4>", 1)[1].split("</figure>", 1)[0]
                    for r in spec["rows"]:
                        self.assertEqual(r["value"], table[r["host"]][key]["value"])  # the results table's number
                        self.assertIn(html.escape(r["text"]), figure)  # the figure's own data table, same text
                    if hosts > 20:
                        self.assertIn(f"Showing the 20 highest of {len(values)} hosts", text(figure))
                bullet = specs["Which hosts use the most heap?"]
                self.assertEqual([b["from"] for b in bullet["bands"]], [0, 80, 90])


class CompatibilityTests(Pipeline):
    """Kind-based defaults without display, older contract versions, older assessments, other reports."""

    def test_without_display_the_fields_show_with_kind_based_defaults(self):
        registry._checks[demo.NAME] = demo.check(with_display=False)
        for hosts in (6, 40):
            with self.subTest(hosts=hosts):
                page, _, _ = self.served(hosts)
                body = text(page)
                self.assertIn("Heap used percent", body)
                self.assertIn("Recorded values", body)
                self.assertNotIn("Which hosts use the most heap?", body)
                for value in FORBIDDEN:
                    self.assertNotIn(value, page)

    def test_a_run_saved_before_contract_versions_reads_the_same(self):
        stored, _ = demo.report(6, version=None)
        stored["runs"][0].pop("metric_contract_version")
        page, _, _ = self.served(6, stored)
        self.assertIn("92.5%", page)
        self.assertIn("Which hosts use the most heap?", text(page))

    def test_a_run_with_an_unknown_future_contract_is_withheld_not_guessed(self):
        _, events = demo.recorded(6)
        ops = [e for e in events if e["type"] == "operations"]
        self.assertTrue(all(not registry.validate_operation(demo.NAME, e, 99) for e in ops))

    def test_an_assessment_stored_before_a_policy_existed_is_shown_as_stored(self):
        rules._POLICIES.pop("demo_cache")
        stored, _ = demo.report(6)
        rules._POLICIES["demo_cache"] = demo.POLICIES[1]
        self.assertFalse(any(f["rule_id"] == "demo.cache" for f in stored["assessment"]["findings"]))
        page, _, published = self.served(6, stored)
        self.assertNotIn("Cache hit rate below threshold", text(page))
        self.assertEqual(published["assessment"], stored["assessment"])

    def test_other_reports_render_the_same_with_the_playbook_registered(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / "published"
        out.mkdir(mode=0o750)
        os.chmod(out, 0o750)
        paths = sorted(FIXTURES)
        for path in paths:
            publish.publish_file(path, out)
        client = self.client(out)
        with_demo = {p.stem: client.get("/reports/" + p.stem).text for p in paths}
        registry._checks.pop(demo.NAME)
        for p in demo.POLICIES:
            rules._POLICIES.pop(p.name)
        client = self.client(out)
        nonce = re.compile(r'nonce="[^"]*"|name="csrf[^"]*" value="[^"]*"')
        for stem, page in with_demo.items():
            with self.subTest(report=stem):
                self.assertEqual(nonce.sub("", page), nonce.sub("", client.get("/reports/" + stem).text))
        self.assertGreaterEqual(len(with_demo), 37)


class NoFrontEndChangeTests(Pipeline):
    """Adding a typical playbook needs no change to routing, HTML templates or JavaScript."""

    def front_end_files(self):
        for entry in FRONT_END:
            path = ROOT / entry
            yield from (sorted(p for p in path.rglob("*") if p.is_file()) if path.is_dir() else [path])

    def test_no_front_end_file_names_any_playbook(self):
        patterns = references(registry.CHECKS)
        for path in self.front_end_files():
            if path.suffix in (".woff2", ".png", ".svg") or "vendor" in path.parts:
                continue
            content = path.read_text(encoding="utf-8")
            with self.subTest(file=str(path.relative_to(ROOT))):
                self.assertEqual([p.pattern[:60] for p in patterns if p.search(content)], [])

    def test_routes_do_not_depend_on_the_registry(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name)
        os.chmod(out, 0o750)

        def routes():
            app = self.client(out).app
            return sorted((getattr(r, "path", ""), tuple(sorted(getattr(r, "methods", None) or ()))) for r in app.routes)
        with_demo = routes()
        registry._checks.pop(demo.NAME)
        self.assertEqual(with_demo, routes())

    def test_the_fixture_package_imports_nothing_from_the_web_module(self):
        for path in (ROOT / "tests_web" / "acceptance").glob("*.py"):
            self.assertNotRegex(path.read_text(), r"sakura_reports_web", str(path))

    def test_playbooks_added_on_the_branch_need_no_front_end_code(self):
        """CI guard, run with SAKURA_GUARD_BASE (for example origin/main) in a full clone.

        Every playbook the branch adds (in playbooks/, or the acceptance fixture) is registered,
        and no line the branch adds to a front-end file names it. Front-end changes made for other
        reasons in the same change are allowed and listed: the rule is that the new playbook does
        not need them, not that they never happen.
        """
        base = os.environ.get("SAKURA_GUARD_BASE")
        if not base and REQUIRED:
            self.fail("SAKURA_GUARD_BASE is required (SAKURA_ACCEPTANCE_REQUIRED=1)")
        if not base:
            self.skipTest("SAKURA_GUARD_BASE not set")
        added, named, changed = front_end_guard(ROOT, base)
        for name in added:
            self.assertIn(name, registry.CHECKS, "an added playbook must have a registry entry")
        self.assertEqual(named, [], "the front end must not single out an added playbook")
        if changed:
            print(f"\nGuard: {len(changed)} front-end file(s) changed for other reasons, allowed: "
                  + ", ".join(changed), file=sys.stderr)

    def test_the_guard_allows_unrelated_front_end_changes_and_refuses_playbook_specific_ones(self):
        if not shutil.which("git"):
            self.skipTest("git not installed")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = Path(tmp.name)

        def git(*args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=repo,
                           check=True, capture_output=True)

        def write(path, content):
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_text(content)
        git("init", "-q", "-b", "main")
        write("sakura_reports_web/app.py", "routes = []\n")
        write("sakura_reports_web/static/js/charts.js", "var kinds = {};\n")
        write("playbooks/old-check.yml", "---\n")
        git("add", "-A")
        git("commit", "-q", "-m", "base")
        git("checkout", "-q", "-b", "change")
        write("playbooks/redis-diagnostyka.yml", "---\n")
        write("playbooks/old-check.yml", "--- # changed\n")
        write("sakura_reports_web/app.py", "routes = ['/healthz']\n")  # a fix made in the same change
        git("add", "-A")
        git("commit", "-q", "-m", "a playbook and an unrelated front-end fix")
        added, named, changed = front_end_guard(repo, "main")
        self.assertEqual((added, named, changed), (["redis-diagnostyka.yml"], [], ["sakura_reports_web/app.py"]))
        for line in ("if (file === 'redis-diagnostyka.yml') draw();", "var stem = 'redis-diagnostyka';",
                     "el = document.getElementById('check-redis-diagnostyka-yml');",
                     "location.hash = '#m-redis-diagnostyka--db-01';"):
            with self.subTest(line=line):
                write("sakura_reports_web/static/js/charts.js", "var kinds = {};\n" + line + "\n")
                git("commit", "-q", "-am", "single out the new playbook")
                self.assertEqual(front_end_guard(repo, "main")[1], ["+" + line])
                git("reset", "-q", "--hard", "HEAD~1")
        write("sakura_reports_web/static/js/charts.js", "var kinds = {}; // old-check.yml\n")
        git("commit", "-q", "-am", "a comment about an existing playbook")
        self.assertEqual(front_end_guard(repo, "main")[1], [])  # existing playbooks are not this guard's concern
