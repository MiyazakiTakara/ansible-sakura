"""Stage 12 audit: every registered check renders, not only those the review fixtures happen to hold.

The review and scale fixtures hold only some of the registered checks. For each registered
check with the operations adapter, read from the registry when the tests run, this builds a synthetic run whose values follow the check's current
contract (fixed fields and one key per pattern), assesses it with the real rules, publishes it
with the real publication code and renders it through the real app. Every value must be
published (none withheld), every field must appear under its registered label, and the page
must hold the check's section and the chart data the declaration asks for. Checks with a fixed
projection (legacy, audit, package and maintenance adapters) are covered by the fixtures or by
LEGACY_EVENTS below.

Nothing here counts the checks: a new, correctly registered playbook is picked up and rendered,
and never fails the suite only because the registry grew (AddedCheckTests).
"""

import datetime as dt
import json
import os
import re
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import sakura_report_publish as publish
import sakura_report_registry as registry
import sakura_report_rules as rules
from sakura_report_model import stamp
from sakura_reports_web.app import create_app
from sakura_reports_web.store import ReportStore
from tests_web.test_report_view import FixturePages, text
from tests_web.test_web import FIXTURES, Signed

HOSTS = ("node-01", "node-02", "node-03")
FILLS = ("/data", "/", "example.org:443", "nginx.service", "nginx", "eth0", "app", "web-01", "sda",
         "ssh", "example", "25", "php-fpm", "Syntax php-fpm", "1")
def sample(kind, key, choices, n):
    """A valid value of ``kind``, distinct for each field (``n``), so the page can be searched for it."""
    if key == "HTTP status":  # the contract also bounds this one to 100..599
        return 200 + n
    if kind == "enum":
        return sorted(choices[key])[0]
    if kind == "timestamp":
        return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)).isoformat(timespec="seconds")
    return {"text": f"text{n}", "texts": [f"item{n}"], "ports": [1000 + n], "bool": True, "count": 700 + 7 * n,
            "integer": -100 - n, "percent": n + 0.5, "decimal": n + 0.25, "ip": f"192.0.2.{n}",
            "version": f"1.{n}.0"}[kind]


def pattern_key(pattern):
    prefix, suffix = registry._pattern_literals(pattern)  # noqa: SLF001
    for fill in FILLS:
        if re.fullmatch(pattern, prefix + fill + suffix):
            return prefix + fill + suffix
    raise AssertionError(f"no sample key for pattern {pattern!r}; add one to FILLS")


def metrics_for(name):
    contract = registry.contract(registry.CHECKS[name])
    keys = [(key, kind) for key, kind in contract.fields.items()]
    keys += [(pattern_key(pattern), kind) for pattern, kind in contract.patterns]
    return contract.version, {key: sample(kind, key, contract.choices, n) for n, (key, kind) in enumerate(keys, 1)}


def report_for(name, report_id):
    version, metrics = metrics_for(name)
    events = [{"type": "operations", "host": host, "status": "OK", "metrics": dict(metrics)} for host in HOSTS]
    r = {"title": "Every check", "target": "audit", "status": "OK", "started": "2026-12-16T07:00:00+00:00",
         "finished": "2026-12-16T07:00:30+00:00", "delivery": {"status": "Nie wysłano"},
         "runs": [{"task": name, "playbook": name, "rc": 0, "expected_hosts": list(HOSTS),
                   "metric_contract_version": version, "note": "",
                   "events": events + [{"type": "stats", "hosts": {h: {"ok": 3} for h in HOSTS}}]}]}
    stamp(r, report_id)
    r["assessment"] = rules.assessment(r)
    return r, metrics


def operations():
    """The registered checks with the operations adapter, read from the registry now."""
    return sorted(n for n, c in registry.CHECKS.items() if c.adapter == "operations")


def fixture_checks():
    found = set()
    for path in FIXTURES:
        for run in json.loads(path.read_text()).get("runs") or ():
            found.add(run.get("playbook") or run.get("task"))
    return found


