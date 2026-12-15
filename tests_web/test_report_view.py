"""Report page (issue #41, stage 8): every section server-rendered, readable without JavaScript."""
import copy
import html as htmllib
from html.parser import HTMLParser
import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import sakura_report_publish as publish
import sakura_report_registry as registry
import sakura_report_rules as rules
import sakura_reports_view as view
from sakura_report_model import stamp
from sakura_report_registry import Chart, Field, display
from sakura_reports_web import app as webapp
from sakura_reports_web import renderers
from sakura_reports_web.app import create_app
from sakura_reports_web.store import ReportStore
from tests_web.test_web import FIXTURES, GOOD, PACKAGE, Published, Signed, VALID_CONFIG

SECTIONS = ("attention", "results", "hosts", "coverage", "execution")
LEGACY = "20261102T053210-a95d3fc31a98"
TIMED_OUT = "20261209T054615-c7fd02635545"
MAINTENANCE = "20261210T210650-e57b93f3cfc7"
UPDATES = "20261212T060755-e6e92a8161e5"
BACKUP = "20261208T232020-d6dcff72b36b"
SCALE_SECURITY = "20261213T210450-acabd8b6fdbe"
SCALE_COMPREHENSIVE = "20261214T041831-d8bf9711699c"


WORDS = {"none": "No health check"}  # recorded tokens a renderer puts into words


def ids(page):
    return set(re.findall(r'\sid="([^"]+)"', page))


def fragment_links(page):
    return set(re.findall(r'href="#([^"]*)"', page))


def text(page):
    return re.sub(r"[ \t\r\n]+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", page)))


