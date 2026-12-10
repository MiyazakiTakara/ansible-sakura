import contextlib
import datetime as dt
import io
import json
from pathlib import Path
import shutil
import smtplib
import tempfile
import unittest
from unittest.mock import patch

import sakura_console as core
import sakura_cli as cli
import sakura_smtp_vault as vault
import sakura_report_lifecycle as life


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "inventory.ini").write_text("[ubuntu]\nnode\n")
        (self.root / "ansible.cfg").write_text("[defaults]\n")
        self.store = core.Store(self.root)
        self.cfg = {**self.store.config(), "smtp_host": "mail.example.invalid",
                    "sender": "reports@example.invalid", "recipients": "admin@example.invalid"}
        self.at = dt.datetime(2026, 12, 10, 12, tzinfo=dt.timezone.utc)

    def report(self, n=0, delivery="Nie wysłano", days=90):
        when = self.at - dt.timedelta(days=days, seconds=n)
        path = self.store.history / (when.strftime("%Y%m%dT%H%M%S") + f"-{n:012x}.json")
        report = {"title": "Test", "started": when.isoformat(), "finished": when.isoformat(),
                  "status": "OK", "runs": [], "delivery": {"status": delivery}}
        core.atomic_json(path, report)
        return path, report

    @unittest.skipUnless(shutil.which("ansible-vault"), "Ansible Vault not installed")
    def test_real_vault_migration_and_reuse(self):
        directory = self.root / ".config" / "sakura-inventory"
        directory.mkdir(parents=True, mode=0o700)
        key = directory / "vault.key"
        key.write_text("test-only-vault-key\n")
        key.chmod(0o600)
        cfg = {**self.cfg, "smtp_user": "reports", "smtp_password": "test-only-smtp-password"}
        path = self.store.base / "settings.json"
        core.atomic_json(path, cfg)
        with patch.object(Path, "home", return_value=self.root), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(self.root, None, ["housekeeping", "migrate-smtp"]), 0)
            first = self.store.raw_config()
            self.assertEqual(vault.storage_state(first), "vault")
            self.assertNotIn("smtp_password", first)
            self.assertEqual(self.store.config(), cfg)
            self.store.save(self.store.config())
            self.assertEqual(self.store.raw_config(), first)
            self.assertEqual(cli.main(self.root, None, ["housekeeping", "status"]), 0)
        self.assertNotIn("test-only-smtp-password", path.read_text())
        self.assertNotIn("test-only-smtp-password", out.getvalue())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_migration_failure_leaves_original_settings(self):
        cfg = {**self.cfg, "smtp_password": "legacy-test-password"}
        path = self.store.base / "settings.json"
        core.atomic_json(path, cfg)
        original = path.read_bytes()
        with patch.object(vault, "encrypt", side_effect=ValueError("Vault failed")):
            with self.assertRaises(ValueError):
                cli.main(self.root, None, ["housekeeping", "migrate-smtp"])
        self.assertEqual(path.read_bytes(), original)

    def test_no_retry_after_submission_or_partial_recipient_failure(self):
        with patch.object(core.smtplib, "SMTP", side_effect=ConnectionRefusedError()):
            with self.assertRaises(life.RetryableMailError):
                core.send_mail(self.cfg, "subject", "body")
        with patch.object(core.smtplib, "SMTP") as smtp:
            client = smtp.return_value
            client.send_message.side_effect = smtplib.SMTPServerDisconnected("uncertain")
            with self.assertRaises(smtplib.SMTPServerDisconnected):
                core.send_mail(self.cfg, "subject", "body")
            client.send_message.side_effect = None
            client.send_message.return_value = {"admin@example.invalid": (450, b"temporary")}
            with self.assertRaises(ValueError):
                core.send_mail(self.cfg, "subject", "body")

    def test_retry_policy_backoff_bound_and_recipient_change(self):
        cfg = {**self.cfg, "smtp_auto_retry": True}
        path, report = self.report()
        with patch.object(life, "utcnow", return_value=self.at), \
             patch.object(core, "send_mail", side_effect=life.RetryableMailError("redacted")):
            self.store.deliver(path, report, cfg)
        report = self.store.load_report(path)
        self.assertTrue(report["delivery"]["retryable"])
        self.assertFalse(life.retry_due(report, cfg, self.at))
        due = self.at + dt.timedelta(minutes=15)
        self.assertTrue(life.retry_due(report, cfg, due))
        self.assertFalse(life.retry_due(report, {**cfg, "recipients": "other@example.invalid"}, due))
        self.assertFalse(life.retry_due(report, {**cfg, "smtp_auto_retry": False}, due))
        with patch.object(core, "send_mail", side_effect=life.RetryableMailError("redacted")), \
             patch.object(life, "utcnow", return_value=due):
            for _ in range(3):
                self.store.deliver(path, self.store.load_report(path), cfg, retry=True)
        report = self.store.load_report(path)
        self.assertEqual(report["delivery"]["attempts"], 4)
        self.assertFalse(report["delivery"]["retryable"])
        self.assertFalse(life.retry_due(report, cfg, due + dt.timedelta(days=10)))

    def test_interrupted_submission_is_not_queued(self):
        cfg = {**self.cfg, "smtp_auto_retry": True}
        path, report = self.report()
        with patch.object(core, "send_mail", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.store.deliver(path, report, cfg)
        saved = self.store.load_report(path)
        self.assertIn("InterruptedAttempt", saved["delivery"]["status"])
        self.assertFalse(life.retry_due(saved, cfg, self.at + dt.timedelta(days=1)))

    def test_retention_opt_in_keeps_recent_count_and_failed_mail(self):
        paths = [self.report(n)[0] for n in range(25)]
        failed, _ = self.report(26, "Błąd wysyłki: RetryableMailError")
        corrupt = self.store.history / "20260101T000000-000000000099.json"
        core.atomic_text(corrupt, "not json")
        symlink = self.store.history / "20260101T000000-000000000098.json"
        symlink.symlink_to(paths[0])
        rows, skipped = life.report_rows(self.store)
        self.assertEqual(skipped, 2)
        self.assertEqual(life.prune_candidates(self.cfg, rows, self.at), [])
        cfg = {**self.cfg, "report_retention_days": 30}
        candidates = life.prune_candidates(cfg, rows, self.at)
        self.assertEqual(len(candidates), 5)
        self.assertNotIn(failed, candidates)
        self.assertEqual(life.prune_locked(cfg, rows, self.at), 5)
        self.assertTrue(all(path.exists() for path in paths))
        self.assertEqual(life.prune_locked(cfg, rows, self.at, apply=True), 5)
        self.assertTrue(failed.exists() and corrupt.exists() and symlink.is_symlink())
        self.assertEqual(sum(path.exists() for path in paths), 20)

    def test_automatic_retry_only_bounded_due_reports(self):
        cfg = {**self.cfg, "smtp_auto_retry": True}
        for n in range(5):
            path, report = self.report(n)
            report["delivery"] = {"status": "Błąd wysyłki: RetryableMailError",
                                  "retryable": True, "attempts": 1,
                                  "fingerprint": life.fingerprint(cfg),
                                  "retry_after": self.at.isoformat()}
            core.atomic_json(path, report)
        rows, _ = life.report_rows(self.store)
        with patch.object(core, "send_mail") as send:
            attempted, sent = life.retry_locked(self.store, cfg, rows, self.at)
        self.assertEqual((attempted, sent), (3, 3))
        self.assertEqual(send.call_count, 3)

    def test_cli_policy_does_not_prune_or_send_until_requested(self):
        path, _ = self.report()
        with contextlib.redirect_stdout(io.StringIO()), patch.object(core, "send_mail") as send:
            self.assertEqual(cli.main(self.root, None, ["housekeeping", "configure",
                "--retention-days", "90", "--keep-latest", "50", "--retry", "on"]), 0)
            self.assertEqual(cli.main(self.root, None, ["housekeeping", "prune"]), 0)
            with self.assertRaises(ValueError):
                cli.main(self.root, None, ["housekeeping", "prune", "--apply"])
            with self.assertRaises(ValueError):
                cli.main(self.root, None, ["housekeeping", "configure", "--retention-days", "1"])
            send.assert_not_called()
        self.assertTrue(path.exists())
        self.assertEqual(self.store.config()["report_retention_days"], 90)

    def test_scheduled_housekeeping_retries_only_when_enabled(self):
        path, report = self.report()
        cfg = {**self.cfg, "smtp_auto_retry": True}
        report["delivery"] = {"status": "Błąd wysyłki: RetryableMailError",
                              "retryable": True, "attempts": 1,
                              "fingerprint": life.fingerprint(cfg),
                              "retry_after": self.at.isoformat()}
        core.atomic_json(path, report)
        self.store.save(self.cfg)
        with patch.object(core, "send_mail") as mail, \
             patch.object(life, "utcnow", return_value=self.at), contextlib.redirect_stdout(io.StringIO()):
            life.maintain(self.store)
            mail.assert_not_called()
            self.store.save(cfg)
            life.maintain(self.store)
            mail.assert_called_once()
        self.assertEqual(self.store.load_report(path)["delivery"]["status"], "Wysłano")
