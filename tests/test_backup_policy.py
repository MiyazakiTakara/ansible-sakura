"""Automated backup policy, retention and guarded-update integration tests."""
import contextlib
import datetime as dt
import io
from pathlib import Path
import tempfile
import subprocess
import unittest
from unittest.mock import patch, call
from types import SimpleNamespace

import sakura_backup as backup
import sakura_backup_policy as policy
import sakura_cli as cli
import sakura_console as core


class BackupPolicyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "work"
        self.root.mkdir(mode=0o700)
        (self.root / "inventory.ini").write_text("[ubuntu]\nnode ansible_connection=local\n")
        (self.root / "ansible.cfg").write_text("[defaults]\n")
        self.store = core.Store(self.root)
        home = patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)
        rev = patch.object(backup, "revision", return_value="a" * 40)
        rev.start()
        self.addCleanup(rev.stop)
        self.now = dt.datetime(2026, 12, 11, 12, tzinfo=dt.timezone.utc)

    def set_policy(self, **kwargs):
        core.atomic_json(self.store.base / policy.POLICY, dict(policy.DEFAULT, **kwargs))

    def snapshot(self, age):
        with patch.object(core, "now", return_value=(self.now - dt.timedelta(days=age)).isoformat()):
            return backup.create(self.store)["id"]

    def test_defaults_are_non_destructive_and_policy_is_backed_up(self):
        self.assertFalse(policy.policy(self.store)["auto_prune"])
        self.assertFalse((self.store.base / policy.POLICY).exists())
        self.set_policy(days=15, keep=3)
        m = backup.create(self.store)
        self.assertIn("data/.sakura-automation/backup-policy.json", m["files"])
        self.assertEqual(backup.verify(self.store, m["id"]), m)

    def test_preview_and_age_plus_count_floor(self):
        self.set_policy(days=30, keep=2)
        old, middle, newest = [self.snapshot(age) for age in (100, 90, 60)]
        with self.store.lock():
            self.assertEqual(policy.prune_locked(self.store, current_time=self.now), [old])
        self.assertEqual(set(backup.ids(self.store)), {old, middle, newest})
        with self.store.lock():
            self.assertEqual(policy.prune_locked(self.store, current_time=self.now, apply=True), [old])
        self.assertEqual(set(backup.ids(self.store)), {middle, newest})
        recent = self.snapshot(2)
        with self.store.lock():
            self.assertEqual(policy.prune_locked(self.store, current_time=self.now), [middle])
        self.assertIn(recent, backup.ids(self.store))

    def test_recent_backups_are_never_removed_to_meet_count(self):
        self.set_policy(days=30, keep=2)
        for age in (3, 2, 1):
            self.snapshot(age)
        with self.store.lock():
            self.assertEqual(policy.prune_locked(self.store, current_time=self.now, apply=True), [])
        self.assertEqual(len(backup.ids(self.store)), 3)

    def test_corruption_blocks_all_deletion(self):
        self.set_policy(days=30, keep=2)
        names = [self.snapshot(age) for age in (100, 90, 80, 70)]
        (backup.choose(self.store, names[1]) / "data/inventory.ini").write_text("corrupt")
        with self.assertRaisesRegex(ValueError, "checksum"):
            policy.prune(self.store, apply=True)
        self.assertEqual(set(backup.ids(self.store)), set(names))

    def test_another_controller_is_not_pruned(self):
        self.set_policy(days=1, keep=2)
        other = self.home / "other"
        other.mkdir(mode=0o700)
        (other / "inventory.ini").write_text("[ubuntu]\nnode\n")
        (other / "ansible.cfg").write_text("[defaults]\n")
        other_store = core.Store(other)
        with patch.object(core, "now", return_value=(self.now - dt.timedelta(days=100)).isoformat()):
            foreign = backup.create(other_store)["id"]
        for age in (90, 80, 70):
            self.snapshot(age)
        with self.store.lock():
            policy.prune_locked(self.store, current_time=self.now, apply=True)
        self.assertIn(foreign, backup.ids(self.store))
        self.assertEqual(len(backup.ids(self.store)), 3)

    def test_automatic_pruning_requires_explicit_consent(self):
        args = cli.parser().parse_args(["backup", "retention", "--auto", "on"])
        with self.assertRaisesRegex(ValueError, "confirm PRUNE"):
            backup.command(self.store, args)
        args = cli.parser().parse_args(["backup", "retention", "--auto", "on", "--confirm", "PRUNE"])
        backup.command(self.store, args)
        self.assertTrue(policy.policy(self.store)["auto_prune"])
        args = cli.parser().parse_args(["backup", "retention", "--keep", "1", "--confirm", "PRUNE"])
        with self.assertRaises(ValueError):
            backup.command(self.store, args)
        with patch.object(policy, "prune_locked") as prune:
            policy.scheduled(self.store)
            prune.assert_called_once_with(self.store, apply=True)
        self.assertEqual(len(backup.ids(self.store)), 1)

    def test_default_scheduled_run_never_prunes_and_respects_lock(self):
        with patch.object(policy, "prune_locked") as prune:
            self.assertEqual(policy.scheduled(self.store), 0)
            prune.assert_not_called()
        with self.store.lock():
            with self.assertRaisesRegex(ValueError, "Another Sakura"):
                policy.scheduled(self.store)
        self.assertEqual(len(backup.ids(self.store)), 1)

    def test_timer_is_disabled_at_configuration_and_captured_in_backup(self):
        configured = (policy.unit_text(self.store, dict(policy.policy(self.store), time="03:30")), False, False)
        with patch.object(core, "systemctl") as ctl, patch.object(policy, "current_units", side_effect=[(None, False, False), configured]):
            policy.configure_schedule(self.store, "03:30")
            ctl.assert_called_once_with("daemon-reload")
        paths = policy.existing_units(self.store, policy.policy(self.store))
        self.assertIn("OnCalendar=*-*-* 03:30:00 Europe/Warsaw", paths[1].read_text())
        self.assertIn("--scheduled", paths[0].read_text())
        self.assertEqual(set(backup.unit_files(self.store, strict=True)), {policy.SERVICE, policy.TIMER})
        with patch.object(backup, "unit_state", return_value={"LoadState": "loaded", "ActiveState": "inactive", "UnitFileState": "disabled"}):
            m = backup.create(self.store)
            self.assertIn("units/" + policy.TIMER, m["files"])
        paths[0].write_text("foreign unit")
        with self.assertRaisesRegex(ValueError, "changed or foreign"):
            policy.disable_schedule(self.store)

    def test_enable_requires_verified_backup_and_linger(self):
        configured = (policy.unit_text(self.store, dict(policy.policy(self.store), time="02:30")), False, False)
        with patch.object(core, "systemctl"), patch.object(policy, "current_units", side_effect=[(None, False, False), configured]):
            policy.configure_schedule(self.store, "02:30")
        contents = policy.unit_text(self.store, policy.policy(self.store))
        before = (contents, False, False)
        after = (contents, True, True)
        with patch.object(policy, "current_units", return_value=before), patch.object(policy.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="no\n")), patch.object(core, "systemctl") as ctl:
            with self.assertRaisesRegex(ValueError, "linger"):
                policy.enable_schedule(self.store)
            ctl.assert_not_called()
        state = {"LoadState": "loaded", "ActiveState": "inactive", "UnitFileState": "disabled"}
        with patch.object(policy, "current_units", side_effect=[before, after]), patch.object(policy.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="yes\n")), patch.object(core, "systemctl") as ctl, patch.object(backup, "unit_state", return_value=state):
            policy.enable_schedule(self.store)
            self.assertEqual(ctl.call_args_list, [call("enable", policy.TIMER), call("start", policy.TIMER)])
        self.assertEqual(len(backup.ids(self.store)), 1)


    def test_configure_failure_rolls_back_new_units_and_policy(self):
        with patch.object(policy, "current_units", return_value=(None, False, False)), patch.object(core, "systemctl", side_effect=[ValueError("reload failed"), None]):
            with self.assertRaisesRegex(ValueError, "reload failed"):
                policy.configure_schedule(self.store, "03:30")
        self.assertFalse((self.store.base / policy.POLICY).exists())
        self.assertTrue(all(not p.exists() for p in policy.unit_paths()))

    def test_guarded_update_pauses_active_backup_timer(self):
        configured = (policy.unit_text(self.store, dict(policy.policy(self.store), time="02:30")), False, False)
        with patch.object(core, "systemctl"), patch.object(policy, "current_units", side_effect=[(None, False, False), configured]):
            policy.configure_schedule(self.store, "02:30")
        paths = {p.name: p for p in policy.unit_paths()}
        states = {policy.TIMER: "active", policy.SERVICE: "inactive"}
        def state(name):
            return {"LoadState": "loaded", "ActiveState": states[name],
                    "UnitFileState": "enabled" if name == policy.TIMER else "static",
                    "FragmentPath": str(paths[name]), "DropInPaths": "", "NeedDaemonReload": "no"}
        def ctl(action, *names, **kwargs):
            if action == "show":
                return subprocess.CompletedProcess([], 0, "\n".join(
                    f"{k}={v}" for k, v in state(names[0]).items()), "")
            for name in names:
                states[name] = "inactive" if action == "stop" else "active"
        with patch.object(core, "systemctl", side_effect=ctl) as system:
            with backup.paused_timers(self.store):
                self.assertEqual(states[policy.TIMER], "inactive")
            self.assertEqual([c for c in system.call_args_list if c.args[0] != "show"],
                             [call("stop", policy.TIMER), call("start", policy.TIMER)])
            states[policy.SERVICE] = "active"
            with self.assertRaisesRegex(ValueError, "job is running"):
                with backup.paused_timers(self.store):
                    self.fail("Running backup did not block update")


if __name__ == "__main__":
    unittest.main()
