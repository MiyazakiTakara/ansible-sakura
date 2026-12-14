"""Controller lifecycle serialization regressions; no live systemd calls."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import sakura_console as core
import sakura_backup as backup
import sakura_backup_policy as policy
import sakura_daily_schedule as daily
import sakura_jobs as jobs
import sakura_cli as cli
from sakura_lifecycle_lock import lifecycle_lock


class LifecycleLockTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "inventory.ini").write_text("[ubuntu]\nnode\n")
        self.store = core.Store(self.root)

    def test_lock_is_private_and_released_after_exception(self):
        with self.assertRaisesRegex(RuntimeError, "synthetic"):
            with lifecycle_lock(self.store):
                self.assertEqual((self.store.base / "lifecycle.lock").stat().st_mode & 0o777, 0o600)
                raise RuntimeError("synthetic")
        with lifecycle_lock(self.store):
            pass

    def test_lock_is_independent_from_runner_lock(self):
        with lifecycle_lock(self.store):
            with self.store.lock():
                pass
            with self.assertRaisesRegex(ValueError, "schedule change or update"):
                with lifecycle_lock(core.Store(self.root)):
                    self.fail("Concurrent lifecycle operation acquired lock")

    def test_all_activation_and_update_entries_refuse_concurrent_changes(self):
        operations = (
            (backup.update, ()),
            (daily.enable, ()),
            (daily.disable, ()),
            (jobs.enable_job, ({},)),
            (policy.configure_schedule, ("02:30",)),
            (policy.enable_schedule, ()),
            (policy.disable_schedule, ()),
        )
        with lifecycle_lock(self.store), patch.object(core, "systemctl") as ctl, \
             patch.object(backup, "git") as git:
            for operation, args in operations:
                with self.subTest(operation=operation.__name__), \
                     self.assertRaisesRegex(ValueError, "schedule change or update"):
                    operation(self.store, *args)
            ctl.assert_not_called()
            git.assert_not_called()

    def test_cli_changes_fail_before_resolving_or_mutating_tasks(self):
        commands = (
            ["createtask", "--name", "test", "--playbook", "oom-audyt.yml", "--target", "node"],
            ["edittask", "unknown", "--time", "08:00"],
            ["disabletask", "unknown"],
            ["deletetask", "unknown", "--confirm", "DELETE"],
        )
        with lifecycle_lock(self.store), patch.object(core, "systemctl") as ctl:
            for args in commands:
                with self.subTest(args=args), self.assertRaisesRegex(ValueError, "schedule change or update"):
                    cli.main(self.root, Mock(), args)
            ctl.assert_not_called()

    def test_unsafe_lock_is_not_followed_or_repaired(self):
        path = self.store.base / "lifecycle.lock"
        outside = self.root / "outside"
        outside.write_text("unchanged")
        path.symlink_to(outside)
        with self.assertRaises(OSError):
            with lifecycle_lock(self.store):
                self.fail("Followed a symlink")
        path.unlink()
        path.write_text("")
        path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            with lifecycle_lock(self.store):
                self.fail("Accepted insecure permissions")
        self.assertEqual(outside.read_text(), "unchanged")
        self.assertEqual(path.stat().st_mode & 0o777, 0o644)

    def test_lifecycle_lock_not_included_in_backup_sources(self):
        (self.root / "ansible.cfg").write_text("[defaults]\n")
        with lifecycle_lock(self.store):
            self.assertNotIn(self.store.base / "lifecycle.lock", list(backup.sources(self.store)))


if __name__ == "__main__":
    unittest.main()
