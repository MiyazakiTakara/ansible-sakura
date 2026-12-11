"""History isolation and independent execution/delivery status regressions."""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import sakura_cli as cli
import sakura_console as core
import sakura_playbooks as pb


class HistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "inventory.ini").write_text("[ubuntu]\nnode\n")
        self.store = core.Store(self.root)

    def report(self, delivery="Nie wysłano"):
        return {"title": "Diagnostyka", "started": "2026-12-11T09:00:00+00:00",
                "finished": "2026-12-11T09:00:01+00:00", "status": "OK",
                "delivery": {"status": delivery}, "runs": [
                    {"task": "health", "rc": 0, "events": [
                        {"type": "health", "host": "node", "root": 20, "warning": False},
                        {"type": "service", "host": "node", "status": "ssh: active"},
                        {"type": "stats", "hosts": {"node": {"ok": 4, "failures": 0}}}]}]}

    def write(self, name, report):
        path = self.store.history / name
        core.atomic_json(path, report)
        return path

    def cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = cli.main(self.root, Mock(), list(args))
        return rc, out.getvalue()

    def test_mail_status_is_distinct_from_execution(self):
        for saved, display in (("Wysłano", "Sent"), ("Nie wysłano", "Not sent"),
                               ("Błąd wysyłki: OSError", "Delivery failed: OSError")):
            with self.subTest(saved=saved):
                report = self.report(saved)
                text = core.render(report)
                self.assertIn("Result: OK", text)
                self.assertIn("Mail: " + display, text)
                self.assertNotIn("Mail:", core.render(report, include_delivery=False))

    def test_cli_run_mail_failure_keeps_exit_contract(self):
        with patch.object(pb, "manual_scope", return_value={"node"}), \
             patch.object(pb, "run_manual", return_value=self.report("Błąd wysyłki: OSError")):
            rc, text = self.cli("run", "diagnostyka.yml", "--target", "node", "--mail")
        self.assertEqual(rc, 1)
        self.assertIn("Result: OK", text)
        self.assertIn("Mail: Delivery failed: OSError", text)

    def test_cli_history_continues_after_corrupt_report(self):
        good = self.write("20261211T090000-000000000001.json", self.report())
        broken = self.store.history / "20261211T100000-000000000002.json"
        core.atomic_text(broken, "{invalid")
        before = {p: p.read_bytes() for p in (good, broken)}
        rc, text = self.cli("history")
        self.assertEqual(rc, 1)
        self.assertIn("Unreadable report: " + broken.name, text)
        self.assertIn("Diagnostics | OK | Not sent", text)
        self.assertIn("Unreadable reports: 1. Files retained.", text)
        self.assertEqual(before, {p: p.read_bytes() for p in (good, broken)})

    def test_latest_never_falls_back_to_older_report(self):
        self.write("20261211T090000-000000000001.json", self.report())
        broken = self.write("20261211T100000-000000000002.json", {"title": "Incomplete"})
        with self.assertRaisesRegex(ValueError, "Unreadable report: " + broken.name):
            self.cli("report", "--latest")

    def test_valid_legacy_report_can_be_viewed_without_rewriting(self):
        path = self.write("legacy.json", self.report("Wysłano"))
        before = path.read_bytes()
        rc, text = self.cli("report", "--latest")
        self.assertEqual(rc, 0)
        self.assertIn("Mail: Sent", text)
        self.assertEqual(path.read_bytes(), before)

    def test_invalid_envelope_and_permissions_are_isolated(self):
        for invalid in ([], {"title": "partial"}, {**self.report(), "delivery": None},
                        {**self.report(), "runs": [None]}, {**self.report(), "started": "invalid"}):
            with self.subTest(invalid=invalid):
                path = self.write("broken.json", invalid)
                self.assertEqual(core.history_entry(self.store, path),
                                 ("Unreadable report: broken.json", False))
        path = self.write("unsafe.json", self.report())
        path.chmod(0o644)
        self.assertFalse(core.history_entry(self.store, path)[1])

    def test_disappearing_entry_does_not_open_a_menu(self):
        path = self.write("vanished.json", self.report())
        self.assertTrue(core.history_entry(self.store, path)[1])
        path.unlink()
        ui = Mock()
        core.history_action(ui, self.store, path)
        ui.menu.assert_not_called()
        self.assertEqual(ui.message.call_args.args[0], "Report unavailable")

    def test_nested_render_error_is_reported_without_rewrite_or_mail(self):
        report = self.report()
        del report["runs"][0]["events"][0]["root"]
        path = self.write("broken-event.json", report)
        before = path.read_bytes()
        ui = Mock()
        with patch.object(core, "send_mail") as mail:
            core.history_action(ui, self.store, path)
            with self.assertRaisesRegex(ValueError, "Unreadable report"):
                self.store.resend(path)
        ui.menu.assert_not_called()
        mail.assert_not_called()
        self.assertEqual(before, path.read_bytes())

    def test_tui_history_keeps_other_entries_selectable(self):
        good = self.write("20261211T090000-000000000001.json", self.report())
        broken = self.write("20261211T100000-000000000002.json", {})
        ui = Mock()
        with patch.object(core, "tab_menu", side_effect=[(3, 0, None), (3, 2, True), (3, 0, False)]) as tabs, \
             patch.object(core, "history_action") as action:
            core.console(ui, self.root, [], ["Exit"], lambda: 1, RuntimeError)
        options = tabs.call_args_list[1].args[3]
        self.assertIn("Unreadable report: " + broken.name, options[1])
        self.assertIn("Diagnostics", options[2])
        self.assertEqual(action.call_args.args[2], good)

    def test_mail_payload_excludes_inflight_delivery_status(self):
        path = self.write("mail.json", self.report())
        with patch.object(core, "send_mail") as send:
            self.assertEqual(self.store.resend(path), "Wysłano")
        body = send.call_args.args[2]
        self.assertNotIn("InterruptedAttempt", body)
        self.assertNotIn("Mail:", body)
        self.assertIn("Mail: Sent", core.render(self.store.load_report(path)))

    def test_empty_history_is_explicit(self):
        rc, text = self.cli("history")
        self.assertEqual(rc, 0)
        self.assertIn("No saved reports.", text)


if __name__ == "__main__":
    unittest.main()
