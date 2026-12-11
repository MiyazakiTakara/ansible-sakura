"""Daily schedule activation safety, including rollback of existing timer state."""
import contextlib
import hashlib
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import sakura_console as core
import sakura_daily_schedule as daily


class FakeSystemd:
    """Simulate loaded unit state and one-shot failures without touching systemd."""
    def __init__(self, store):
        self.store = store
        self.active = False
        self.enabled = False
        self.service_active = False
        self.fail_once = None
        self.dropin = ""
        self.calls = []

    def __call__(self, *args, check=True):
        self.calls.append(args)
        action = args[0]
        if self.fail_once == action:
            self.fail_once = None
            raise ValueError("Synthetic systemd failure")
        if action == "show":
            service, timer = daily.paths()
            path = service if args[1] == daily.SERVICE else timer
            present = path.exists()
            active = self.service_active if path == service else self.active
            state = {"LoadState": "loaded" if present else "not-found",
                     "ActiveState": "active" if active else "inactive",
                     "UnitFileState": ("static" if path == service else
                                       "enabled" if self.enabled else "disabled") if present else "",
                     "FragmentPath": str(path) if present else "",
                     "DropInPaths": self.dropin if present else "",
                     "NeedDaemonReload": "no"}
            return subprocess.CompletedProcess(args, 0 if present else 1,
                                               "\n".join(f"{k}={v}" for k, v in state.items()), "")
        if action == "enable":
            self.enabled = True
        elif action == "disable":
            self.enabled = False
            if "--now" in args:
                self.active = False
        elif action in ("restart", "start"):
            self.active = True
        elif action == "stop":
            self.active = False
        elif action != "daemon-reload":
            raise AssertionError(args)
        return subprocess.CompletedProcess(args, 0, "", "")


class DailyScheduleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "inventory.ini").write_text("[ubuntu]\nnode\n[linux:children]\nubuntu\n")
        (self.root / "ansible.cfg").write_text("[defaults]\n")
        self.store = core.Store(self.root)
        self.systemd = FakeSystemd(self.store)
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(Path, "home", return_value=self.root))
        self.stack.enter_context(patch.object(core, "systemctl", side_effect=self.systemd))
        self.stack.enter_context(patch.object(daily.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 0, "yes\n", "")))
        self.cfg = {**core.DEFAULTS, "time": "07:15"}
        self.scope = {"health": {"node", "other"}, "audit": {"node"}}
        self.tested = (self.cfg, b"key", b"inventory", b"config", self.scope)
        self.report = {"status": "OK", "runs": [
            {"task": name, "rc": 0, "events": [{"type": "stats", "hosts":
                {host: {"ok": 4} for host in sorted(hosts)}}]}
            for name, hosts in self.scope.items()]}

    def activate(self, snapshots=None, report=None):
        with patch.object(daily, "snapshot", side_effect=snapshots or [self.tested, self.tested]), \
             patch.object(self.store, "run", return_value=report if report is not None else self.report):
            daily.enable(self.store)

    def old_timer(self, active=True, enabled=True):
        core.install_timer(self.store, {"time": "06:30"})
        self.systemd.active, self.systemd.enabled = active, enabled
        return daily.current_units(self.store)

    def test_new_daily_timer_verified(self):
        self.activate()
        self.assertEqual(daily.current_units(self.store), (core.daily_unit_text(self.store, self.cfg), True, True))

    def test_existing_timer_reconfigured_without_renaming(self):
        self.old_timer()
        self.activate()
        self.assertIn("07:15:00 Europe/Warsaw", daily.paths()[1].read_text())
        self.assertTrue(self.systemd.active and self.systemd.enabled)

    def test_changed_config_key_inventory_or_scope_rejected(self):
        before = self.old_timer()
        for index, value in ((0, {**self.cfg, "time": "08:00"}), (1, b"new key"),
                             (2, b"new inventory"), (3, b"new config"),
                             (4, {"health": {"node"}, "audit": {"node"}})):
            changed = list(self.tested)
            changed[index] = value
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, "changed"):
                self.activate([self.tested, tuple(changed)])
            self.assertEqual(daily.current_units(self.store), before)

    def test_incomplete_scope_refuses_activation(self):
        before = self.old_timer()
        report = {"status": "OK", "runs": [
            {"task": "health", "rc": 0, "events": [{"type": "stats", "hosts": {"node": {}}}]},
            self.report["runs"][1]]}
        with self.assertRaisesRegex(ValueError, "expected hosts"):
            self.activate(report=report)
        self.assertEqual(daily.current_units(self.store), before)

    def test_failed_unattended_report_preserves_timer(self):
        before = self.old_timer()
        with self.assertRaisesRegex(ValueError, "Unattended test failed"):
            self.activate(report={**self.report, "status": "ERROR"})
        self.assertEqual(daily.current_units(self.store), before)

    def test_failure_restores_active_previous_timer(self):
        for action in ("daemon-reload", "enable", "restart"):
            with self.subTest(action=action):
                before = self.old_timer()
                self.systemd.fail_once = action
                with self.assertRaisesRegex(ValueError, "Synthetic systemd failure"):
                    self.activate()
                self.assertEqual(daily.current_units(self.store), before)

    def test_failure_restores_disabled_previous_timer(self):
        before = self.old_timer(active=False, enabled=False)
        self.systemd.fail_once = "restart"
        with self.assertRaisesRegex(ValueError, "Synthetic"):
            self.activate()
        self.assertEqual(daily.current_units(self.store), before)

    def test_failure_removes_new_unit_pair(self):
        self.systemd.fail_once = "restart"
        with self.assertRaisesRegex(ValueError, "Synthetic"):
            self.activate()
        self.assertEqual(daily.current_units(self.store), (None, False, False))
        self.assertTrue(all(not p.exists() for p in daily.paths()))

    def test_foreign_root_and_dropins_are_rejected(self):
        self.old_timer()
        self.systemd.dropin = "/tmp/override.conf"
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            self.activate()
        self.systemd.dropin = ""
        daily.paths()[0].write_text(daily.paths()[0].read_text().replace(str(self.root), "/foreign"))
        with self.assertRaisesRegex(ValueError, "foreign"):
            self.activate()

    def test_running_daily_service_blocks_activation(self):
        self.old_timer()
        self.systemd.service_active = True
        with self.assertRaisesRegex(ValueError, "running"):
            self.activate()

    def test_disable_verified_and_service_not_stopped(self):
        self.old_timer()
        self.systemd.service_active = True
        daily.disable(self.store)
        self.assertTrue(self.systemd.service_active)
        self.assertFalse(self.systemd.active or self.systemd.enabled)
        self.assertNotIn(("stop", daily.SERVICE), self.systemd.calls)

    def test_activation_commands_hold_runner_lock(self):
        original = self.systemd.__call__
        def systemctl(*args, **kwargs):
            if args[0] in ("enable", "restart"):
                with self.assertRaisesRegex(ValueError, "Another Sakura"):
                    with self.store.lock():
                        self.fail("Activation did not hold the controller lock")
            return original(*args, **kwargs)
        with patch.object(core, "systemctl", side_effect=systemctl):
            self.activate()

    def test_snapshot_compares_per_playbook_scope_and_effective_inventory(self):
        key = self.root / "key"
        key.write_bytes(b"synthetic-key")
        def inventory(store, *args):
            if args[0] == "ansible-inventory":
                return '{"_meta":{"hostvars":{"node":{"ansible_host":"192.0.2.1"}}}}'
            if args[-2].endswith("diagnostyka.yml"):
                return "  hosts (2):\n    node\n    other\n"
            return "  hosts (1):\n    node\n"
        with patch.object(core, "check_key", return_value=key), \
             patch.object(daily, "inventory_command", side_effect=inventory):
            snapshot = daily.snapshot(self.store)
        self.assertEqual(snapshot[1], hashlib.sha256(b"synthetic-key").digest())
        self.assertEqual(snapshot[-1], self.scope)

    def test_bounded_wait_allows_timer_runner_to_obtain_lock(self):
        locked = threading.Event()
        release = threading.Event()
        def hold():
            with self.store.lock():
                locked.set()
                release.wait(5)
        thread = threading.Thread(target=hold)
        thread.start()
        self.addCleanup(thread.join, 6)
        self.addCleanup(release.set)
        self.assertTrue(locked.wait(2))
        with self.assertRaisesRegex(ValueError, "Another Sakura"):
            with self.store.lock(wait=0.01):
                self.fail("Contended lock acquired")
        release.set()
        with self.store.lock(wait=2):
            pass


if __name__ == "__main__":
    unittest.main()
