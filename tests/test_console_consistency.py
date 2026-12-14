"""Regression coverage for console consistency and schedule progress."""
import contextlib
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import sakura_console as core
import sakura_cli as cli
import sakura_daily_schedule as daily
import sakura_server_cli as server_cli


class ConsoleConsistencyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "inventory.ini").write_text("[ubuntu]\nnode\n")
        self.store = core.Store(self.root)

    def test_schedule_progress_distinguishes_playbooks_and_saving(self):
        progress = Mock()
        def execute(task, cfg, unattended, **kwargs):
            kwargs["progress"](12, 3, "Gathering Facts")
            return {"task": task, "rc": 0, "events": []}
        with patch.object(self.store, "run_one", side_effect=execute), \
             patch.object(core, "run_status", return_value="OK"), \
             patch.object(self.store, "save_report", return_value={"status": "OK"}):
            self.store.run("daily", unattended=True, progress=progress)
        progress.assert_any_call("Running diagnostyka.yml", 12, 3, "Gathering Facts")
        progress.assert_any_call("Running aktualizacje-audyt-szczegolowy.yml", 12, 3, "Gathering Facts")
        progress.assert_called_with("Saving report and handling email delivery")

    def test_progress_wait_still_times_out(self):
        proc = Mock()
        proc.wait.side_effect = subprocess.TimeoutExpired("ansible", 1)
        with patch.object(core.time, "monotonic", side_effect=[0, 0, 1, 1]):
            with self.assertRaises(subprocess.TimeoutExpired):
                core.wait_with_progress(proc, self.root / "missing", Mock(), timeout=1)

    def test_progress_redraw_error_does_not_interrupt(self):
        ui = Mock()
        ui.frame.side_effect = core.curses.error
        core.schedule_progress(ui, "Enable daily schedule")("Validating")
        ui.frame.side_effect = None
        ui.frame.return_value = (12, 40)
        core.schedule_progress(ui, "Enable daily schedule")("Running audit", 65, 3, "Gathering Facts")
        self.assertIn("Elapsed: 01:05 | Tasks: 3", [c.args[2] for c in ui.put.call_args_list])

    def test_manual_schedule_report_can_be_cancelled_before_execution(self):
        ui = Mock()
        ui.yes.return_value = False
        with patch.object(self.store, "run") as run:
            core.schedule_action(ui, self.store, 0)
        run.assert_not_called()
        detail = ui.yes.call_args.args[1]
        self.assertIn("linux group", detail)
        self.assertIn("ubuntu group", detail)
        self.assertIn("APT metadata", detail)

    def test_config_error_does_not_block_history_tab(self):
        ui = Mock()
        with patch.object(core.Store, "config", side_effect=ValueError("Vault unavailable")), \
             patch.object(core, "tab_menu", side_effect=[
                 (1, 0, None), (2, 0, None), (3, 0, None), (3, 0, False)]) as menu:
            core.console(ui, self.root, [], ["Exit"], lambda: 1, RuntimeError)
        self.assertEqual(menu.call_args_list[2].args[3], ["Configuration unavailable"])
        self.assertEqual(menu.call_args_list[3].args[3], ["Report profiles"])

    def test_history_timestamp_is_local_and_consistent(self):
        report = {"title": "Diagnostics", "status": "OK",
                  "started": "2026-12-11T13:00:00+00:00",
                  "finished": "2026-12-11T13:01:00+00:00",
                  "delivery": {"status": "Nie wysłano"}}
        self.assertEqual(core.report_label(report), core.report_label(report, finished=True))
        self.assertTrue(core.report_label(report).startswith("11.12.2026 14:01:00 CET"))

    def test_schedule_commands_have_help(self):
        text = cli.parser().format_help()
        self.assertIn("run a saved reporting schedule now", text)
        self.assertIn("enable a schedule after an unattended test", text)
        self.assertIn("delete a disabled schedule, keeping its reports", text)

    def test_remote_sudo_pass_local_save_failure_is_warning(self):
        api = Mock()
        api.load.return_value = ("", {}, {"node": {}})
        api.test_host_access.return_value = ("PASS", "PASS (not saved)")
        summary = cli.Summary()
        with patch("sakura_ssh_access.status", return_value=("PASS", "PASS")), \
             contextlib.redirect_stdout(io.StringIO()):
            cli.check_access(self.store, api, {"node"}, summary)
            self.assertEqual(summary.finish(), 2)
            result = server_cli.command(self.store, api, Mock(server_action="test", host="node"))
        self.assertEqual(result, 2)
        self.assertEqual(summary.counts["WARN"], 1)
        self.assertEqual(summary.counts["FAIL"], 0)


if __name__ == "__main__":
    unittest.main()
