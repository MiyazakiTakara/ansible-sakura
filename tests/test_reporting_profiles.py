import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock

import sakura_report_profiles as profiles
import sakura_console as core
from sakura_report_html import collect, recap_value, report_html
from sakura_report_registry import OPERATIONS_READ_ONLY, OPERATIONS_CONTROLLED


def entry(check, host="a"):
    return {"check": check, "target": host, "expected_hosts": [host]}


def planned(name="health", entries=None, skipped=None, uncovered=None):
    entries = entries if entries is not None else [entry("oom-audyt.yml"), entry("journal-audyt.yml")]
    return {"id": name, "title": "Synthetic profile", "version": 1, "target": "linux",
            "expected_hosts": ["a"], "checks": list(dict.fromkeys(x["check"] for x in entries)),
            "entries": entries, "skipped": skipped or [], "uncovered_hosts": uncovered or [],
            "refreshes_apt_metadata": False}


def result(check, host="a", status="OK", rc=0):
    metrics = ({"OOM kills last 24h": 0, "Victims": []} if check == "oom-audyt.yml"
               else {"Error records last 24h": 0, "Units with errors": []})
    return {"task": check, "rc": rc, "events": [
        {"type": "operations", "host": host, "status": status, "metrics": metrics},
        {"type": "stats", "hosts": {host: {"ok": 2, "changed": 0, "failures": 0, "unreachable": 0}}}]}


class ProfilesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "inventory.ini").write_text("[linux]\n")
        self.store = core.Store(root)

    def test_definitions_do_not_authorize_mutations(self):
        for name in profiles.PROFILES:
            _, checks = profiles.validated_definition(name)
            self.assertFalse(set(checks) & OPERATIONS_CONTROLLED)
            self.assertTrue(set(checks) <= OPERATIONS_READ_ONLY |
                            {"diagnostyka.yml", "aktualizacje-audyt-szczegolowy.yml"})
        self.assertNotIn(profiles.UPDATES[0], profiles.PROFILES["comprehensive"][1])
        with self.assertRaises(ValueError):
            profiles.validated_definition("../custom")

    def test_plan_mixed_application_scopes(self):
        configured = {name: set() for name in profiles.APPLICATIONS}
        configured["nginx-diagnostyka.yml"] = {"a", "b"}
        configured["glpi-diagnostyka.yml"] = {"a"}
        with patch("sakura_cli.target_hosts", return_value={"a", "b"}), \
             patch("sakura_cli.group_hosts", return_value={"a", "b"}), \
             patch("sakura_cli.configured_checks", return_value=configured):
            p = profiles.plan(self.store, "applications", "linux")
        self.assertIn({"check": "nginx-diagnostyka.yml", "target": "linux",
                       "expected_hosts": ["a", "b"]}, p["entries"])
        self.assertIn(entry("glpi-diagnostyka.yml"), p["entries"])
        self.assertEqual(len(p["entries"]), 2)
        self.assertIn({"check": "glpi-diagnostyka.yml", "host": "b",
                       "reason": "not_configured"}, p["skipped"])
        self.assertEqual(p["uncovered_hosts"], [])

    def test_updates_skip_non_ubuntu_and_reject_non_linux(self):
        with patch("sakura_cli.target_hosts", return_value={"a", "b"}), \
             patch("sakura_cli.group_hosts", side_effect=lambda store, group: {"a", "b"} if group == "linux" else {"a"}):
            p = profiles.plan(self.store, "updates", "linux")
        self.assertEqual(p["entries"], [entry(profiles.UPDATES[0])])
        self.assertEqual(p["uncovered_hosts"], ["b"])
        self.assertTrue(p["refreshes_apt_metadata"])
        with patch("sakura_cli.target_hosts", return_value={"a", "b"}), \
             patch("sakura_cli.group_hosts", return_value={"a"}):
            with self.assertRaises(ValueError):
                profiles.plan(self.store, "health", "linux")

    def execute(self, p, responses, **kwargs):
        with patch("sakura_report_profiles.plan", return_value=p), \
             patch("sakura_cli.target_hosts", return_value={"a"}), \
             patch("sakura_cli.group_hosts", return_value={"a"}), \
             patch("sakura_playbooks.manual_scope", return_value={"a"}), \
             patch.object(self.store, "run_one", side_effect=responses) as runner:
            r = profiles.execute(self.store, p["id"], "linux", **kwargs)
            return r, runner.call_count

    def test_composite_saved_once_and_preserves_partial_failure(self):
        p = planned()
        r, count = self.execute(p, [result("oom-audyt.yml", status="ERROR"),
                                    result("journal-audyt.yml")])
        self.assertEqual(count, 2)
        self.assertEqual(r["status"], "BŁĄD")
        self.assertEqual(len(self.store.reports()), 1)
        self.assertEqual(r["delivery"]["status"], "Nie wysłano")
        self.assertEqual(len(r["assessment"]["checks"]), 2)
        self.assertIn("OOM kills last 24h", core.render(r))
        self.assertIn("Error records last 24h", core.render(r))
        self.assertNotIn("OOM kills last 24h", report_html(r))
        self.assertIn("Skipped host/check pairs", report_html(r))
        self.assertNotIn("OOM kills last 24h", core.render(r, compact=True))

    def test_timeout_marks_remaining_not_run(self):
        r, count = self.execute(planned(), [result("oom-audyt.yml", rc=124)])
        self.assertEqual(count, 1)
        self.assertTrue(r["runs"][1]["not_run"])
        self.assertEqual(r["assessment"]["checks"][-1]["execution"], "not_run")
        self.assertEqual(r["status"], "BŁĄD")

    def test_scope_change_prevents_remote_execution(self):
        p = planned()
        with patch("sakura_report_profiles.plan", return_value=p), \
             patch("sakura_cli.target_hosts", return_value={"a", "unexpected"}), \
             patch.object(self.store, "run_one") as runner:
            r = profiles.execute(self.store, "health", "linux")
        runner.assert_not_called()
        self.assertTrue(all(x["not_run"] for x in r["runs"]))
        self.assertEqual(r["status"], "BŁĄD")

    def test_reviewed_plan_revalidation(self):
        p = planned()
        with patch("sakura_report_profiles.plan", return_value=p), \
             patch.object(self.store, "run_one") as runner:
            with self.assertRaises(ValueError):
                profiles.execute(self.store, "health", "linux", confirmed_plan=dict(p, version=999))
        runner.assert_not_called()
        self.assertEqual(self.store.reports(), [])

    def test_unexpected_host_evidence_filtered_and_stops(self):
        r = result("oom-audyt.yml")
        r["events"] += [{"type": "operations", "host": "outside", "status": "OK",
                         "metrics": {"Victims": ["outside-data"]}}]
        r["events"][1]["hosts"]["outside"] = {"ok": 2}
        report, count = self.execute(planned(), [r])
        self.assertEqual(count, 1)
        self.assertNotIn("outside-data", str(report))
        self.assertNotIn("'outside'", str(report))
        self.assertEqual(report["status"], "BŁĄD")
        self.assertTrue(report["runs"][1]["not_run"])

    def test_no_applicable_checks_is_not_success(self):
        p = planned("applications", [], [{"check": "glpi-diagnostyka.yml",
                     "host": "a", "reason": "not_configured"}], ["a"])
        r, count = self.execute(p, [])
        self.assertEqual(count, 0)
        self.assertEqual(r["status"], "BŁĄD")
        self.assertEqual(r["assessment"]["checks"][0]["measurement_status"], "NOT_CONFIGURED")
        self.assertIn("No applicable checks: a", core.render(r))
        self.assertIn("No applicable profile checks", report_html(r))

    def test_recap_for_explicit_different_scopes(self):
        runs = [dict(result("oom-audyt.yml", "a"), expected_hosts=["a"]),
                dict(result("journal-audyt.yml", "b"), expected_hosts=["b"])]
        hosts, tasks = collect({"runs": runs})
        self.assertEqual(recap_value(hosts["a"], tasks, "ok"), "2")
        self.assertEqual(recap_value(hosts["b"], tasks, "ok"), "2")

    def test_profile_na_is_not_an_alarm_but_unknown_is(self):
        p = planned()
        r, _ = self.execute(p, [result("oom-audyt.yml", status="NA"),
                                 result("journal-audyt.yml")])
        self.assertEqual(r["status"], "OK")
        self.assertEqual(r["assessment"]["checks"][0]["measurement_status"], "NA")
        r, _ = self.execute(p, [result("oom-audyt.yml", status="UNKNOWN"),
                                 result("journal-audyt.yml")])
        self.assertEqual(r["status"], "OSTRZEŻENIE")

    def test_optional_mail_once_with_lock_held(self):
        p = planned()
        cfg = {**core.DEFAULTS, "smtp_host": "mail.example.invalid"}
        def send(*args, **kwargs):
            with self.assertRaises(ValueError):
                with self.store.lock():
                    self.fail("Lock released during delivery")
        with patch.object(self.store, "config", return_value=cfg), \
             patch("sakura_console.send_mail", side_effect=send) as mail:
            r, count = self.execute(p, [result("oom-audyt.yml"), result("journal-audyt.yml")],
                                    notify=True)
        self.assertEqual(count, 2)
        mail.assert_called_once()
        self.assertEqual(r["delivery"]["status"], "Wysłano")
        self.assertEqual(len(self.store.reports()), 1)
