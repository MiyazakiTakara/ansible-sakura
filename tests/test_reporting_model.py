import copy
import unittest

from sakura_report_model import stamp
from sakura_report_html import collect, row_issues, report_html
from sakura_console import render, run_status


def execution(task, host, status, metrics=None):
    return {"task": task, "rc": 0, "expected_hosts": [host], "events": [
        {"type": "operations", "host": host, "status": status, "metrics": metrics or {}},
        {"type": "stats", "hosts": {host: {"ok": 2}}}]}


def report(*runs):
    return {"title": "Composite", "started": "2026-12-11T07:00:00+00:00",
            "finished": "2026-12-11T07:00:05+00:00", "runs": list(runs),
            "status": run_status(runs), "delivery": {"status": "Nie wysłano"}}


class ReportingModelTests(unittest.TestCase):
    def test_additive_identity_and_legacy_renderers(self):
        old = report(execution("oom-audyt.yml", "node", "OK", {"Victims": 0}))
        new = copy.deepcopy(old)
        stamp(new, "20261211T070005-0123456789ab")
        self.assertEqual(new["schema_version"], 2)
        self.assertEqual(new["report_id"], "20261211T070005-0123456789ab")
        self.assertEqual(new["runs"][0]["run_id"], "run-0001")
        self.assertEqual(new["runs"][0]["events"], old["runs"][0]["events"])
        self.assertEqual(report_html(old), report_html(new))
        self.assertEqual(render(old), render(new))
        with self.assertRaises(ValueError):
            stamp(new, new["report_id"])

    def test_error_cannot_be_overwritten_by_later_success(self):
        r = report(execution("journal-audyt.yml", "node", "ERROR", {"Error records": 12}),
                   execution("oom-audyt.yml", "node", "OK", {"Victims": 0}))
        hosts, tasks = collect(r)
        self.assertEqual(r["status"], "BŁĄD")
        self.assertEqual(row_issues(hosts["node"], tasks)[0], 0)
        self.assertEqual(len(hosts["node"]["operation_runs"]), 2)
        for result in (render(r), report_html(r)):
            self.assertIn("Error records", result)
            self.assertIn("Victims", result)

    def test_different_explicit_scopes(self):
        r = report(execution("oom-audyt.yml", "a", "OK"),
                   execution("journal-audyt.yml", "b", "OK"))
        hosts, tasks = collect(r)
        self.assertEqual(r["status"], "OK")
        self.assertEqual([row_issues(row, tasks)[0] for row in hosts.values()], [2, 2])

    def test_duplicate_and_missing_measurements_are_failures(self):
        run = execution("oom-audyt.yml", "a", "OK")
        run["events"].insert(1, copy.deepcopy(run["events"][0]))
        self.assertEqual(run_status([run]), "BŁĄD")
        r = report(run)
        self.assertIn("ambiguous", render(r))
        run["events"] = run["events"][-1:]
        self.assertEqual(run_status([run]), "BŁĄD")
        self.assertIn("not recorded", render(report(run)))

    def test_repeated_check_identity_is_not_task_name(self):
        r = report(execution("oom-audyt.yml", "a", "WARNING"),
                   execution("oom-audyt.yml", "a", "OK"))
        stamp(r, "20261211T070005-0123456789ab")
        hosts, tasks = collect(r)
        self.assertEqual(r["status"], "OSTRZEŻENIE")
        self.assertEqual([e["run_id"] for e in hosts["a"]["operation_runs"]],
                         ["run-0001", "run-0002"])
        self.assertEqual(row_issues(hosts["a"], tasks)[0], 1)

    def test_explicit_scope_mismatch_cannot_pass(self):
        run = execution("oom-audyt.yml", "a", "OK")
        run["expected_hosts"] = ["a", "b"]
        self.assertEqual(run_status([run]), "BŁĄD")
        r = report(run)
        hosts, tasks = collect(r)
        self.assertIn("b", hosts)
        self.assertEqual(row_issues(hosts["b"], tasks)[0], 0)
