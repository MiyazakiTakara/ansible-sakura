import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import sakura_cli as cli
import sakura_console as core
import sakura_playbooks as pb
import sakura_jobs as jobs


class CLITests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "inventory.ini").write_text("[ubuntu]\nnode\n[linux:children]\nubuntu\n")
        (self.root / "ansible.cfg").write_text("[defaults]\n")
        self.store = core.Store(self.root)
        self.api = Mock()
        self.api.load.return_value = ("", {}, {"node": {"groups": ["ubuntu"]}})
        self.api.test_host_access.return_value = ("PASS", "PASS")
        self.stdout = io.StringIO()
        redirect = contextlib.redirect_stdout(self.stdout)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def test_parser_help_version_and_inventory(self):
        with patch.object(cli, "revision", return_value="abcdef0"):
            self.assertEqual(cli.main(self.root, self.api, ["version"]), 0)
        self.assertIn("abcdef0", self.stdout.getvalue())
        self.assertEqual(cli.main(self.root, self.api, ["servers"]), 0)
        self.assertIn("node | ubuntu", self.stdout.getvalue())
        self.assertEqual(cli.main(self.root, self.api, ["playbooks"]), 0)
        self.assertIn("kernel-czyszczenie.yml | Preview/Apply | manual only", self.stdout.getvalue())
            self.assertIn("certyfikaty-discover.yml | Run report | manual only", self.stdout.getvalue())

    def test_expected_playbooks(self):
        self.assertEqual(len(cli.EXPECTED), 44)
        self.assertTrue(set(cli.GENERAL) <= set(pb.REPORTING) | cli.OPERATIONS_READ_ONLY)
        self.assertTrue(set(cli.APPLICATIONS) <= cli.OPERATIONS_READ_ONLY)
        self.assertFalse(set(cli.GENERAL) & cli.OPERATIONS_CONTROLLED)

    def test_run_requires_explicit_apply_confirmation(self):
        with patch.object(pb, "run_manual") as run:
            with self.assertRaises(ValueError):
                cli.main(self.root, self.api, ["run", pb.FULL, "--target", "node", "--apply"])
            with self.assertRaises(ValueError):
                cli.main(self.root, self.api, ["run", "diagnostyka.yml", "--target", "node",
                                              "--apply", "--confirm", "APPLY"])
            run.assert_not_called()

    def test_cli_run_defaults_to_preview_and_no_mail(self):
        report = {"status": "OK", "delivery": {"status": "Nie wysłano"}}
        with patch.object(pb, "manual_scope", return_value={"node"}) as scope, \
             patch.object(pb, "run_manual", return_value=report) as run, \
             patch.object(core, "render", return_value="test report"):
            self.assertEqual(cli.main(self.root, self.api,
                ["run", pb.FULL, "--target", "node"]), 0)
            self.assertEqual(scope.call_args.args[3], "Preview")
            self.assertEqual(run.call_args.args[3], "Preview")
            self.assertFalse(run.call_args.kwargs["notify"])

    def test_check_disables_mail_and_history_and_rejects_apply(self):
        report = {"status": "OK", "runs": [{"rc": 0}]}
        with patch.object(pb, "manual_scope", return_value={"node"}), \
             patch.object(pb, "run_manual", return_value=report) as run, \
             patch.object(cli, "report_summary"):
            self.assertTrue(cli.run_check(self.store, "diagnostyka.yml", "node",
                                         {"node"}, cli.Summary(), False))
            self.assertFalse(run.call_args.kwargs["notify"])
            self.assertFalse(run.call_args.kwargs["save"])
            self.assertEqual(run.call_args.kwargs["timeout"], 1200)
            for name, mode in ((pb.FULL, "Apply"), ("usluga-restart.yml", "Preview"),
                               ("aktualizacje-dnf.yml", "Apply")):
                with self.assertRaises(ValueError):
                    cli.run_check(self.store, name, "node", {"node"}, cli.Summary(), False, mode)
            self.assertEqual(run.call_count, 1)

    def test_full_check_dispatches_only_reports_and_dnf_preview(self):
        choices = dict(jobs.playbook_choices())
        with patch.object(cli, "check_local", return_value=choices), \
             patch.object(cli, "target_hosts", return_value={"node"}), \
             patch.object(cli, "group_hosts", side_effect=lambda _, group:
                               {"node"} if group in ("linux", "ubuntu") else set()), \
             patch.object(cli, "check_access", return_value={"node"}), \
             patch.object(cli, "configured_checks", return_value={n: set() for n in cli.APPLICATIONS}), \
             patch.object(cli, "run_check", return_value=True) as run:
            args = cli.parser().parse_args(["check", "--full"])
            self.assertEqual(cli.check(self.store, args, self.api), 0)
        called = {c.args[1] for c in run.call_args_list}
        self.assertEqual(called, set(cli.GENERAL) | {
            "lynis-audyt.yml", "aktualizacje-audyt-szczegolowy.yml"})
        self.assertFalse(called & cli.OPERATIONS_CONTROLLED)

    def test_no_secret_output_and_empty_application_config(self):
        inventory = json.dumps({"_meta": {"hostvars": {
            "node": {"ansible_become_password": "secret-password",
                     "sakura_nginx_url": "https://private.example/"}}}})
        with patch.object(jobs, "inventory_command", return_value=inventory):
            selected = cli.configured_checks(self.store, {"node"})
        self.assertEqual(selected["nginx-diagnostyka.yml"], {"node"})
        self.assertEqual(selected["glpi-diagnostyka.yml"], set())
        self.assertNotIn("secret-password", repr(selected))
        self.assertNotIn("private.example", repr(selected))

    def test_createtask_does_not_enable_and_rejects_unreviewed(self):
        with patch.object(jobs, "selected_hosts", return_value={"node"}), \
             patch.object(jobs, "enable_job") as enable:
            args = ["createtask", "--name", "test", "--playbook",
                    "diagnostyka.yml", "--target", "node"]
            self.assertEqual(cli.main(self.root, self.api, args), 0)
            job, = jobs.jobs(self.store)
            self.assertEqual(job["name"], "test")
            self.assertEqual(job["task"], "health")
            enable.assert_not_called()
            args[4] = "kernel-czyszczenie.yml"
            with self.assertRaises(ValueError):
                cli.main(self.root, self.api, args)
            self.assertEqual(len(jobs.jobs(self.store)), 1)

    def test_run_manual_save_and_notification_options(self):
        stats = {"type": "stats", "hosts": {"node": {
            "ok": 4, "changed": 0, "failures": 0, "unreachable": 0}}}
        with patch.object(pb, "manual_scope", return_value={"node"}), \
             patch.object(self.store, "run_one", return_value={"task": "health",
                 "rc": 0, "events": [stats, {"type": "health", "host": "node",
                 "root": 20, "warning": False}], "note": ""}), \
             patch.object(self.store, "save_report", wraps=self.store.save_report) as save:
            report = pb.run_manual(self.store, "diagnostyka.yml", "node", "Run report",
                                   [], {"node"}, save=False, notify=False, timeout=1200)
            self.assertEqual(report["delivery"]["status"], "Nie wysłano")
            save.assert_not_called()
            pb.run_manual(self.store, "diagnostyka.yml", "node", "Run report",
                          [], {"node"}, notify=False)
            self.assertEqual(save.call_args.args[1]["smtp_host"], "")
            self.assertEqual(len(self.store.reports()), 1)

    def test_local_only_never_contacts_targets(self):
        with patch.object(cli, "check_local", return_value={}), \
             patch.object(cli, "target_hosts") as target, \
             patch.object(cli, "run_check") as run:
            self.assertEqual(cli.main(self.root, self.api, ["check", "--local"]), 0)
            target.assert_not_called()
            run.assert_not_called()
            self.api.test_host_access.assert_not_called()

    def test_skip_unreachable_hosts_without_widening_scope(self):
        choices = dict(jobs.playbook_choices())
        with patch.object(cli, "check_local", return_value=choices), \
             patch.object(cli, "target_hosts", return_value={"node", "unreachable"}), \
             patch.object(cli, "group_hosts", return_value={"node", "unreachable"}), \
             patch.object(cli, "check_access", return_value={"node"}), \
             patch.object(cli, "configured_checks", return_value={}), \
             patch.object(cli, "run_check", return_value=True) as run:
            args = cli.parser().parse_args(["check"])
            self.assertEqual(cli.check(self.store, args, self.api), 0)
        self.assertTrue(run.call_args_list)
        self.assertTrue(all(c.args[2:4] == ("node", {"node"}) for c in run.call_args_list))

    def test_real_inventory_scope_when_ansible_is_installed(self):
        import shutil
        if not shutil.which("ansible-inventory") or not shutil.which("ansible"):
            self.skipTest("Ansible not installed")
        self.assertEqual(cli.target_hosts(self.store, "linux"), {"node"})
        self.assertEqual(cli.group_hosts(self.store, "ubuntu"), {"node"})
        self.assertEqual(cli.group_hosts(self.store, "oracle_linux"), set())
        with self.assertRaises(ValueError):
            cli.target_hosts(self.store, "node:all")