class FixturePageTests(Published):
    """All 37 review fixtures and the 2 scale reports, through publication, the store and HTTP."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        client = TestClient(create_app(cls.config_for(cls.dir), Signed(), cls.store), follow_redirects=False)
        cls.pages, cls.times = {}, {}
        for path in FIXTURES:
            start = time.perf_counter()
            response = client.get("/reports/" + path.stem)
            cls.times[path.stem] = time.perf_counter() - start
            assert response.status_code == 200, (path.stem, response.status_code)
            cls.pages[path.stem] = response.text

    @staticmethod
    def config_for(directory):
        from sakura_reports_web import config as cfg
        base = cfg.parse(VALID_CONFIG)
        return cfg.Config(**{**base.__dict__, "publication_dir": directory})

    def model(self, report_id):
        state, projection = self.store.get(report_id)
        return view.build(projection)

    def test_every_fixture_renders_every_section(self):
        self.assertEqual(len(self.pages), 39)
        for rid, page in self.pages.items():
            with self.subTest(rid):
                found = ids(page)
                for section in SECTIONS:
                    self.assertIn(section, found)
                self.assertIn("<h1>", page)
                self.assertIn(f'<span class="mono">{rid}</span>', page)
                self.assertNotIn("The full report view is not built yet", page)

    def test_every_in_page_link_has_a_target(self):
        for rid, page in self.pages.items():
            with self.subTest(rid):
                self.assertEqual(fragment_links(page) - ids(page) - {"main"}, set())

    def test_ids_are_unique(self):
        for rid, page in self.pages.items():
            with self.subTest(rid):
                found = re.findall(r'\sid="([^"]+)"', page)
                self.assertEqual(len(found), len(set(found)), [x for x in found if found.count(x) > 1][:3])

    def test_the_whole_report_is_in_the_html(self):
        """No JavaScript needed: every finding, check, host, measured value and run is in the markup."""
        for rid, page in self.pages.items():
            m = self.model(rid)
            body = text(page)
            with self.subTest(rid):
                for g in m["findings"]["groups"]:
                    self.assertIn(g["title"], body)
                    self.assertIn(g["recommendation"], body)
                    for item in g["items"]:
                        if item["goto"]:
                            self.assertIn(f'href="#{item["goto"]}"', page)
                for section in m["results"]:
                    for c in section["checks"]:
                        self.assertIn(f'id="{c["anchor"]}"', page)
                        for row in c["rows"]:
                            for v in row["values"].values():
                                if isinstance(v["value"], list):  # a renderer may split entries into columns
                                    for x in v["value"]:
                                        for part in (p for word in str(x).split()
                                                     for p in re.split(r":(?=\d+$)", word.strip("[]"))):
                                            self.assertIn(WORDS.get(part, part), body)
                                elif v["text"] and v["value"] is not None:
                                    self.assertIn(v["text"], body, (c["file"], row["host"], v["label"]))
                for host in m["hosts"]:
                    self.assertIn(host, body)
                for run in m["execution"]["runs"]:
                    self.assertIn(f'id="run-{run["run_id"]}"', page)

    def test_every_figure_has_its_data_table(self):
        for rid, page in self.pages.items():
            m = self.model(rid)
            body = text(page)
            with self.subTest(rid):
                for g in m["summary"]["groups"]:
                    self.assertIn(g["title"], body)
                    for f in g["figures"]:
                        self.assertIn(f["title"], body)
                        for row in f["table"]["rows"]:
                            for cell in row:
                                self.assertIn(str(cell), body)

    def test_only_the_two_static_scripts_and_no_inline_style(self):
        for rid, page in self.pages.items():
            with self.subTest(rid):
                self.assertEqual(re.findall(r"<script[^>]*>", page),
                                 ['<script src="/static/js/theme.js">', '<script src="/static/js/app.js" defer>'])
                self.assertNotIn("style=", page)
                self.assertNotRegex(page, r"\son[a-z]+=")

    def test_scale_reports_fold_quiet_hosts_and_stay_fast(self):
        for rid in (SCALE_SECURITY, SCALE_COMPREHENSIVE):
            page = self.pages[rid]
            self.assertRegex(page, r"Show \d+ more hosts with an OK result")
            self.assertIn('<details class="quiet-fold">', page)
            self.assertLess(self.times[rid], 2.0)
        self.assertLess(sum(self.times.values()), 10.0)

    def test_a_link_to_a_folded_measurement_still_has_its_target(self):
        page = self.pages[SCALE_SECURITY]
        folded = page.split('<details class="quiet-fold">', 1)[1]
        anchors = set(re.findall(r'<th scope="row" class="host" id="([^"]+)"', folded))
        self.assertTrue(anchors)
        matrix = page.split('id="hosts"', 1)[1]
        self.assertTrue(anchors & fragment_links(matrix))

    def test_legacy_report_is_shown_as_recorded(self):
        body = text(self.pages[LEGACY])
        self.assertIn("Not assessed", body)
        self.assertIn("No assessment for this report", body)
        self.assertIn("Legacy reports have no recorded plan", body)
        self.assertIn("Recorded, not assessed", body)
        self.assertNotIn("Recommended:", body)
        self.assertIn("Candidates", body)  # updates audit dedicated renderer
        self.assertIn("Root filesystem", body)

    def test_partial_report_lists_missing_hosts_and_unrun_checks(self):
        body = text(self.pages[TIMED_OUT])
        self.assertIn("Hosts without a measurement", body)
        self.assertIn("Checks not run", body)
        self.assertIn("Not run", body)
        self.assertIn("failed or did not respond", body)

    def test_maintenance_before_after_and_package_delta(self):
        page = self.pages[MAINTENANCE]
        body = text(page)
        self.assertIn("Application checks before and after", body)
        self.assertIn("Worse after maintenance", body)
        self.assertIn("Values measured in both phases", body)
        self.assertIn("3 packages changed.", body)
        self.assertIn("As planned", body)
        self.assertIn("Yes, not performed automatically", body)
        self.assertIn("Some recorded data is not shown", body)

    def test_dedicated_renderers(self):
        updates = text(self.pages[UPDATES])
        for word in ("How many updates wait on each host?", "Does the simulated upgrade cover every candidate?",
                     "Hosts with security candidates", "Simulated upgrade"):
            self.assertIn(word, updates)
        backup = text(self.pages[BACKUP])
        self.assertIn("Did each archive pass verification?", backup)
        self.assertIn("they do not prove it can be restored", backup)
        comprehensive = self.pages[GOOD]
        body = text(comprehensive)
        for word in ("Disk usage by mount", "Inode use by mount", "Where do the hosts listen?", "Listening sockets",
                     "Effective sshd settings", "Rule thresholds: 30 days", "How loaded is each host?",
                     "Expected containers"):
            self.assertIn(word, body)
        self.assertIn('class="gauge-fill err"', comprehensive)  # mon-01 /var 92 %, above the high threshold
        self.assertIn('aria-label="Memory used: 88.6%, above warning threshold"', comprehensive)
        self.assertIn("of 7.75\u00a0GiB", body)


class RendererTests(unittest.TestCase):
    def test_every_dedicated_renderer_is_for_a_registered_playbook(self):
        self.assertTrue(set(renderers.DEDICATED) <= set(registry.CHECKS))

    def test_segments_never_exceed_the_bar(self):
        for parts in ([("a", 1)], [("a", 1), ("b", 999)], [("a", 0), ("b", 3)], [("a", 5)] * 7):
            segs = renderers.segments(parts)
            self.assertLessEqual(segs[-1]["x"] + segs[-1]["w"], 100.5)
            self.assertTrue(all(s["n"] for s in segs))
        self.assertEqual(renderers.segments([("a", 0)]), [])

    def test_a_value_a_dedicated_renderer_does_not_know_is_still_shown(self):
        """A field newly registered for a check with a dedicated renderer appears without code changes."""
        row = {"host": "db-01", "label": "db-01", "anchor": "m-wazuh-agent-audyt--db-01", "status": "OK",
               "measurement": "OK", "execution": "complete", "not_run": False, "records": {},
               "values": {"Role": {"value": "Agent", "text": "Agent", "label": "Role", "kind": "text"},
                          "Rule set": {"value": "strict", "text": "strict", "label": "Rule set", "kind": "text"}}}
        check = {"file": "wazuh-agent-audyt.yml", "name": "Wazuh agent", "rows": [row], "skipped": [],
                 "withheld": {}}
        parts = renderers.render_check(check, {"assessed": True, "finding_anchors": set()})
        extra = next(p for p in parts if p.get("caption") == "Other values recorded for Wazuh agent.")
        self.assertEqual(extra["rows"][0]["cells"][1]["items"][0][0], "Rule set")
        self.assertIsNone(extra["rows"][0]["cells"][0]["id"])  # the measurement anchor stays on the main table

    def test_gauge_marks_severity_in_words(self):
        self.assertEqual(renderers.gauge(96, "Memory", [85, 95], "high")["label"],
                         "Memory: 96.0%, above high threshold")
        self.assertEqual(renderers.gauge(10, "Memory")["label"], "Memory: 10.0%, no thresholds")
        self.assertEqual(renderers.gauge(None, "Memory")["t"], "muted")


HOSTILE = '"><script>alert(1)</script><img src=x onerror=alert(2)>&amp;'


class Elements(HTMLParser):
    """The elements a browser would build: scripts, images and event-handler attributes."""

    def __init__(self):
        super().__init__()
        self.scripts, self.images, self.handlers = [], 0, []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.scripts.append(dict(attrs).get("src"))
        if tag == "img":
            self.images += 1
        self.handlers += [(tag, name) for name, _ in attrs if name.startswith("on")]


def hostile(value):
    if isinstance(value, str):
        return value + HOSTILE
    if isinstance(value, list):
        return [hostile(x) for x in value]
    return value


class HostileContentTests(unittest.TestCase):
    """Every string a projection can carry reaches the page escaped, even past publication's own checks."""

    def render(self, projection):
        model = view.build(projection)
        return webapp._templates().get_template("report.html").render(
            model=model, page=renderers.prepare(model), report_id=projection["report_id"], principal=None)

    def poison(self, p):
        p = copy.deepcopy(p)
        p["title"] = hostile(p["title"])
        p["target"] = hostile(p.get("target") or "x")
        for run in p["runs"]:
            run["note"] = hostile(run.get("note") or "n")
            run["target"] = hostile(run.get("target") or "t")
            for e in run["events"]:
                if e.get("type") == "operations":
                    e["metrics"] = {k: hostile(v) for k, v in (e.get("metrics") or {}).items()}
                if e.get("type") == "service":
                    e["status"] = hostile(e["status"])
                if e.get("type") == "maintenance":
                    for k in ("services_checked", "failed_before", "failed_after"):
                        if isinstance(e.get(k), list):
                            e[k] = hostile(e[k] + ["u"])
                if e.get("type") == "package_delta":
                    for change in (e.get("actual") or []) + (e.get("planned") or []):
                        for k in ("name", "old", "new"):
                            if isinstance(change.get(k), str):
                                change[k] = hostile(change[k])
        if p.get("profile"):
            p["profile"]["title"] = hostile(p["profile"]["title"])
        for item in p.get("application_checks", []):
            item["note"] = hostile(item.get("note") or "n")
        a = p.get("assessment")
        if a:
            for f in a.get("findings", []):
                f["title"] = hostile(f.get("title") or "f")
                f["recommendation"] = hostile(f.get("recommendation") or "r")
        return p

    def test_hostile_strings_in_every_field_are_escaped(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name)
        out.chmod(0o750)
        for path in FIXTURES:
            publish.publish_file(path, out)
        for path in sorted(out.glob("*.json")):
            with self.subTest(path.stem):
                page = self.render(self.poison(json.loads(path.read_text())))
                parsed = Elements()
                parsed.feed(page)
                self.assertEqual(parsed.scripts, ["/static/js/theme.js", "/static/js/app.js"])
                self.assertEqual(parsed.images, 0)
                self.assertEqual(parsed.handlers, [])
                self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)


