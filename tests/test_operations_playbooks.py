import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import sakura_console as core
import sakura_playbooks as pb
from sakura_jobs import REVIEWED_REPORTS
from sakura_report_html import (OPERATIONS_TASKS, OPERATIONS_READ_ONLY,
                                OPERATIONS_CONTROLLED, collect, report_html)
from sakura_report_tui import host_detail


class OperationsTests(unittest.TestCase):
    def test_all_backlog_files_and_embedded_programs(self):
        import yaml
        self.assertEqual(len(OPERATIONS_TASKS), 35)
        self.assertEqual(len(OPERATIONS_READ_ONLY), 28)
        self.assertEqual(len(OPERATIONS_CONTROLLED), 7)
        for name in sorted(OPERATIONS_TASKS):
            with self.subTest(name=name):
                play, = yaml.safe_load((core.REPO / "playbooks" / name).read_text())
                self.assertIn(play["hosts"], ("linux", "ubuntu", "oracle_linux"))
                command, = [task for task in play["tasks"] if "ansible.builtin.command" in task]
                self.assertTrue(command["no_log"])
                self.assertFalse(command["check_mode"])
                compile(command["ansible.builtin.command"]["argv"][-1], name, "exec")
                self.assertTrue(any(task["name"] == "Sakura operations result" for task in play["tasks"]))

    def test_modes_and_explicit_flags(self):
        for name in OPERATIONS_READ_ONLY:
            self.assertEqual(pb.modes(name), ("Run report",))
            self.assertFalse(json.loads(pb.manual_arguments(name, "Run report")[-1])["sakura_apply"])
        for name in OPERATIONS_CONTROLLED:
            self.assertEqual(pb.modes(name), ("Preview", "Apply"))
            for mode in ("Preview", "Apply"):
                args = json.loads(pb.manual_arguments(name, mode)[-1])
                self.assertEqual(args["sakura_apply"], mode == "Apply")
                self.assertEqual(args["allow_production"], mode == "Apply")
        for filename, kind in core.playbook_choices():
            if filename in OPERATIONS_TASKS:
                self.assertEqual(kind, filename if filename in REVIEWED_REPORTS else None)

    def test_reports_require_measurements_and_honor_result(self):
        name = "systemd-audyt.yml"
        stats = {"type": "stats", "hosts": {"node": {"ok": 3, "changed": 0}}}
        run = {"task": name, "rc": 0, "events": [stats]}
        self.assertEqual(core.run_status([run]), "BŁĄD")
        for state, expected in (("OK", "OK"), ("NA", "OSTRZEŻENIE"),
                                ("UNKNOWN", "OSTRZEŻENIE"), ("WARNING", "OSTRZEŻENIE"),
                                ("ERROR", "BŁĄD")):
            run["events"] = [stats, {"type": "operations", "host": "node",
                              "status": state, "metrics": {"Failed services": ["nginx.service"]}}]
            self.assertEqual(core.run_status([run]), expected)
            report = {"title": name, "target": "node", "status": expected, "runs": [run],
                      "started": "2026-12-10T12:00:00+00:00",
                      "finished": "2026-12-10T12:00:01+00:00"}
            hosts, tasks = collect(report)
            for rendered in (core.render(report), report_html(report),
                             host_detail("node", hosts["node"], tasks)):
                self.assertIn("Failed services", rendered)
                self.assertIn("nginx.service", rendered)

    def test_callback_rejects_raw_or_invalid_data(self):
        from callback_plugins.sakura_report import operations_event
        good = {"status": "OK", "metrics": {"Disk percent /": 21.5, "Services": ["ssh.service"]}}
        self.assertEqual(operations_event(good), good)
        for bad in ({"status": "OK", "metrics": {"Raw": "password=secret"}},
                    {"status": "OK", "metrics": {"Raw": "first\nsecond"}},
                    {"status": "OK", "metrics": {"Raw": {"nested": "value"}}},
                    {"status": "OTHER", "metrics": {}}):
            self.assertIsNone(operations_event(bad))

    @unittest.skipUnless(shutil.which("ansible-playbook"), "Ansible not installed")
    def test_local_read_only_and_preview_integration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inventory = root / "inventory.ini"
            inventory.write_text("[linux]\nlocalhost ansible_connection=local\n")
            config = root / "ansible.cfg"
            config.write_text("[defaults]\n")
            events = root / "events.jsonl"
            env = dict(os.environ, ANSIBLE_CONFIG=str(config),
                       ANSIBLE_CALLBACK_PLUGINS=str(core.REPO / "callback_plugins"),
                       ANSIBLE_CALLBACKS_ENABLED="sakura_report",
                       SAKURA_REPORT_EVENTS=str(events))
            for filename, variables in (
                    ("diagnostyka-rozszerzona.yml", {"ansible_become": False}),
                    ("konfiguracja-integralnosc.yml", {"ansible_become": False}),
                    ("certyfikaty-audyt.yml", {"ansible_become": False}),
                    ("mount-audyt.yml", {"ansible_become": False})):
                with self.subTest(filename=filename):
                    events.write_text("")
                    p = subprocess.run(["ansible-playbook", "-i", str(inventory),
                                        str(core.REPO / "playbooks" / filename),
                                        "--check", "-e", json.dumps(variables)],
                                       env=env, cwd=root, text=True, capture_output=True, timeout=60)
                    self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                    rows = [json.loads(line) for line in events.read_text().splitlines()]
                    event, = [row for row in rows if row["type"] == "operations"]
                    self.assertIn(event["status"], ("OK", "WARNING", "NA"))
                    self.assertEqual(next(row for row in rows if row["type"] == "stats")["hosts"]["localhost"]["changed"], 0)

    def test_destructive_preview_guards_without_invoking_system_commands(self):
        import yaml
        import sys
        for filename, cfg in (
            ("logi-czyszczenie.yml", {"days": 0}),
            ("kernel-czyszczenie.yml", {"versions": []}),
            ("usluga-restart.yml", {"service": "ssh.service"}),
            ("usluga-reload.yml", {"service": "bad;name"}),
            ("backup-konfiguracji.yml", {"directory": "/tmp/not-allowed"}),
            ("aktualizacje-dnf.yml", {"os": "Ubuntu"})):
            with self.subTest(filename=filename):
                play, = yaml.safe_load((core.REPO / "playbooks" / filename).read_text())
                script, = [t["ansible.builtin.command"]["argv"][-1] for t in play["tasks"]
                           if "ansible.builtin.command" in t]
                config = {"os": "Ubuntu", "apply": False, **cfg}
                p = subprocess.run([sys.executable, "-c", script], input=json.dumps(config),
                                   text=True, capture_output=True, timeout=10)
                self.assertEqual(p.returncode, 0, p.stderr)
                result = json.loads(p.stdout)
                self.assertEqual(result["status"], "ERROR")
                self.assertFalse(result["metrics"].get("Operation applied", False))
