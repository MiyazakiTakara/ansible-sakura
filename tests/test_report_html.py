import copy
import re
import unittest
from html.parser import HTMLParser

from sakura_report_html import local_time, duration, report_html, disk_cell, audit_warning


def sample():
    return {"title": "Raport dzienny", "status": "OSTRZEŻENIE",
            "started": "2026-12-09T13:20:59+00:00",
            "finished": "2026-12-09T13:21:46+00:00",
            "runs": [
                {"task": "health", "rc": 0, "events": [
                    {"type": "health", "host": "demo", "root": 78, "warning": True},
                    {"type": "service", "host": "demo", "status": "ssh: active"},
                    {"type": "service", "host": "demo", "status": "cron: active"},
                    {"type": "service", "host": "demo", "status": "systemd-journald: active"},
                    {"type": "stats", "hosts": {"demo": {"ok": 4, "failures": 0,
                                                        "unreachable": 0, "ignored": 0}}}]},
                {"task": "audit", "rc": 0, "events": [
                    {"type": "audit", "host": "demo", "kandydaci": 4, "ubuntu_security": 0,
                     "symulacja_upgrade": 3, "hold": 2, "held_candidates": 1, "restart": False},
                    {"type": "stats", "hosts": {"demo": {"ok": 4, "failures": 0,
                                                        "unreachable": 0, "ignored": 0}}}]}]}


class FleetParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_row = False
        self.rows = []
        self.buffer = []

    def handle_starttag(self, tag, attrs):
        if tag == "th" and dict(attrs).get("scope") == "row":
            self.in_row = True
            self.buffer = []

    def handle_data(self, data):
        if self.in_row:
            self.buffer.append(data)

    def handle_endtag(self, tag):
        if tag == "th" and self.in_row:
            self.rows.append(" ".join(self.buffer))
            self.in_row = False


class ReportTests(unittest.TestCase):
    def test_timezone_and_duration(self):
        self.assertEqual(local_time("2026-12-09T13:21:46+00:00"), "09.12.2026 14:21:46 CET")
        self.assertEqual(local_time("2026-07-09T13:21:46+00:00"), "09.07.2026 15:21:46 CEST")
        self.assertEqual(duration(sample()), "47 s")

    def test_html_structure(self):
        result = report_html(sample())
        for value in ('id="fleet"', "78%", "3/3", "3/4",
                      "14:21:46 CET", "47 s", "Report history"):
            self.assertIn(value, result)
        self.assertNotIn("<pre", result)
        self.assertNotIn("ssh: active", result)
        self.assertNotIn("Wyniki wykonania", result)
        self.assertNotIn("OK: 4", result)

    def test_disk_meters_without_background(self):
        for value, filled in ((0, 0), (1, 1), (23, 2), (65, 7), (68, 7),
                              (78, 8), (99, 9), (100, 10)):
            with self.subTest(value=value):
                result = disk_cell({"root": value, "warning": value > 75})
                self.assertIn(f"{value}%", result)
                self.assertIn("■" * filled + "□" * (10 - filled), result)
                self.assertNotIn("bgcolor", result)
                self.assertNotIn("background", result)
        self.assertIn("78% !", disk_cell({"root": 78, "warning": True}))
        for invalid in (None, {}, {"root": -1}, {"root": 101}, {"root": True}):
            self.assertEqual(disk_cell(invalid), "No data")

    def test_separate_columns(self):
        result = report_html(sample())
        self.assertIn(">Security</th>", result)
        self.assertIn(">HOLD</th>", result)
        self.assertNotIn("· S0 · H1", result)

    def test_held_candidates_policy(self):
        held = {"kandydaci": 6, "held_candidates": 6, "ubuntu_security": 0,
                "symulacja_upgrade": 0, "restart": False}
        self.assertFalse(audit_warning(held))
        self.assertTrue(audit_warning(dict(held, held_candidates=None)))
        self.assertTrue(audit_warning(dict(held, held_candidates=5)))
        self.assertTrue(audit_warning(dict(held, ubuntu_security=1)))
        self.assertTrue(audit_warning(dict(held, restart=True)))
        self.assertTrue(audit_warning(dict(held, symulacja_upgrade=1)))

    def test_historical_report(self):
        report = sample()
        del report["runs"][1]["events"][0]["held_candidates"]
        result = report_html(report)
        self.assertIn("3/4", result)
        self.assertIn("Held candidates: ?", result)

    def test_unavailable_host_and_partial_run(self):
        report = sample()
        report["status"] = "BŁĄD"
        report["runs"][1]["events"].append({"type": "unreachable", "host": "offline"})
        result = report_html(report)
        self.assertIn("Report may be incomplete", result)
        self.assertIn("offline", result)
        self.assertIn("Held candidates: ?", result)
        self.assertIn("missing measurement", result)
        parser = FleetParser()
        parser.feed(result)
        self.assertEqual(len(parser.rows), 2)
        self.assertIn("offline", parser.rows[0])

    def test_escape_untrusted_text(self):
        report = sample()
        report["title"] = "<script>alert(1)</script>"
        report["runs"][0]["events"][0]["host"] = '<img src=x onerror=alert(1)>'
        result = report_html(report)
        self.assertNotIn("<script>", result)
        self.assertNotIn("<img", result)
        self.assertIn("&lt;script&gt;", result)
        self.assertIn("&lt;img", result)

    def test_empty_failure(self):
        report = sample()
        report["status"] = "BŁĄD"
        report["runs"] = [{"task": "audit", "rc": 1, "events": []}]
        result = report_html(report)
        self.assertIn("No execution summary", result)
        self.assertIn("Held candidates: ?", result)
        self.assertIn("No measurements", result)

    def test_only_abnormal_service_details(self):
        report = sample()
        report["runs"][0]["events"][2]["status"] = "cron: failed"
        result = report_html(report)
        self.assertIn("2/3", result)
        self.assertIn("cron: failed", result)
        self.assertNotIn("ssh: active", result)

    def test_sixty_hosts_one_row_each(self):
        report = sample()
        for run in report["runs"]:
            original = run["events"][:-1]
            stats = run["events"][-1]["hosts"]["demo"]
            run["events"] = []
            for i in range(60):
                host = f"host-{i:02d}"
                for event in original:
                    row = copy.deepcopy(event)
                    row["host"] = host
                    if row["type"] == "health":
                        row.update(root=78 if i == 59 else 30, warning=i == 59)
                    if row["type"] == "audit":
                        row.update(kandydaci=0, symulacja_upgrade=0, ubuntu_security=0, held_candidates=0)
                    run["events"].append(row)
            run["events"].append({"type": "stats", "hosts": {
                f"host-{i:02d}": dict(stats) for i in range(60)}})
        result = report_html(report)
        parser = FleetParser()
        parser.feed(result)
        self.assertEqual(len(parser.rows), 60)
        self.assertEqual(len(set(parser.rows)), 60)
        self.assertIn("host-59", parser.rows[0])
        self.assertEqual(len(re.findall(r"host-\d{2}", result)), 60)
        self.assertLess(len(result.encode("utf-8")), 90000)
        self.assertIn("Hosts reported: 60", result)

    def test_audit_only(self):
        report = sample()
        report["runs"] = report["runs"][1:]
        result = report_html(report)
        self.assertNotIn('>Disk /</th>', result)
        self.assertNotIn('>Services</th>', result)
        self.assertIn(">3/4</td>", result)
        self.assertIn(">Security</th>", result)
        self.assertIn(">HOLD</th>", result)


if __name__ == "__main__":
    unittest.main()
