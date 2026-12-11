import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sakura_report_rules import assessment
from sakura_console import Store, render
from sakura_report_html import report_html
from sakura_report_model import stamp


def run(task, status="OK", metrics=None, host="node", rc=0):
    return {"task": task, "rc": rc, "expected_hosts": [host], "events": [
        {"type": "operations", "host": host, "status": status, "metrics": metrics or {}},
        {"type": "stats", "hosts": {host: {"ok": 2}}}]}


def report(*runs, status="OK"):
    return {"title": "Synthetic", "started": "2026-12-11T07:00:00+00:00",
            "finished": "2026-12-11T07:00:05+00:00", "runs": list(runs),
            "status": status, "delivery": {"status": "Nie wysłano"}}


class RulesTests(unittest.TestCase):
    def test_thresholds_are_advisory_and_deterministic(self):
        metrics = {"CPU busy percent": 99, "Memory total MiB": 4096,
                   "Memory used percent": 85, "Swap total MiB": 0,
                   "Swap used MiB": 0, "Uptime seconds": 100,
                   "Disk percent /": 90, "Inode percent /": 74}
        r = report(run("diagnostyka-rozszerzona.yml", metrics=metrics))
        old = copy.deepcopy(r)
        a = assessment(r)
        self.assertEqual(a, assessment(r))
        self.assertEqual(r, old)
        self.assertEqual(a["severity_counts"]["high"], 1)
        self.assertEqual(a["severity_counts"]["medium"], 1)
        self.assertEqual({x["rule_id"] for x in a["findings"]}, {"disk.capacity", "memory.pressure"})
        self.assertEqual(a["checks"][0]["measurement_status"], "OK")

    def test_missing_unknown_and_na_are_distinct(self):
        na = run("oom-audyt.yml", "NA")
        unknown = run("oom-audyt.yml", "UNKNOWN")
        missing = run("oom-audyt.yml")
        missing["events"] = missing["events"][1:]
        a = assessment(report(na, unknown, missing))
        self.assertEqual([x["measurement_status"] for x in a["checks"]], ["NA", "UNKNOWN", "UNKNOWN"])
        self.assertEqual({x["rule_id"] for x in a["findings"]},
                         {"measurement.incomplete", "measurement.missing_or_ambiguous"})

    def test_failed_scope_and_duplicate_are_not_healthy(self):
        r = run("oom-audyt.yml", metrics={"OOM kills last 24h": 0, "Victims": []}, rc=1)
        r["expected_hosts"].append("missing")
        r["events"].insert(1, copy.deepcopy(r["events"][0]))
        a = assessment(report(r, status="BŁĄD"))
        self.assertTrue(all(c["measurement_status"] == "UNKNOWN" for c in a["checks"]))
        self.assertIn("execution.incomplete", {x["rule_id"] for x in a["findings"]})
        self.assertIn("execution.host_failed", {x["rule_id"] for x in a["findings"]})

    def test_repeat_and_phase_keep_provenance(self):
        r = report(run("oom-audyt.yml", "WARNING", {"OOM kills last 24h": 1, "Victims": ["demo"]}),
                   run("oom-audyt.yml", metrics={"OOM kills last 24h": 0, "Victims": []}))
        r["application_checks"] = [{"host": "node", "playbook": "librenms-diagnostyka.yml",
            "phase": "Before", "status": "UNKNOWN", "metrics": {}, "note": "Untrusted detail"}]
        stamp(r, "20261211T070005-0123456789ab")
        a = assessment(r)
        self.assertEqual(a["findings"][0]["run_id"], "run-0001")
        self.assertEqual(a["findings"][0]["event_index"], 0)
        self.assertEqual(a["findings"][-1]["phase"], "Before")
        self.assertEqual(a["findings"][-1]["application_index"], 0)
        self.assertNotIn("Untrusted detail", str(a))

    def test_legacy_audit_held_only_is_info(self):
        r = {"task": "audit", "rc": 0, "events": [
            {"type": "audit", "host": "node", "kandydaci": 6, "held_candidates": 6,
             "ubuntu_security": 0, "symulacja_upgrade": 0, "restart": False},
            {"type": "stats", "hosts": {"node": {"ok": 2}}}]}
        a = assessment(report(r))
        self.assertEqual(a["checks"][0]["measurement_status"], "NOT_RECORDED")
        self.assertEqual(a["severity_counts"]["info"], 1)
        self.assertEqual(a["severity_counts"]["high"], 0)
        self.assertEqual(a["severity_counts"]["medium"], 0)

    def test_save_and_resend_keep_snapshot_and_existing_email(self):
        r = report(run("oom-audyt.yml", "WARNING", {"OOM kills last 24h": 1, "Victims": ["demo"]}),
                   status="OSTRZEŻENIE")
        old_html, old_text = report_html(r), render(r)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "inventory.ini").write_text("[linux]\n")
            store = Store(root)
            store.save_report(r, {"smtp_host": ""})
            path, = store.reports()
            saved = store.load_report(path)
            self.assertEqual(saved["assessment"]["rules_version"], 3)
            self.assertEqual(report_html(saved), old_html)
            self.assertEqual(render(saved), old_text)
            with patch("sakura_console.send_mail"), patch("sakura_report_rules.assessment", side_effect=AssertionError):
                store.resend(path)
            self.assertEqual(store.load_report(path)["assessment"], saved["assessment"])

    def test_invalid_operation_cannot_produce_specific_finding(self):
        r = report(run("oom-audyt.yml", metrics={"OOM kills last 24h": 999, "password": "syntheticSecret"}))
        a = assessment(r)
        self.assertEqual([x["rule_id"] for x in a["findings"]], ["measurement.invalid"])
        self.assertNotIn("syntheticSecret", str(a))

    def test_producer_warning_is_not_hidden_by_info_only(self):
        r = report(run("backup-weryfikacja.yml", "WARNING", {"Restore test": "Not performed"}))
        a = assessment(r)
        self.assertEqual({x["rule_id"] for x in a["findings"]},
                         {"backup.restore_unverified", "check.warning"})

    def test_zero_successful_tasks_is_execution_failure(self):
        r = run("oom-audyt.yml", metrics={"OOM kills last 24h": 0, "Victims": []})
        r["events"][-1]["hosts"]["node"]["ok"] = 0
        a = assessment(report(r, status="BŁĄD"))
        self.assertEqual(a["checks"][0]["execution"], "failed")
        self.assertIn("execution.host_failed", {x["rule_id"] for x in a["findings"]})

    def test_threshold_override_warning_kept(self):
        r = {"task": "health", "rc": 0, "events": [
            {"type": "health", "host": "node", "root": 70, "warning": True},
            *[{"type": "service", "host": "node", "status": unit + ": active"}
              for unit in ("ssh", "cron", "systemd-journald")],
            {"type": "stats", "hosts": {"node": {"ok": 4}}}]}
        a = assessment(report(r, status="OSTRZEŻENIE"))
        self.assertEqual([x["rule_id"] for x in a["findings"]], ["disk.producer_warning"])


    def test_base_service_coverage_requires_exact_distinct_expected_services(self):
        for services in (["ssh: active", "cron: active"],
                         ["ssh: active", "cron: active", "cron: active"],
                         ["ssh: active", "cron: active", "unrelated: active"],
                         ["ssh: active", "cron: active", "systemd-journald: "]):
            with self.subTest(services=services):
                r = {"task": "health", "rc": 0, "events": [
                    {"type": "health", "host": "node", "root": 30, "warning": False},
                    *[{"type": "service", "host": "node", "status": s} for s in services],
                    {"type": "stats", "hosts": {"node": {"ok": 4}}}]}
                a = assessment(report(r))
                self.assertEqual(a["checks"][0]["measurement_status"], "UNKNOWN")
                self.assertIn("measurement.services_incomplete", {x["rule_id"] for x in a["findings"]})

    def test_base_health_zero_success_is_not_complete(self):
        r = {"task": "health", "rc": 0, "events": [
            {"type": "health", "host": "node", "root": 30, "warning": False},
            *[{"type": "service", "host": "node", "status": s + ": active"}
              for s in ("sshd", "crond", "systemd-journald")],
            {"type": "stats", "hosts": {"node": {"ok": 0}}}]}
        a = assessment(report(r))
        self.assertEqual(a["checks"][0]["execution"], "failed")