DEMO = "sakura-demo-metrics.yml"
DEMO_POLICY = rules.Policy("demo_heap", "percent", "higher_is_worse", 80, 90, None, "demo.heap",
                           "Heap use above threshold", "Review heap sizing and sustained load on the host.")
DEMO_ID = "20261214T070030-0123456789ab"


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


def demo_report(hosts):
    events, names = [], [f"app-{i:02d}" for i in range(hosts)]
    for i, host in enumerate(names):
        if i == 3:
            events.append({"type": "operations", "host": host, "status": "UNKNOWN", "metrics": {}})
        elif i == 4:
            events.append({"type": "unreachable", "host": host})
        else:
            metrics = {"Queue depth": i, "Heap used percent": 50 + i, "Heap bytes": 2**30 + i, "Role": "primary",
                       "Volume /data percent": 10 + i}
            if i == 5:
                metrics["Api token"] = "SyntheticSecret-7f3a"  # unregistered: the whole event is withheld
            events.append({"type": "operations", "host": host, "status": "OK", "metrics": metrics})
    r = {"title": "Demo", "target": "apps", "status": "OK", "started": "2026-12-14T07:00:00+00:00",
         "finished": "2026-12-14T07:00:30+00:00", "delivery": {"status": "Nie wysłano"},
         "runs": [{"task": DEMO, "playbook": DEMO, "rc": 0, "expected_hosts": names, "metric_contract_version": 1,
                   "note": "", "events": events + [{"type": "stats", "hosts": {
                       h: ({"ok": 0, "unreachable": 1} if h == "app-04" else {"ok": 2}) for h in names}}]}]}
    stamp(r, DEMO_ID)
    r["assessment"] = rules.assessment(r)
    return r


