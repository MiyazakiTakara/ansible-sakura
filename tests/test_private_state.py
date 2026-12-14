"""Security regressions for private state and scheduled lock contention."""
import importlib.util
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import sakura_console as core
import sakura_jobs as jobs
import sakura_report_lifecycle as life

spec = importlib.util.spec_from_file_location("private_state_inventory", core.REPO / "sakura-inventory.py")
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)


class PrivateStateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "inventory.ini").write_text("[ubuntu]\nnode\n")
        (self.root / "ansible.cfg").write_text("[defaults]\n")
        self.store = core.Store(self.root)

    def test_private_json_rejects_hardlinks_and_unsafe_permissions(self):
        path = self.store.base / "settings.json"
        core.atomic_json(path, {"time": "06:30"})
        other = self.root / "linked"
        os.link(path, other)
        with self.assertRaisesRegex(ValueError, "Unsafe file"):
            self.store.raw_config()
        other.unlink()
        self.assertEqual(self.store.raw_config()["time"], "06:30")
        path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "Unsafe file"):
            self.store.raw_config()

    def test_runner_lock_rejects_symlink_hardlink_fifo_and_wrong_mode(self):
        path = self.store.base / "run.lock"
        outside = self.root / "outside"
        outside.write_text("unchanged")
        outside.chmod(0o600)
        path.symlink_to(outside)
        with self.assertRaises(OSError):
            with self.store.lock():
                self.fail("Followed symlink")
        path.unlink()
        os.link(outside, path)
        with self.assertRaisesRegex(ValueError, "Unsafe controller runner lock"):
            with self.store.lock():
                self.fail("Accepted hardlink")
        path.unlink()
        os.mkfifo(path, 0o600)
        with self.assertRaisesRegex(ValueError, "Unsafe controller runner lock"):
            with self.store.lock():
                self.fail("Accepted FIFO")
        path.unlink()
        path.write_text("")
        path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "Unsafe controller runner lock"):
            with self.store.lock():
                self.fail("Accepted insecure permissions")
        self.assertEqual(outside.read_text(), "unchanged")
        self.assertEqual(path.stat().st_mode & 0o777, 0o644)

    def test_vault_key_rejects_linked_key_or_untrusted_directory(self):
        folder = self.root / "vault"
        folder.mkdir(mode=0o700)
        key = folder / "vault.key"
        key.write_text("synthetic-key\n")
        key.chmod(0o600)
        with patch.object(api, "VAULT_KEY", key):
            self.assertEqual(api.read_vault_key(), "synthetic-key")
            other = folder / "other"
            os.link(key, other)
            with self.assertRaisesRegex(ValueError, "single-link"):
                api.read_vault_key()
            other.unlink()
            folder.chmod(0o755)
            with self.assertRaisesRegex(ValueError, "Unsafe Vault key directory"):
                api.read_vault_key()

    def test_automation_key_rejects_hardlink_before_ssh_keygen(self):
        key = self.root / "key"
        key.write_text("synthetic")
        key.chmod(0o600)
        os.link(key, self.root / "linked")
        with patch.object(core.subprocess, "run") as process:
            with self.assertRaisesRegex(ValueError, "single-link"):
                core.check_key({"ssh_key": str(key)})
            process.assert_not_called()

    def test_unsafe_vault_ciphertext_rejected_before_decrypt(self):
        with patch.object(api, "ROOT", self.root):
            path = api.save_vault("node", "$ANSIBLE_VAULT;1.1;AES256\n123456\n")
            os.link(path, self.root / "linked")
            with patch.object(api, "vault_command") as decrypt:
                with self.assertRaisesRegex(ValueError, "Unsafe Sakura Vault"):
                    api.verify_vault("synthetic")
                decrypt.assert_not_called()

    def test_scheduled_job_changed_during_lock_wait_cannot_execute(self):
        job = {"id": "0123456789ab", "name": "Test", "task": "health",
               "target": "node", "frequency": "daily", "time": "07:00"}
        jobs.save_job(self.store, job)
        started = threading.Event()
        release = threading.Event()
        errors = []

        def run():
            started.set()
            try:
                jobs.run_job(self.store, job, unattended=True, wait_for_lock=2)
            except Exception as exc:
                errors.append(exc)
            finally:
                release.set()

        with patch.object(self.store, "run_one") as execute:
            with self.store.lock():
                thread = threading.Thread(target=run)
                thread.start()
                self.addCleanup(thread.join, 3)
                self.assertTrue(started.wait(1))
                jobs.save_job(self.store, dict(job, target="other"))
            self.assertTrue(release.wait(3))
            self.assertEqual(len(errors), 1)
            self.assertRegex(str(errors[0]), "Schedule changed")
            execute.assert_not_called()
        self.assertEqual(self.store.reports(), [])

    def test_housekeeping_waits_for_runner_lock_and_respects_bound(self):
        with self.store.lock():
            with self.assertRaisesRegex(ValueError, "Another Sakura"):
                life.maintain(self.store, wait_for_lock=0.01)
        with patch.object(self.store, "lock", wraps=self.store.lock) as lock:
            life.maintain(self.store, wait_for_lock=2)
        lock.assert_called_once_with(wait=2)


if __name__ == "__main__":
    unittest.main()
