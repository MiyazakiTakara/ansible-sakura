"""Custom schedule guards use disposable files and a simulated systemd."""
import contextlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import sakura_console as core
import sakura_custom_schedule as custom
import sakura_jobs as jobs


class CustomScheduleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "inventory.ini").write_text("[ubuntu]\nnode\n")
        (self.root / "ansible.cfg").write_text("[defaults]\n")
        self.store = core.Store(self.root)
        self.job = {"id": "0123456789ab", "name": "Test", "task": "health",
                    "target": "node", "frequency": "daily", "time": "07:00"}
        jobs.save_job(self.store, self.job)
        self.active = self.enabled = False
        self.dropin = ""
        self.fail_once = None
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(Path, "home", return_value=self.root))
        self.stack.enter_context(patch.object(core, "systemctl", side_effect=self.systemctl))
        self.stack.enter_context(patch.object(jobs.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 0, "yes\n", "")))
        self.report = {"status": "OK", "runs": [{"task": "health", "rc": 0,
            "events": [{"type": "stats", "hosts": {"node": {"ok": 4}}}]}]}
        self.tested = ({"ssh_key": "/test"}, b"key", b"inventory", b"config")

    def systemctl(self, action, *args, check=True):
        if self.fail_once == action:
            self.fail_once = None
            raise ValueError("Synthetic systemd failure")
        if action == "show":
            path = self.root / ".config/systemd/user" / args[0]
            is_timer = path.suffix == ".timer"
            present = path.exists()
            state = {"LoadState": "loaded" if present else "not-found",
                     "ActiveState": "active" if is_timer and self.active else "inactive",
                     "UnitFileState": ("enabled" if self.enabled else "disabled") if is_timer else "static",
                     "FragmentPath": str(path) if present else "",
                     "DropInPaths": self.dropin, "NeedDaemonReload": "no"}
            return subprocess.CompletedProcess([], 0 if present else 1,
                "\n".join(f"{key}={value}" for key, value in state.items()), "")
        if action == "enable":
            self.enabled = True
        elif action == "disable":
            self.enabled = False
            if "--now" in args:
                self.active = False
        elif action == "start":
            self.active = True
        elif action == "stop":
            self.active = False
        elif action != "daemon-reload":
            raise AssertionError(action)
        return subprocess.CompletedProcess([], 0, "", "")

    def enable(self, snapshots=None, report=None):
        with patch.object(custom, "snapshot", side_effect=snapshots or [self.tested, self.tested]), \
             patch.object(jobs, "selected_hosts", return_value={"node"}), \
             patch.object(jobs, "run_job", return_value=self.report if report is None else report):
            jobs.enable_job(self.store, self.job)

    def test_new_schedule_verified(self):
        self.enable()
        self.assertEqual(custom.current_units(self.store, self.job),
                         (jobs.unit_text(self.store, self.job), True, True))

    def test_disabled_old_time_can_be_replaced(self):
        jobs.install_job(self.store, dict(self.job, time="06:00", frequency="weekly"))
        self.enable()
        self.assertIn("07:00:00 Europe/Warsaw", jobs.unit_paths(self.job)[1].read_text())
        self.assertTrue(self.active and self.enabled)

    def test_changed_configuration_rejected(self):
        for index in range(4):
            changed = list(self.tested)
            changed[index] = "changed"
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, "changed"):
                self.enable([self.tested, tuple(changed)])
            self.assertEqual(custom.current_units(self.store, self.job), (None, False, False))

    def test_invalid_execution_coverage_rejected(self):
        for report in ({"status": "OK", "runs": []},
                       {"status": "OK", "runs": [{"task": "health", "rc": 1,
                            "events": self.report["runs"][0]["events"]}]},
                       {"status": "OK", "runs": [{"task": "health", "rc": 0, "events": [
                            {"type": "stats", "hosts": {"other": {}}}]}]}):
            with self.subTest(report=report), self.assertRaisesRegex(ValueError, "Unattended test"):
                self.enable(report=report)
            self.assertEqual(custom.current_units(self.store, self.job), (None, False, False))

    def test_new_activation_failure_removes_pair(self):
        for action in ("daemon-reload", "enable", "start"):
            self.fail_once = action
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "Synthetic"):
                self.enable()
            self.assertEqual(custom.current_units(self.store, self.job), (None, False, False))

    def test_activation_failure_restores_old_disabled_pair(self):
        jobs.install_job(self.store, dict(self.job, time="06:00"))
        previous = custom.current_units(self.store, self.job)
        self.fail_once = "start"
        with self.assertRaisesRegex(ValueError, "Synthetic"):
            self.enable()
        self.assertEqual(custom.current_units(self.store, self.job), previous)

    def test_foreign_service_and_dropin_rejected(self):
        jobs.install_job(self.store, self.job)
        self.dropin = "/tmp/override.conf"
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            self.enable()
        self.dropin = ""
        service = jobs.unit_paths(self.job)[0]
        service.write_text(service.read_text().replace(str(self.root), "/foreign"))
        before = service.read_bytes()
        with self.assertRaisesRegex(ValueError, "foreign"):
            self.enable()
        self.assertEqual(service.read_bytes(), before)

    def test_disable_verified_and_idempotent(self):
        self.enable()
        custom.disable(self.store, self.job)
        self.assertEqual(custom.current_units(self.store, self.job),
                         (jobs.unit_text(self.store, self.job), False, False))
        custom.disable(self.store, self.job)

    def test_snapshot_uses_effective_host_variables_and_key(self):
        key = self.root / "key"
        key.write_bytes(b"synthetic")
        key.chmod(0o600)
        with patch.object(core, "check_key", return_value=key), \
             patch.object(jobs, "inventory_command", side_effect=[
                 '{"_meta":{"hostvars":{"node":{"ansible_host":"192.0.2.1"}}}}',
                 '{"_meta":{"hostvars":{"node":{"ansible_host":"192.0.2.2"}}}}']):
            first, second = custom.snapshot(self.store), custom.snapshot(self.store)
        self.assertNotEqual(first, second)
        self.assertEqual(first[:2], second[:2])
        self.assertEqual(first[3], second[3])


if __name__ == "__main__":
    unittest.main()
