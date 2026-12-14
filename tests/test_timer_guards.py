"""Guarded update and backup timer regressions, without a real systemd session."""
import contextlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch, call

import sakura_backup as backup
import sakura_backup_policy as policy
import sakura_console as core
import sakura_jobs as jobs


class TimerGuardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home / "work"
        self.root.mkdir(mode=0o700)
        (self.root / "inventory.ini").write_text("[ubuntu]\nnode\n")
        (self.root / "ansible.cfg").write_text("[defaults]\n")
        self.store = core.Store(self.root)
        self.folder = self.home / ".config/systemd/user"
        self.active = set()
        self.enabled = set()
        self.dropins = {}
        self.foreign = {}
        self.fail_once = None
        self.ignore_start = set()
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(Path, "home", return_value=self.home))
        self.ctl = self.stack.enter_context(patch.object(core, "systemctl", side_effect=self.systemctl))
        self.stack.enter_context(patch.object(backup, "revision", return_value="a" * 40))
        self.stack.enter_context(patch.object(policy.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 0, "yes\n", "")))

    def systemctl(self, action, *args, check=True):
        names = [name for name in args if not name.startswith("-")]
        if self.fail_once == (action, names[0] if names else None):
            self.fail_once = None
            raise ValueError("Synthetic systemd failure")
        if action == "show":
            name = names[0]
            path = self.folder / name
            present = path.exists() or name in self.foreign
            state = {"LoadState": "loaded" if present else "not-found",
                     "ActiveState": "active" if name in self.active else "inactive",
                     "UnitFileState": ("enabled" if name in self.enabled else "disabled")
                                      if name.endswith(".timer") else "static",
                     "FragmentPath": self.foreign.get(name, str(path) if present else ""),
                     "DropInPaths": self.dropins.get(name, ""), "NeedDaemonReload": "no"}
            return subprocess.CompletedProcess([], 0 if present else 1,
                "\n".join(f"{key}={value}" for key, value in state.items()), "")
        if action == "enable":
            self.enabled.update(names)
        elif action == "disable":
            self.enabled.difference_update(names)
            if "--now" in args:
                self.active.difference_update(names)
        elif action == "start":
            self.active.update(set(names) - self.ignore_start)
        elif action == "stop":
            self.active.difference_update(names)
        elif action != "daemon-reload":
            raise AssertionError(action)
        return subprocess.CompletedProcess([], 0, "", "")

    def test_backup_activation_failure_restores_disabled_state(self):
        policy.configure_schedule(self.store, "02:30")
        before = policy.current_units(self.store)
        self.fail_once = ("start", policy.TIMER)
        with self.assertRaisesRegex(ValueError, "Synthetic"):
            policy.enable_schedule(self.store)
        self.assertEqual(policy.current_units(self.store), before)
        self.assertEqual(len(backup.ids(self.store)), 1)

    def test_backup_activation_verifies_systemd_success(self):
        policy.configure_schedule(self.store, "02:30")
        before = policy.current_units(self.store)
        self.ignore_start.add(policy.TIMER)
        with self.assertRaisesRegex(ValueError, "activation could not be verified"):
            policy.enable_schedule(self.store)
        self.assertEqual(policy.current_units(self.store), before)

    def test_backup_disable_failure_restores_active_state(self):
        policy.configure_schedule(self.store, "02:30")
        policy.enable_schedule(self.store)
        before = policy.current_units(self.store)
        self.fail_once = ("disable", policy.TIMER)
        with self.assertRaisesRegex(ValueError, "Synthetic"):
            policy.disable_schedule(self.store)
        self.assertEqual(policy.current_units(self.store), before)

    def test_backup_configure_rejects_dropin_and_external_unit(self):
        self.foreign[policy.TIMER] = "/tmp/foreign.timer"
        with self.assertRaisesRegex(ValueError, "outside"):
            policy.configure_schedule(self.store, "02:30")
        self.assertFalse(self.folder.exists())
        self.foreign.clear()
        policy.configure_schedule(self.store, "02:30")
        before = policy.unit_paths()[1].read_bytes()
        self.dropins[policy.SERVICE] = "/tmp/override.conf"
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            policy.configure_schedule(self.store, "03:30")
        self.assertEqual(policy.unit_paths()[1].read_bytes(), before)

    def test_backup_configuration_rollback_preserves_old_policy_and_units(self):
        policy.configure_schedule(self.store, "02:30")
        before = policy.current_units(self.store)
        self.fail_once = ("daemon-reload", None)
        with self.assertRaisesRegex(ValueError, "Synthetic"):
            policy.configure_schedule(self.store, "03:30")
        self.assertEqual(policy.policy(self.store)["time"], "02:30")
        self.assertEqual(policy.current_units(self.store), before)

    def prepare_timers(self):
        policy.configure_schedule(self.store, "02:30")
        core.install_timer(self.store, {"time": "06:30"})
        daily = core.UNIT + ".timer"
        self.active.update((daily, policy.TIMER))
        self.enabled.update((daily, policy.TIMER))
        return daily

    def test_update_refuses_dropin_before_stopping_any_timer(self):
        daily = self.prepare_timers()
        self.dropins[policy.SERVICE] = "/tmp/override.conf"
        self.ctl.reset_mock()
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            with backup.paused_timers(self.store):
                self.fail("Foreign unit accepted")
        self.assertEqual(self.active, {daily, policy.TIMER})
        self.assertTrue(all(c.args[0] == "show" for c in self.ctl.call_args_list))

    def test_update_attempts_other_restorations_when_one_fails(self):
        daily = self.prepare_timers()
        with self.assertRaisesRegex(ValueError, "restoration could not be verified"):
            with backup.paused_timers(self.store):
                self.assertEqual(self.active, set())
                self.fail_once = ("start", policy.TIMER)
        self.assertIn(daily, self.active)
        self.assertNotIn(policy.TIMER, self.active)
        self.assertIn(call("start", daily), self.ctl.call_args_list)

    def test_update_detects_silent_restore_failure(self):
        daily = self.prepare_timers()
        self.ignore_start.add(daily)
        with self.assertRaisesRegex(ValueError, "restoration could not be verified"):
            with backup.paused_timers(self.store):
                self.assertEqual(self.active, set())
        self.assertIn(policy.TIMER, self.active)

    def test_update_refuses_changed_unit_on_restoration(self):
        daily = self.prepare_timers()
        self.ctl.reset_mock()
        with self.assertRaisesRegex(ValueError, "restoration could not be verified"):
            with backup.paused_timers(self.store):
                self.dropins[core.UNIT + ".service"] = "/tmp/override.conf"
        self.assertNotIn(call("start", daily), self.ctl.call_args_list)
        self.assertIn(policy.TIMER, self.active)

    def test_update_preserves_disabled_timer(self):
        daily = self.prepare_timers()
        self.enabled.remove(daily)
        self.active.remove(daily)
        with backup.paused_timers(self.store):
            self.assertEqual(self.active, set())
        self.assertEqual(self.active, {policy.TIMER})
        self.assertEqual(self.enabled, {policy.TIMER})

    def test_scheduled_backup_accepts_bounded_runner_wait(self):
        with patch.object(self.store, "lock", wraps=self.store.lock) as lock:
            policy.scheduled(self.store, wait_for_lock=90)
        lock.assert_called_once_with(wait=90)


if __name__ == "__main__":
    unittest.main()
