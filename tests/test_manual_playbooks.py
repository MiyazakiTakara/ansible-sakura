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