class NewPlaybookPageTests(unittest.TestCase):
    """A synthetic playbook added only through the registry appears on the page with no template change."""

    def setUp(self):
        registry._checks[DEMO] = demo_check()
        rules._POLICIES[DEMO_POLICY.name] = DEMO_POLICY
        self.addCleanup(registry._checks.pop, DEMO, None)
        self.addCleanup(rules._POLICIES.pop, DEMO_POLICY.name, None)

    def page(self, hosts):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        source, out = Path(tmp.name) / "src", Path(tmp.name) / "published"
        source.mkdir()
        out.mkdir(mode=0o750)
        os.chmod(out, 0o750)
        path = source / f"{DEMO_ID}.json"
        path.write_text(json.dumps(demo_report(hosts)))
        self.assertEqual(publish.publish_file(path, out), "published")
        self.assertNotIn("SyntheticSecret", (out / path.name).read_text())
        store = ReportStore(out, os.getuid(), os.stat(out).st_gid, strict=False)
        client = TestClient(create_app(FixturePageTests.config_for(out), Signed(), store), follow_redirects=False)
        response = client.get("/reports/" + DEMO_ID)
        self.assertEqual(response.status_code, 200)
        return response.text

    def test_declared_labels_units_statistics_and_charts(self):
        for hosts in (6, 40):
            with self.subTest(hosts=hosts):
                page = self.page(hosts)
                body = text(page)
                self.assertIn("Demo metrics", body)
                self.assertIn('id="check-sakura-demo-metrics-yml"', page)
                for label in ("Queue depth", "Heap used", "Heap size", "Role", "Volume /data"):
                    self.assertIn(label, body)
                self.assertIn("1.00 GiB", body)  # bytes formatted by the registry unit
                self.assertIn("Which hosts use the most heap?", body)
                self.assertIn("Which hosts have the longest queues?", body)
                self.assertIn("Highest heap used", body)
                self.assertIn("Heap used, above a threshold", body)
                self.assertIn("Queue depth, total", body)
                self.assertIn("Hosts without a measurement", body)
                self.assertIn("app-03", body)
                self.assertNotIn("SyntheticSecret", page)
                self.assertNotIn("Api token", page)
                self.assertEqual(fragment_links(page) - ids(page) - {"main"}, set())
        self.assertRegex(page, r"Show \d+ more hosts with an OK result")
        self.assertIn("Heap use above threshold", text(page))  # hosts 30 to 39, from the declared policy
        self.assertIn("Review heap sizing and sustained load on the host.", text(page))

    def test_without_display_the_generic_table_still_shows_the_fields(self):
        registry._checks[DEMO] = demo_check(with_display=False)
        body = text(self.page(6))
        self.assertIn("Heap used percent", body)
        self.assertIn("Queue depth", body)
        self.assertIn("Recorded values", body)  # more than four fields: one key and value list per host

    def test_an_unregistered_playbook_shows_execution_only(self):
        page = self.page(6)
        registry._checks.pop(DEMO)
        body = text(self.page(6))
        self.assertIn("This check is not registered for display.", body)
        self.assertNotIn("Queue depth", body)
        self.assertIn("Queue depth", text(page))


class TemplateIndependenceTests(unittest.TestCase):
    def test_templates_and_static_files_name_no_playbook(self):
        names = [n for n in registry.CHECKS] + [n[:-4] for n in registry.CHECKS]
        for path in list((PACKAGE / "templates").glob("*.html")) + list((PACKAGE / "static" / "js").glob("*.js")):
            source = path.read_text()
            for name in names:
                with self.subTest(path=path.name, name=name):
                    self.assertNotIn(name, source)
