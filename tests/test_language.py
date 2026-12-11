"""English display regressions; old snapshots and installed playbooks stay compatible."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import yaml
from callback_plugins import sakura_report as callback
from sakura_language import access_label, audit_summary
from sakura_report_html import display_status, display_delivery, display_title

ROOT = Path(__file__).resolve().parents[1]
LEGACY_PLAYBOOKS = (
    "diagnostyka.yml", "aktualizacje-audyt.yml",
    "aktualizacje-pakiety.yml", "aktualizacje-security.yml",
    "aktualizacje-instalacja.yml", "aktualizacje-audyt-szczegolowy.yml",
    "aktualizacje-security-kontrolowane.yml", "restart-kontrolowany.yml",
)


class LanguageTests(unittest.TestCase):
    def test_legacy_display_values(self):
        for old, new in callback.TASK_LABELS.items():
            self.assertEqual(callback.display_task(old), new)
            self.assertEqual(callback.display_task(new), new)
        for old, new in (("Brak", "Missing"), ("Zapisane", "Stored"),
                         ("BLAD", "FAIL"), ("POMIN", "SKIP"),
                         ("BRAK HASLA", "NO PASSWORD"),
                         ("BLAD PLIKU", "FILE ERROR"),
                         ("BLAD (not saved)", "FAIL (not saved)")):
            self.assertEqual(access_label(old), new)
        self.assertEqual(display_status("BŁĄD"), "ERROR")
        self.assertEqual(display_status("OSTRZEŻENIE"), "WARNING")
        self.assertEqual(display_delivery("Wysłano"), "Sent")
        self.assertEqual(display_delivery("Nie wysłano"), "Not sent")
        self.assertEqual(display_title("Raport dzienny"), "Daily report")
        self.assertEqual(display_title("My own report"), "My own report")
        summary = audit_summary({"kandydaci": 3, "symulacja_upgrade": 2})
        self.assertIn("APT candidates=3", summary)
        self.assertIn("Planned upgrades=2", summary)
        self.assertNotIn("kandydaci", summary)

    def test_maintenance_payloads_keep_identical_events(self):
        cases = [
            ({"Symulacja": True, "Wymagany_restart": False},
             {"Preview": True, "Reboot_required": False}),
            ({"Tryb": "INSTALACJA", "Wymagany_restart": True},
             {"Mode": "INSTALL", "Reboot_required": True}),
            ({"Restart_wykonany": True, "Restart_wymagany_przed": True,
              "Restart_wymagany_po": False, "Czas_restartu_s": 9,
              "Uslugi_kontrolowane": ["ssh.service"],
              "Bledy_uslug_przed": [], "Bledy_uslug_po": []},
             {"Reboot_performed": True, "Reboot_required_before": True,
              "Reboot_required_after": False, "Reboot_seconds": 9,
              "Checked_services": ["ssh.service"],
              "Failed_services_before": [], "Failed_services_after": []}),
        ]
        for old, new in cases:
            self.assertIsNotNone(callback.maintenance_event(old))
            self.assertEqual(callback.maintenance_event(old), callback.maintenance_event(new))
        self.assertIsNone(callback.maintenance_event({"Preview": "yes", "Reboot_required": False}))

    def test_health_and_summary_callbacks_accept_both_versions(self):
        cb = callback.CallbackModule()
        cb.record = Mock()
        for name, payload, expected in (
                ("Raport", {"Zajetosc_root": "45%", "Ostrzezenie": False}, "health"),
                ("Report", {"Root_usage": "45%", "Warning": False}, "health"),
                ("Podsumowanie", {"Symulacja": True, "Wymagany_restart": False}, "maintenance"),
                ("Summary", {"Preview": True, "Reboot_required": False}, "maintenance")):
            result = SimpleNamespace(_result={"msg": payload},
                _host=SimpleNamespace(get_name=lambda: "test"),
                _task=SimpleNamespace(no_log=False, get_name=lambda: name))
            cb.v2_runner_on_ok(result)
            self.assertEqual(cb.record.call_args.args[0]["type"], expected)
        self.assertEqual(cb.record.call_args_list[0], cb.record.call_args_list[1])
        self.assertEqual(cb.record.call_args_list[2], cb.record.call_args_list[3])

    def test_legacy_task_progress_is_translated(self):
        cb = callback.CallbackModule()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "progress.json"
            with patch.dict("os.environ", {"SAKURA_PROGRESS_FILE": str(path)}):
                cb.v2_playbook_on_task_start(SimpleNamespace(name="Raport", no_log=False), False)
                self.assertEqual(json.loads(path.read_text())["task"], "Report")
                cb.v2_playbook_on_task_start(SimpleNamespace(name="Raport", no_log=True), False)
                self.assertEqual(json.loads(path.read_text())["task"], "Task details hidden")

    def test_repository_playbook_task_names(self):
        def walk(data):
            if isinstance(data, dict):
                if isinstance(data.get("name"), str):
                    self.assertNotIn(data["name"], callback.TASK_LABELS)
                for value in data.values():
                    walk(value)
            elif isinstance(data, list):
                for value in data:
                    walk(value)
        for filename in LEGACY_PLAYBOOKS:
            with self.subTest(filename=filename):
                walk(yaml.safe_load((ROOT / "playbooks" / filename).read_text()))
        installer = (ROOT / "install.sh").read_text()
        for phrase in ("Uruchom jako", "Gotowe:", "Dane pozostaja", "Nie obsluguje", "Pomijam"):
            self.assertNotIn(phrase, installer)


if __name__ == "__main__":
    unittest.main()
