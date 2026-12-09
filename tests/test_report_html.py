import unittest

from sakura_report_html import local_time, duration, report_html, disk_cell


def sample():
    return {"title": "Raport dzienny", "status": "OSTRZEŻENIE",
            "started": "2026-12-09T13:20:59+00:00",
            "finished": "2026-12-09T13:21:46+00:00",
            "runs": [
                {"task": "health", "rc": 0, "events": [
                    {"type": "health", "host": "demo", "root": 78, "warning": True},
                    {"type": "service", "host": "demo", "status": "ssh: active"},
                    {"type": "stats", "hosts": {"demo": {"ok": 4, "failures": 0,
                                                        "unreachable": 0, "ignored": 0}}}]},
                {"task": "audit", "rc": 0, "events": [
                    {"type": "audit", "host": "demo", "kandydaci": 4, "ubuntu_security": 0,
                     "symulacja_upgrade": 3, "hold": 2, "held_candidates": 1, "restart": False},
                    {"type": "stats", "hosts": {"demo": {"ok": 4, "failures": 0,
                                                        "unreachable": 0, "ignored": 0}}}]}]}


class ReportTests(unittest.TestCase):
    def test_timezone_and_duration(self):
        self.assertEqual(local_time("2026-12-09T13:21:46+00:00"), "09.12.2026 14:21:46 CET")
        self.assertEqual(local_time("2026-07-09T13:21:46+00:00"), "09.07.2026 15:21:46 CEST")
        self.assertEqual(duration(sample()), "47 s")

    def test_html_structure(self):
        result = report_html(sample())
        for value in ("<table", "Wymaga uwagi", "78%", "Aktualizacje systemowe",
                      "HOLD wśród kandydatów: 1", "14:21:46 CET", "47 s", "ssh: active"):
            self.assertIn(value, result)
        self.assertNotIn("<pre", result)
        self.assertNotIn("Brak pełnych danych", result)

    def test_disk_meters_without_background(self):
        for value, filled in ((0, 0), (1, 1), (23, 2), (65, 7), (68, 7),
                              (78, 8), (99, 9), (100, 10)):
            with self.subTest(value=value):
                result = disk_cell({"root": value, "warning": value > 75})
                self.assertIn(f"{value}%", result)
                self.assertIn("■" * filled + "□" * (10 - filled), result)
                self.assertNotIn("bgcolor", result)
                self.assertNotIn("background", result)
        self.assertIn("ostrzeżenie", disk_cell({"root": 78, "warning": True}))
        for invalid in (None, {}, {"root": -1}, {"root": 101}, {"root": True}):
            self.assertEqual(disk_cell(invalid), "Brak danych")

    def test_historical_report(self):
        report = sample()
        del report["runs"][1]["events"][0]["held_candidates"]
        result = report_html(report)
        self.assertIn("HOLD wśród kandydatów: Brak danych", result)
        self.assertIn("Brak pełnych danych", result)

    def test_unavailable_host_and_partial_run(self):
        report = sample()
        report["status"] = "BŁĄD"
        report["runs"][1]["events"].append({"type": "unreachable", "host": "offline"})
        result = report_html(report)
        self.assertIn("Raport może być niepełny", result)
        self.assertIn("offline", result)
        self.assertIn("Brak pełnych danych", result)
        self.assertIn("Brak pomiaru".lower(), result.lower())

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
        self.assertIn("Brak podsumowania", result)
        self.assertIn("Brak pełnych danych", result)
        self.assertIn("Brak pomiarów", result)


if __name__ == "__main__":
    unittest.main()
