import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch, MagicMock

import sakura_cli as cli
import sakura_console as core
import sakura_custom_profiles as custom
import sakura_jobs as jobs
import sakura_report_profiles as profiles
import sakura_profiles_tui as tui
from test_reporting_profiles import result


class CustomProfileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "inventory.ini").write_text("[linux]\n")
        self.store = core.Store(self.root)
        self.ident = "custom-lab"
        self.checks = ["oom-audyt.yml", "journal-audyt.yml"]
        self.job = {"id": "012345abcdef", "name": "Composite", "task": "profile-custom-lab",
                    "target": "linux", "frequency": "daily", "time": "07:00"}

    def create(self):
        with self.store.lock():
            return custom.save(self.store, self.ident, "Lab", self.checks)

    def test_roundtrip_edit_delete_and_private_storage(self):
        old = self.create()
        self.assertEqual(custom.load(self.store, self.ident), old)
        self.assertEqual(custom.path(self.store, self.ident).stat().st_mode & 0o777, 0o600)
        self.assertEqual(custom.local_ids(self.root), [self.ident])
        with self.store.lock():
            new = custom.save(self.store, self.ident, "Changed", self.checks[:1], previous=old)
            with self.assertRaises(ValueError):
                custom.delete(self.store, self.ident, old)
            custom.delete(self.store, self.ident, new)
        self.assertEqual(custom.list_custom(self.store), [])

    def test_reject_unsafe_ids_and_checks(self):
        with self.store.lock():
            for ident, checks in (("health", self.checks), ("custom-../x", self.checks),
                                  (self.ident, ["usluga-restart.yml"]), (self.ident, []),
                                  (self.ident, self.checks * 2)):
                with self.subTest(ident=ident, checks=checks), self.assertRaises(ValueError):
                    custom.save(self.store, ident, "Lab", checks)
        self.assertEqual(custom.list_custom(self.store), [])

    def test_references_block_even_disabled_jobs(self):
        old = self.create()
        jobs.save_job(self.store, self.job)
        with self.store.lock():
            with self.assertRaises(ValueError):
                custom.save(self.store, self.ident, "Changed", self.checks, previous=old)
            with self.assertRaises(ValueError):
                custom.delete(self.store, self.ident, old)
        self.assertEqual(custom.load(self.store, self.ident), old)

    def test_schedule_library_does_not_expand_execution_permissions(self):
        self.assertEqual(profiles.SCHEDULE_ALLOWED, set(jobs.REVIEWED_REPORTS) | {"diagnostyka.yml"})
        for name in ("comprehensive", "updates", "health", "security", "backup"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                profiles.schedule_plan(self.store, name, "linux")

    def test_schedule_plan_rejects_skipped_checks(self):
        self.create()
        with patch.object(profiles, "plan", return_value={"skipped": [{"host": "a"}],
                          "uncovered_hosts": [], "entries": [{}]}):
            with self.assertRaises(ValueError):
                profiles.schedule_plan(self.store, self.ident, "linux")

    def test_custom_run_with_unattended_key_and_full_coverage(self):
        self.create()
        jobs.save_job(self.store, self.job)
        with patch("sakura_cli.target_hosts", return_value={"a"}), \
             patch("sakura_cli.group_hosts", return_value={"a"}), \
             patch("sakura_jobs.selected_hosts", return_value={"a"}), \
             patch.object(core, "check_key") as key, \
             patch.object(self.store, "run_one", side_effect=[result(c) for c in self.checks]) as runner:
            r = jobs.run_job(self.store, self.job, unattended=True)
        self.assertEqual(r["status"], "OK")
        self.assertEqual(r["title"], "Composite")
        self.assertEqual(r["profile"]["checks"], self.checks)
        self.assertEqual(len(self.store.reports()), 1)
        key.assert_called_once()
        self.assertEqual(runner.call_count, 2)
        for call in runner.call_args_list:
            self.assertTrue(call.args[2])
            self.assertLessEqual(call.kwargs["timeout"], 900)
            self.assertNotIn("extra_args", call.kwargs)
            self.assertNotIn("playbook", call.kwargs)

    def test_unattended_invalid_profile_never_runs_checks(self):
        jobs.save_job(self.store, self.job)
        with patch.object(core, "check_key"), patch.object(self.store, "run_one") as runner:
            r = jobs.run_job(self.store, self.job, unattended=True)
        runner.assert_not_called()
        self.assertEqual(r["status"], "BŁĄD")
        self.assertEqual(len(self.store.reports()), 1)

    def test_activation_rejects_incomplete_measurement(self):
        self.create()
        jobs.save_job(self.store, self.job)
        plan = {"expected_hosts": ["a"], "checks": self.checks,
                "entries": [{}, {}]}
        report = {"status": "OSTRZEŻENIE", "profile": plan,
                  "runs": [result(c) for c in self.checks],
                  "assessment": {"checks": [
                      {"measurement_status": "OK", "execution": "complete"},
                      {"measurement_status": "UNKNOWN", "execution": "complete"}]}}
        with patch.object(jobs, "assert_disabled"), \
             patch("sakura_custom_schedule.snapshot", return_value=("tested",)), \
             patch("sakura_custom_schedule.current_units", return_value=(None, False, False)), \
             patch.object(jobs.subprocess, "run") as process, \
             patch.object(profiles, "schedule_plan", return_value=plan), \
             patch.object(jobs, "run_job", return_value=report), \
             patch.object(jobs, "install_job") as install, patch.object(core, "systemctl") as ctl:
            process.return_value.returncode = 0
            process.return_value.stdout = "yes\n"
            with self.assertRaisesRegex(ValueError, "incomplete"):
                jobs.enable_job(self.store, self.job)
        install.assert_not_called()
        ctl.assert_not_called()

    def test_cli_and_tui_selection(self):
        self.assertEqual(cli.main(self.root, None, ["reports", "create", self.ident,
                         "--title", "Lab", "--checks", *self.checks]), 0)
        self.assertEqual(cli.main(self.root, None, ["reports", "edit", self.ident,
                         "--title", "Updated"]), 0)
        self.assertEqual(custom.load(self.store, self.ident)["title"], "Updated")
        self.assertEqual(cli.main(self.root, None, ["reports", "delete", self.ident,
                         "--confirm", "DELETE"]), 0)
        ui = MagicMock()
        library = sorted(profiles.ALLOWED)
        ui.menu.side_effect = [library.index(self.checks[0]) + 2, 0]
        self.assertEqual(tui.choose_checks(ui, []), self.checks[:1])
        ui.menu.side_effect = [1]
        self.assertIsNone(tui.choose_checks(ui, []))
