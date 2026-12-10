import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import sakura_console as core
from sakura_report_html import collect, report_html
from sakura_report_tui import host_detail


FULL = "aktualizacje-instalacja.yml"
REBOOT = "restart-kontrolowany.yml"
INCLUDE = core.REPO / "playbooks/tasks/package-state.yml"


class MaintenanceTests(unittest.TestCase):
    def report(self, filename, events):
        run = {"task": filename, "rc": 0, "events": [*events,
               {"type": "stats", "hosts": {"node-a": {
                   "ok": 4, "changed": 1, "failures": 0, "unreachable": 0}}}]}
        return {"title": filename, "target": "node-a",
                "started": "2026-12-10T11:00:00+00:00",
                "finished": "2026-12-10T11:00:10+00:00",
                "status": core.run_status([run]), "runs": [run]}

    def delta(self, preview=True, actual=None, planned=None):
        return {"type": "package_delta", "host": "node-a", "preview": preview,
                "actual": [] if actual is None else actual, "planned": planned}

    def summary(self, required=False, **fields):
        return {"type": "maintenance", "host": "node-a",
                "reboot_required": required, **fields}

    def test_preview_plan_is_not_installed_packages(self):
        plan = [{"name": "curl", "old": "1.0", "new": "1.1"}]
        report = self.report(FULL, [self.delta(planned=plan), self.summary()])
        self.assertEqual(report["status"], "OK")
        hosts, tasks = collect(report)
        for text in (core.render(report), report_html(report), host_detail("node-a", hosts["node-a"], tasks)):
            self.assertIn("Planned package changes: 1", text)
            self.assertIn("Observed package changes during run: 0", text)
            self.assertIn("curl: 1.0", text)
            self.assertIn("1.1", text)
            self.assertIn("Reboot required at end: No", text)

    def test_missing_measurements_and_unexpected_preview_changes(self):
        actual = [{"name": "curl", "old": "1.0", "new": "1.1"}]
        self.assertEqual(self.report(FULL, [self.summary()])["status"], "BŁĄD")
        self.assertEqual(self.report(FULL, [self.delta()])["status"], "BŁĄD")
        self.assertEqual(self.report(FULL, [self.delta(actual=actual), self.summary()])["status"], "BŁĄD")
        report = self.report(FULL, [self.delta(), self.summary()])
        self.assertIn("Planned package changes: not available", core.render(report))

    def test_reboot_and_service_measurements(self):
        report = self.report(REBOOT, [self.summary(
            reboot_required_before=True, rebooted=True, reboot_seconds=25,
            services_checked=["nginx.service", "ssh.service"],
            failed_before=["old.service"], failed_after=["old.service"])])
        self.assertEqual(report["status"], "OK")
        html = report_html(report)
        for text in ("Reboot performed: Yes", "Reboot duration: 25 s",
                     "Services verified active: 2", "nginx.service",
                     "Failed services before: 1", "Failed services after: 1"):
            self.assertIn(text, html)
        self.assertEqual(self.report(REBOOT, [self.summary(True, rebooted=False)])["status"], "OSTRZEŻENIE")
        self.assertIn("not recorded", core.render(self.report(REBOOT, [])))

    @unittest.skipUnless(shutil.which("ansible-playbook"), "Ansible not installed")
    def test_package_comparison_script(self):
        import yaml
        script = yaml.safe_load(INCLUDE.read_text())[2]["ansible.builtin.command"]["argv"][2]
        before = "curl\tinstalled\t1:1.0-1\nold:amd64\tinstalled\t2\n"
        after = "curl\tinstalled\t1:1.1-1\nnew\tinstalled\t3\n"
        result = subprocess.run([sys.executable, "-c", script], input=json.dumps({
            "before": before, "after": after,
            "plan": ["Inst curl [1:1.0-1] (1:1.1-1 Ubuntu:24.04 [amd64])",
                     "Inst new (3 Ubuntu:24.04 [amd64])"],
            "changed": True}), text=True, capture_output=True, check=True)
        data = json.loads(result.stdout)
        self.assertEqual(data["actual"], [
            {"name": "curl", "old": "1:1.0-1", "new": "1:1.1-1"},
            {"name": "new", "old": None, "new": "3"},
            {"name": "old:amd64", "old": "2", "new": None}])
        self.assertEqual(data["planned"], data["actual"][:2])

    @unittest.skipUnless(shutil.which("ansible-playbook") and shutil.which("dpkg-query"), "Ansible/dpkg not installed")
    def test_read_only_include_and_callback_in_check_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ansible.cfg").write_text("[defaults]\n")
            play = root / "test.yml"
            play.write_text(
                "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
                "  tasks:\n"
                "    - ansible.builtin.include_tasks: " + json.dumps(str(INCLUDE)) + "\n"
                "      vars:\n        sakura_snapshot_phase: before\n"
                "    - ansible.builtin.include_tasks: " + json.dumps(str(INCLUDE)) + "\n"
                "      vars:\n        sakura_snapshot_phase: after\n        sakura_preview: true\n"
                "        sakura_apt_preview: ['Inst curl [1.0] (1.1 Ubuntu [amd64])']\n"
                "        sakura_apt_changed: true\n"
                "    - name: Podsumowanie\n      ansible.builtin.debug:\n        msg:\n"
                "          Symulacja: true\n          Wymagany_restart: false\n")
            events = root / "events.jsonl"
            env = dict(os.environ, ANSIBLE_CONFIG=str(root / "ansible.cfg"),
                       ANSIBLE_CALLBACK_PLUGINS=str(core.REPO / "callback_plugins"),
                       ANSIBLE_CALLBACKS_ENABLED="sakura_report",
                       SAKURA_REPORT_EVENTS=str(events))
            result = subprocess.run(["ansible-playbook", "-i", "localhost,", str(play), "--check"],
                                    cwd=root, env=env, capture_output=True, text=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            rows = [json.loads(line) for line in events.read_text().splitlines()]
            delta, = [row for row in rows if row["type"] == "package_delta"]
            self.assertTrue(delta["preview"])
            self.assertEqual(delta["actual"], [])
            self.assertEqual(delta["planned"], [{"name": "curl", "old": "1.0", "new": "1.1"}])
            summary, = [row for row in rows if row["type"] == "maintenance"]
            self.assertFalse(summary["reboot_required"])
            self.assertIsNone(summary["services_checked"])


if __name__ == "__main__":
    unittest.main()
