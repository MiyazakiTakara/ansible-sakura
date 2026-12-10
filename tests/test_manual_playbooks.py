import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch, MagicMock

import sakura_console as core
import sakura_playbooks as pb
from sakura_report_html import report_html
from sakura_report_tui import table_columns, host_line


class ManualPlaybookTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "inventory.ini").write_text(
            "[ubuntu]\nnode-a\nnode-b\n[oracle_linux]\nnode-c\n"
            "[linux:children]\nubuntu\noracle_linux\n")
        (self.root / "ansible.cfg").write_text("[defaults]\n")
        self.store = core.Store(self.root)

    def test_modes_and_explicit_production_flags(self):
        for filename, flag in ((pb.SECURITY, "security_install"), (pb.REBOOT, "reboot_now")):
            preview = json.loads(pb.manual_arguments(filename, "Preview")[-1])
            apply = json.loads(pb.manual_arguments(filename, "Apply")[-1])
            self.assertFalse(preview[flag])
            self.assertFalse(preview["allow_production"])
            self.assertTrue(apply[flag])
            self.assertTrue(apply["allow_production"])
        self.assertIn("--check", pb.manual_arguments(pb.FULL, "Preview"))
        self.assertNotIn("--check", pb.manual_arguments(pb.FULL, "Apply"))
        self.assertEqual(pb.modes(pb.LEGACY_SECURITY), ("Preview",))
        self.assertEqual(pb.modes("custom.yml"), ("Run as written",))

    def test_package_validation(self):
        args = pb.manual_arguments(pb.PACKAGES, "Preview", ["curl", "libssl3"])
        self.assertIn("--check", args)
        self.assertEqual(json.loads(args[-1])["packages"], ["curl", "libssl3"])
        for packages in ([], ["*"], ["--force"], ["curl;id"], ["wazuh-agent"], ["zabbix-server"]):
            with self.subTest(packages=packages), self.assertRaises(ValueError):
                pb.manual_arguments(pb.PACKAGES, "Apply", packages)

    def test_list_hosts_parser(self):
        self.assertEqual(pb.parse_hosts("  hosts (2):\n    node-a\n    node-b\n"), {"node-a", "node-b"})
        self.assertEqual(pb.parse_hosts("play #1\n hosts (1):\n  node-a\nplay #2\n hosts (1):\n  node-b\n"),
                         {"node-a", "node-b"})
        for value in ("hosts (0):\n", "hosts (2):\n node-a\n", "hosts (2):\n node-a\n node-a\n"):
            with self.assertRaises(ValueError):
                pb.parse_hosts(value)

    @unittest.skipUnless(shutil.which("ansible-playbook") and shutil.which("ansible"), "Ansible not installed")
    def test_actual_scope_without_executing_playbook(self):
        self.assertEqual(pb.manual_scope(self.store, "diagnostyka.yml", "linux", "Run report"),
                         {"node-a", "node-b", "node-c"})
        self.assertEqual(pb.manual_scope(self.store, pb.FULL, "node-a", "Preview"), {"node-a"})
        with self.assertRaises(ValueError):
            pb.manual_scope(self.store, pb.FULL, "linux", "Preview")
        with self.assertRaises(ValueError):
            pb.manual_scope(self.store, "../unknown.yml", "node-a", "Run as written")

    def test_manual_report_and_unchanged_scheduler(self):
        stats = {"ok": 3, "changed": 1, "failures": 0, "unreachable": 0}
        with patch.object(pb, "manual_scope", return_value={"node-a"}), \
                patch.object(self.store, "run_one", return_value={
                    "task": pb.FULL, "rc": 0, "events": [
                        {"type": "package_delta", "host": "node-a", "preview": True,
                         "actual": [], "planned": []},
                        {"type": "maintenance", "host": "node-a", "reboot_required": False},
                        {"type": "stats", "hosts": {"node-a": stats}}]}) as run:
            report = pb.run_manual(self.store, pb.FULL, "node-a", "Preview", [], {"node-a"})
        self.assertEqual(report["status"], "OK")
        self.assertIn("--check", run.call_args.kwargs["extra_args"])
        self.assertEqual(run.call_args.kwargs["target"], "node-a")
        self.assertIn("changed=1", core.render(report))
        self.assertIn(">Changed</th>", report_html(report))
        columns = table_columns({pb.FULL}, 100)
        self.assertIn("Changed", dict(columns))
        self.assertIn("node-a", host_line("node-a", {"stats": {pb.FULL: stats}}, {pb.FULL}, columns))
        self.assertEqual(len(self.store.reports()), 1)
        with self.assertRaises(ValueError):
            self.store.run(pb.FULL, unattended=True, target="node-a")

    def test_inventory_changed_after_confirmation(self):
        with patch.object(pb, "manual_scope", return_value={"node-a", "node-b"}), \
                patch.object(self.store, "run_one") as run:
            report = pb.run_manual(self.store, pb.FULL, "ubuntu", "Preview", [], {"node-a"})
        run.assert_not_called()
        self.assertEqual(report["status"], "BŁĄD")
        self.assertIn("Inventory changed", report["runs"][0]["note"])

    def test_manual_execution_cannot_be_unattended(self):
        with self.assertRaises(ValueError):
            self.store.run_one(pb.FULL, self.store.config(), True, target="node-a",
                               playbook=pb.FULL, extra_args=["--check"])

    def test_apply_requires_typed_confirmation(self):
        ui = MagicMock()
        ui.menu.side_effect = [0, 1]
        ui.input.return_value = ""
        with patch.object(pb, "inventory_targets", return_value=([], ["node-a"])), \
                patch.object(pb, "manual_scope", return_value={"node-a"}), \
                patch.object(pb, "run_manual") as run:
            pb.playbook_action(ui, self.store, pb.FULL, MagicMock())
        run.assert_not_called()
        self.assertIn("APPLY", ui.input.call_args.args[1])

    def test_diagnostics_confirmation_enter_or_escape(self):
        for confirmed in (False, True):
            with self.subTest(confirmed=confirmed):
                ui = MagicMock()
                ui.menu.side_effect = [0, 0]
                ui.message.return_value = confirmed
                with patch.object(pb, "inventory_targets", return_value=([], ["node-a"])), \
                        patch.object(pb, "manual_scope", return_value={"node-a"}), \
                        patch.object(pb, "run_manual") as run:
                    pb.playbook_action(ui, self.store, "diagnostyka.yml", MagicMock())
                self.assertEqual(run.call_count, int(confirmed))
                ui.input.assert_not_called()
                self.assertEqual(ui.message.call_args.kwargs["confirm"], "run")
                self.assertNotIn("APT", ui.message.call_args.args[1])
                if confirmed:
                    ui.frame.return_value = (24, 80)
                    run.call_args.kwargs["progress"](65, 3, "Gathering facts")
                    self.assertIn("Elapsed: 01:05 | Tasks started: 3",
                                  [c.args[2] for c in ui.put.call_args_list])
                    self.assertIn("Last started: Gathering facts",
                                  [c.args[2] for c in ui.put.call_args_list])

    def test_progress_polling(self):
        import subprocess
        path = self.root / "progress.json"
        proc = MagicMock()
        def wait(timeout):
            if proc.wait.call_count == 1:
                path.write_text('{"count": 2, "task": "Check packages"}')
                raise subprocess.TimeoutExpired("ansible-playbook", timeout)
            return 0
        proc.wait.side_effect = wait
        display = MagicMock()
        self.assertEqual(core.wait_with_progress(proc, path, display), 0)
        self.assertEqual(display.call_args_list[0].args[1:], (0, "Waiting for Ansible..."))
        self.assertEqual(display.call_args_list[1].args[1:], (2, "Check packages"))

    @unittest.skipUnless(shutil.which("ansible-playbook"), "Ansible not installed")
    def test_actual_callback_progress_is_separate_and_redacts_no_log(self):
        import os
        import subprocess
        playbook = self.root / "progress.yml"
        playbook.write_text(
            "---\n- hosts: localhost\n  connection: local\n  gather_facts: false\n"
            "  tasks:\n    - name: Visible test task\n      ansible.builtin.debug:\n        msg: ignored\n"
            "    - name: secret-example-task\n      no_log: true\n"
            "      ansible.builtin.debug:\n        msg: secret-example-output\n")
        events = self.root / "events.jsonl"
        progress = self.root / "progress.json"
        env = dict(os.environ, ANSIBLE_CONFIG=str(self.root / "ansible.cfg"),
                   ANSIBLE_CALLBACK_PLUGINS=str(core.REPO / "callback_plugins"),
                   ANSIBLE_CALLBACKS_ENABLED="sakura_report",
                   SAKURA_REPORT_EVENTS=str(events), SAKURA_PROGRESS_FILE=str(progress))
        result = subprocess.run(["ansible-playbook", "-i", "localhost,", str(playbook)],
                                env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(progress.read_text()),
                         {"count": 2, "task": "Task details hidden"})
        self.assertNotIn("secret-example", events.read_text())
        self.assertNotIn("Task details hidden", events.read_text())
