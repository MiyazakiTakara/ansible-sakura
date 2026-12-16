"""Stage 12 audit: every registered check renders, not only those the review fixtures happen to hold.

The 39 review and scale fixtures cover 25 of the registered checks. For each registered check
with the operations adapter, this builds a synthetic run whose values follow the check's current
contract (fixed fields and one key per pattern), assesses it with the real rules, publishes it
with the real publication code and renders it through the real app. Every value must be
published (none withheld), every field must appear under its registered label, and the page
must hold the check's section and the chart data the declaration asks for. Checks with a legacy
adapter (fixed projections) are covered by the fixtures and the legacy tests.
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
from tests_web.test_web import Signed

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


OPERATIONS = sorted(n for n, c in registry.CHECKS.items() if c.adapter == "operations")


class EveryCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        source, out = Path(cls.tmp.name) / "src", Path(cls.tmp.name) / "published"
        source.mkdir()
        out.mkdir(mode=0o750)
        os.chmod(out, 0o750)
        cls.cases = {}
        for n, name in enumerate(OPERATIONS):
            report_id = f"20261216T070{n // 10}{n % 10}0-{n:012x}"
            report, metrics = report_for(name, report_id)
            path = source / f"{report_id}.json"
            path.write_text(json.dumps(report))
            cls.cases[name] = (report_id, metrics, publish.publish_file(path, out), out / path.name)
        store = ReportStore(out, os.getuid(), os.stat(out).st_gid, strict=False)
        cls.client = TestClient(create_app(FixturePages.config_for(out), Signed(), store), follow_redirects=False)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_the_audit_covers_every_registered_check(self):
        self.assertEqual(len(registry.CHECKS), 43)
        self.assertEqual(len(OPERATIONS), 35)

    def test_every_value_follows_its_contract(self):
        for name in OPERATIONS:
            version, metrics = metrics_for(name)
            with self.subTest(name):
                event = {"type": "operations", "host": HOSTS[0], "status": "OK", "metrics": metrics}
                self.assertTrue(registry.validate_operation(name, event, version))

    def test_every_check_is_published_whole_and_rendered_under_its_labels(self):
        for name, (report_id, metrics, outcome, published) in self.cases.items():
            with self.subTest(name):
                self.assertEqual(outcome, "published")
                document = json.loads(published.read_text())
                stored = document["runs"][0]["events"]
                self.assertEqual(sum(1 for e in stored if e.get("type") == "operations"), len(HOSTS))
                response = self.client.get("/reports/" + report_id)
                self.assertEqual(response.status_code, 200)
                page, body = response.text, text(response.text)
                slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
                self.assertIn(f'id="check-{slug}"', page)
                self.assertNotIn("did not match the registered contract", body)
                # Every field is shown: by its value, or (bool, enum, time, combined columns) by its label.
                for key, value in metrics.items():
                    shown = str(value[0] if isinstance(value, list) else value)
                    label = registry.field_spec(name, key)["label"]
                    self.assertTrue(shown in body or label in body, f"{key}: neither {shown!r} nor {label!r}")
                check = registry.CHECKS[name]
                if check.display is not None:
                    self.assertIn(check.display.title, body)
                    for chart in check.display.charts:
                        self.assertIn(chart.question, body)


if __name__ == "__main__":
    unittest.main()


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


class LegacyAdapterTests(unittest.TestCase):
    """The checks with fixed projections that no review fixture holds."""

    def test_the_four_are_the_legacy_checks_missing_from_the_fixtures(self):
        self.assertEqual({n for n, c in registry.CHECKS.items() if c.adapter != "operations"} - {
            "diagnostyka.yml", "aktualizacje-audyt-szczegolowy.yml", "aktualizacje-pakiety.yml",
            "aktualizacje-security-kontrolowane.yml"}, set(LEGACY_EVENTS))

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
