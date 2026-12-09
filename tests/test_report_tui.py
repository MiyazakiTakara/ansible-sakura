import curses
import unittest
from unittest.mock import MagicMock

from sakura_report_tui import table_columns, host_line, host_detail, report_view
from sakura_report_html import collect
from test_report_html import sample


class ConsoleReportTests(unittest.TestCase):
    def test_widths(self):
        hosts, tasks = collect(sample())
        for width in (27, 35, 60, 68, 75, 92, 130):
            columns = table_columns(tasks, width)
            result = host_line("very-long-example-hostname" * 4, hosts["demo"], tasks, columns)
            self.assertLessEqual(len(result), width)
            self.assertIn("UWAGA", result)
            if width >= 68:
                self.assertIn("3/4", result)
                self.assertIn("Security", dict(columns))
            if width >= 92:
                self.assertIn("■■■■■■■■□□", result)

    def test_host_details(self):
        hosts, tasks = collect(sample())
        detail = host_detail("demo", hosts["demo"], tasks)
        self.assertIn("ssh: active", detail)
        self.assertIn("Wszystkie blokady HOLD: 2", detail)
        self.assertIn("Kandydaci objęci HOLD: 1", detail)

    def test_enter_and_full_details(self):
        ui = MagicMock()
        ui.frame.return_value = (24, 100)
        ui.key.side_effect = ["\n", "d", "\x1b"]
        report_view(ui, sample(), lambda r: "technical details")
        self.assertEqual(ui.message.call_count, 2)
        self.assertIn("Kandydaci APT: 4", ui.message.call_args_list[0].args[1])
        self.assertEqual(ui.message.call_args_list[1].args[1], "technical details")

    def test_scroll_to_last_host(self):
        report = sample()
        for run in report["runs"]:
            original = run["events"][:-1]
            stats = run["events"][-1]["hosts"]["demo"]
            run["events"] = []
            for i in range(60):
                host = f"node-{i:02d}"
                run["events"] += [dict(event, host=host) for event in original]
            run["events"].append({"type": "stats", "hosts": {
                f"node-{i:02d}": dict(stats) for i in range(60)}})
        ui = MagicMock()
        ui.frame.return_value = (20, 80)
        ui.key.side_effect = [curses.KEY_END, "\n", "\x1b"]
        report_view(ui, report, lambda r: "")
        self.assertIn("node-59", ui.message.call_args.args[1])
        self.assertTrue(any("60/60" in str(call.args) for call in ui.put.call_args_list))

    def test_empty_and_resize(self):
        report = sample()
        report["runs"] = [{"task": "audit", "rc": 1, "events": []}]
        ui = MagicMock()
        ui.frame.side_effect = [(8, 20), (20, 40), (20, 40)]
        ui.key.side_effect = [curses.KEY_RESIZE, "\n", "\x1b"]
        report_view(ui, report, lambda r: "")
        self.assertTrue(any("Brak wyników" in str(call.args) for call in ui.put.call_args_list))
        ui.message.assert_not_called()


if __name__ == "__main__":
    unittest.main()