LEGACY_EVENTS = {
    "aktualizacje-audyt.yml": [{"type": "audit", "host": h, "kandydaci": 5, "ubuntu_security": 2,
                                "symulacja_upgrade": 5, "symulacja_nieaktualizowane": 0, "restart": True}
                               for h in HOSTS],
    "aktualizacje-security.yml": [{"type": "audit", "host": h, "kandydaci": 3, "ubuntu_security": 3,
                                   "symulacja_upgrade": 3, "symulacja_nieaktualizowane": 0} for h in HOSTS],
    "aktualizacje-instalacja.yml": [e for h in HOSTS for e in (
        {"type": "package_delta", "host": h, "preview": False,
         "actual": [{"name": "curl", "old": "8.5.0-2", "new": "8.5.0-3"}], "planned": None},
        {"type": "maintenance", "host": h, "reboot_required": False})],
    "restart-kontrolowany.yml": [{"type": "maintenance", "host": h, "reboot_required": False,
                                  "reboot_required_before": True, "rebooted": True, "reboot_seconds": 25,
                                  "services_checked": ["nginx.service", "ssh.service"], "failed_before": [],
                                  "failed_after": []} for h in HOSTS],
}
LEGACY_SHOWN = {"aktualizacje-instalacja.yml": "curl", "restart-kontrolowany.yml": "nginx.service"}


def coverage_gaps():
    """Registered checks that no test in this module or fixture renders. Empty when complete."""
    fixed = {n for n, c in registry.CHECKS.items() if c.adapter != "operations"}
    return fixed - fixture_checks() - set(LEGACY_EVENTS)


def render(names, tmp):
    """Publish one synthetic report per check and return the app client and the cases."""
    source, out = Path(tmp) / "src", Path(tmp) / "published"
    source.mkdir()
    out.mkdir(mode=0o750)
    os.chmod(out, 0o750)
    cases = {}
    for n, name in enumerate(names):
        report_id = f"20261216T07{n // 60 % 60:02d}{n % 60:02d}-{n:012x}"
        report, metrics = report_for(name, report_id)
        path = source / f"{report_id}.json"
        path.write_text(json.dumps(report))
        cases[name] = (report_id, metrics, publish.publish_file(path, out), out / path.name)
    store = ReportStore(out, os.getuid(), os.stat(out).st_gid, strict=False)
    return TestClient(create_app(FixturePages.config_for(out), Signed(), store), follow_redirects=False), cases


def assert_rendered(test, client, name, case):
    report_id, metrics, outcome, published = case
    test.assertEqual(outcome, "published")
    stored = json.loads(published.read_text())["runs"][0]["events"]
    test.assertEqual(sum(1 for e in stored if e.get("type") == "operations"), len(HOSTS))
    response = client.get("/reports/" + report_id)
    test.assertEqual(response.status_code, 200)
    page, body = response.text, text(response.text)
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    test.assertIn(f'id="check-{slug}"', page)
    test.assertNotIn("did not match the registered contract", body)
    # Every field is shown: by its value, or (bool, enum, time, combined columns) by its label.
    for key, value in metrics.items():
        shown = str(value[0] if isinstance(value, list) else value)
        label = registry.field_spec(name, key)["label"]
        test.assertTrue(shown in body or label in body, f"{key}: neither {shown!r} nor {label!r}")
    check = registry.CHECKS[name]
    if check.display is not None:
        test.assertIn(check.display.title, body)
        for chart in check.display.charts:
            test.assertIn(chart.question, body)


class EveryCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.client, cls.cases = render(operations(), cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_the_audit_covers_every_registered_check(self):
        self.assertTrue(self.cases)
        self.assertEqual(set(self.cases), set(operations()))
        self.assertEqual(coverage_gaps(), set())

    def test_every_value_follows_its_contract(self):
        for name in operations():
            version, metrics = metrics_for(name)
            with self.subTest(name):
                event = {"type": "operations", "host": HOSTS[0], "status": "OK", "metrics": metrics}
                self.assertTrue(registry.validate_operation(name, event, version))

    def test_every_check_is_published_whole_and_rendered_under_its_labels(self):
        for name, case in self.cases.items():
            with self.subTest(name):
                assert_rendered(self, self.client, name, case)


ADDED = "sakura-every-check-added.yml"


class AddedCheckTests(unittest.TestCase):
    """Regression: a new, correctly registered playbook is audited, and the count is never fixed."""

    def setUp(self):
        self.before = operations()
        registry.operation(ADDED[:-4], "health", counts=("Queue depth",), texts=("Role",),
                           percents=("Heap used percent",), flags=("Leader",),
                           patterns=((r"Volume " + registry.PATH + " percent", "percent"),),
                           required=("Queue depth", "Role"))
        self.addCleanup(registry._checks.pop, ADDED, None)  # noqa: SLF001

    def test_the_new_check_is_picked_up_and_rendered(self):
        self.assertEqual(operations(), sorted(self.before + [ADDED]))
        self.assertEqual(coverage_gaps(), set())
        with tempfile.TemporaryDirectory() as tmp:
            client, cases = render(operations(), tmp)
            self.assertEqual(set(cases), set(self.before) | {ADDED})
            for name, case in cases.items():
                with self.subTest(name):
                    assert_rendered(self, client, name, case)

    def test_the_registry_holds_it_only_while_registered(self):
        self.assertIn(ADDED, registry.CHECKS)
        self.doCleanups()
        self.assertNotIn(ADDED, registry.CHECKS)
        self.assertEqual(operations(), self.before)


class LegacyAdapterTests(unittest.TestCase):
    """The checks with fixed projections that no review fixture holds."""

    def test_every_listed_check_is_registered_with_a_fixed_projection(self):
        for name in LEGACY_EVENTS:
            with self.subTest(name):
                self.assertIn(name, registry.CHECKS)
                self.assertNotEqual(registry.CHECKS[name].adapter, "operations")

    def test_each_is_published_without_withholding_and_rendered(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, out = Path(tmp) / "src", Path(tmp) / "published"
            source.mkdir()
            out.mkdir(mode=0o750)
            os.chmod(out, 0o750)
            ids = {}
            for n, (name, events) in enumerate(sorted(LEGACY_EVENTS.items())):
                report_id = f"20261216T08000{n}-{n:012x}"
                r = {"title": "Legacy check", "target": "audit", "status": "OK",
                     "started": "2026-12-16T08:00:00+00:00", "finished": "2026-12-16T08:00:30+00:00",
                     "delivery": {"status": "Nie wysłano"},
                     "runs": [{"task": name, "playbook": name, "rc": 0, "expected_hosts": list(HOSTS), "note": "",
                               "events": events + [{"type": "stats", "hosts": {h: {"ok": 3} for h in HOSTS}}]}]}
                stamp(r, report_id)
                r["assessment"] = rules.assessment(r)
                path = source / f"{report_id}.json"
                path.write_text(json.dumps(r))
                self.assertEqual(publish.publish_file(path, out), "published")
                kinds = [e["type"] for e in json.loads((out / path.name).read_text())["runs"][0]["events"]]
                self.assertNotIn("withheld", kinds, name)
                ids[name] = report_id
            store = ReportStore(out, os.getuid(), os.stat(out).st_gid, strict=False)
            client = TestClient(create_app(FixturePages.config_for(out), Signed(), store), follow_redirects=False)
            for name, report_id in ids.items():
                with self.subTest(name):
                    response = client.get("/reports/" + report_id)
                    self.assertEqual(response.status_code, 200)
                    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
                    self.assertIn(f'id="check-{slug}"', response.text)
                    self.assertNotIn("did not match the registered contract", text(response.text))
                    if name in LEGACY_SHOWN:
                        self.assertIn(LEGACY_SHOWN[name], text(response.text))


if __name__ == "__main__":
    unittest.main()
