import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock

import sakura_console as console


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "inventory.ini").write_text("[ubuntu]\n")
        self.store = console.Store(self.root)

    def test_config_private_and_roundtrip(self):
        cfg = self.store.config()
        cfg["smtp_password"] = "not-a-real-password"
        ciphertext = "$ANSIBLE_VAULT;1.1;AES256\n123456"
        with patch.object(console.smtp_vault, "encrypt", return_value=ciphertext) as encrypt, \
             patch.object(console.smtp_vault, "decrypt", return_value=cfg["smtp_password"]):
            self.store.save(cfg)
            self.assertEqual(self.store.config(), cfg)
            encrypt.assert_called_once_with(self.store, "not-a-real-password")
        self.assertNotIn("not-a-real-password", (self.store.base / "settings.json").read_text())
        self.assertEqual(self.store.raw_config()["smtp_password_vault"], ciphertext)
        self.assertEqual((self.store.base / "settings.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.store.base.stat().st_mode & 0o777, 0o700)

    def test_insecure_settings_rejected(self):
        self.store.save(self.store.config())
        (self.store.base / "settings.json").chmod(0o644)
        with self.assertRaises(ValueError):
            self.store.config()

    def test_time_and_recipients(self):
        self.assertEqual(console.valid_time("06:30"), "06:30")
        for value in ("24:00", "6:30", "06:60", "06:30\nOnCalendar=hourly"):
            with self.assertRaises(ValueError):
                console.valid_time(value)
        self.assertEqual(console.recipients("a@example.test,b@example.test"), ["a@example.test","b@example.test"])
        with self.assertRaises(ValueError):
            console.recipients("a@example.test\nBcc: other@example.test")

    def test_lock(self):
        with self.store.lock():
            with self.assertRaises(ValueError):
                with self.store.lock():
                    self.fail("Concurrent lock acquired")

    def health_run(self, warning=False):
        return {"task": "health", "rc": 0, "events": [
            {"type": "health", "host": "demo", "root": 80 if warning else 30, "warning": warning},
            {"type": "service", "host": "demo", "status": "ssh: active"},
            {"type": "service", "host": "demo", "status": "cron: active"},
            {"type": "service", "host": "demo", "status": "systemd-journald: active"},
            {"type": "stats", "hosts": {"demo": {"ok": 4, "failures": 0, "unreachable": 0}}}
        ]}

    def test_result_status(self):
        self.assertEqual(console.run_status([self.health_run()]), "OK")
        self.assertEqual(console.run_status([self.health_run(True)]), "OSTRZEŻENIE")
        run = self.health_run()
        run["events"].append({"type": "unreachable", "host": "other"})
        self.assertEqual(console.run_status([run]), "BŁĄD")
        run = self.health_run()
        run["events"] = run["events"][:1]
        self.assertEqual(console.run_status([run]), "BŁĄD")
        run = self.health_run()
        run["events"] = run["events"][1:]
        self.assertEqual(console.run_status([run]), "BŁĄD")

    def test_hold_only_does_not_warn(self):
        run = {"task": "audit", "rc": 0, "events": [
            {"type": "audit", "host": "demo", "kandydaci": 6, "held_candidates": 6,
             "ubuntu_security": 0, "symulacja_upgrade": 0, "hold": 6, "restart": False},
            {"type": "stats", "hosts": {"demo": {"ok": 4, "failures": 0}}}]}
        self.assertEqual(console.run_status([run]), "OK")
        run["events"][0]["ubuntu_security"] = 1
        self.assertEqual(console.run_status([run]), "OSTRZEŻENIE")
        run["events"][0]["ubuntu_security"] = 0
        run["events"][0]["held_candidates"] = None
        self.assertEqual(console.run_status([run]), "OSTRZEŻENIE")

    def test_reports_saved_and_resend_does_not_run(self):
        with patch.object(self.store, "run_one", return_value=self.health_run()) as execute:
            report = self.store.run("health")
            self.assertEqual(report["status"], "OK")
            self.assertEqual(execute.call_count, 1)
        path, = self.store.reports()
        with patch.object(console, "send_mail") as mail, patch.object(self.store, "run_one") as execute:
            self.assertEqual(self.store.resend(path), "Wysłano")
            mail.assert_called_once()
            self.assertIn('<table', mail.call_args.kwargs['html_body'])
            execute.assert_not_called()
        self.assertEqual(self.store.load_report(path)["delivery"]["status"], "Wysłano")

    def test_mail_failure_preserves_report(self):
        with patch.object(self.store, "run_one", return_value=self.health_run()):
            self.store.run("health")
        path, = self.store.reports()
        with patch.object(console, "send_mail", side_effect=OSError("sensitive-example")):
            self.assertTrue(self.store.resend(path).startswith("Błąd"))
        self.assertNotIn("sensitive-example", path.read_text())

    def test_tls_mail(self):
        cfg = {**console.DEFAULTS, "smtp_host": "mail.example.test",
               "sender": "reports@example.test", "recipients": "admin@example.test",
               "smtp_user": "reports", "smtp_password": "example"}
        with patch.object(console.smtplib, "SMTP") as smtp:
            client = smtp.return_value.__enter__.return_value
            client.starttls = smtp.return_value.starttls
            smtp.return_value.send_message.return_value = {}
            console.send_mail(cfg, "subject", "<secret-looking-tag>")
            smtp.return_value.starttls.assert_called_once()
            smtp.return_value.login.assert_called_once_with("reports", "example")
            msg = smtp.return_value.send_message.call_args.args[0]
            self.assertIn("&lt;secret-looking-tag&gt;", msg.get_body(("html",)).get_content())

    def test_no_timer_activation_without_key(self):
        with patch.object(console, "systemctl") as command:
            with self.assertRaises(ValueError):
                console.enable_timer(self.store)
            command.assert_not_called()

    def test_systemd_escaping(self):
        self.assertEqual(console.unit_quote("/a b/%n/$x", True), '"/a b/%%n/$$x"')
        with self.assertRaises(ValueError):
            console.unit_quote("/a\nb", True)


    def test_generated_timer_uses_absolute_root_and_warsaw_time(self):
        with patch.object(console.Path, "home", return_value=self.root), \
                patch.object(console, "systemctl") as command:
            console.install_timer(self.store, {**console.DEFAULTS, "time": "06:30"})
        directory = self.root / ".config/systemd/user"
        service = (directory / (console.UNIT + ".service")).read_text()
        timer = (directory / (console.UNIT + ".timer")).read_text()
        self.assertNotIn("WorkingDirectory=", service)
        self.assertIn('"--root" "' + str(self.store.root) + '" "--scheduled"', service)
        self.assertIn("OnCalendar=*-*-* 06:30:00 Europe/Warsaw", timer)
        self.assertIn("Persistent=true", timer)
        command.assert_called_once_with("daemon-reload")

    def test_systemctl_error_is_explained(self):
        with patch.object(console.subprocess, "run") as run:
            run.return_value.returncode = 1
            run.return_value.stderr = "Unit configuration has fatal error"
            with self.assertRaisesRegex(ValueError, "Unit configuration has fatal error"):
                console.systemctl("start", console.UNIT + ".timer")

    def test_tab_navigation(self):
        ui = MagicMock()
        ui.frame.return_value = (24, 80)
        ui.key.return_value = console.curses.KEY_RIGHT
        self.assertEqual(console.tab_menu(ui, 0, 0, ["Servers"], ""), (1, 0, None))
        self.assertEqual(console.TABS[1], "Playbooks")
        ui.key.return_value = console.curses.KEY_LEFT
        self.assertEqual(console.tab_menu(ui, 0, 0, ["Servers"], ""), (len(console.TABS)-1, 0, None))
        ui.frame.return_value = (12, 35)
        ui.key.side_effect = [console.curses.KEY_DOWN, "\n"]
        self.assertEqual(console.tab_menu(ui, 2, 0, ["A", "B"], ""), (2, 1, True))

    def test_actual_callback(self):
        import shutil
        import subprocess
        if not shutil.which("ansible-playbook"):
            self.skipTest("ansible-playbook not installed")
        play = self.root / "sample.yml"
        play.write_text("""---
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - name: Raport
      ansible.builtin.debug:
        msg:
          Zajetosc_root: "80%"
          Ostrzezenie: true
          unrelated: never-export-this
    - name: Raport
      ansible.builtin.debug:
        msg:
          Zajetosc_root: "91%"
          Ostrzezenie: true
      no_log: true
    - name: Raport uslug
      ansible.builtin.debug:
        msg: "{{ item }}"
      loop: ["ssh: active", "cron: active"]
    - name: Zapis wyniku w pamieci Ansible
      ansible.builtin.set_fact:
        sakura_apt_audit:
          kandydaci: 7
          ubuntu_security: 1
          symulacja_upgrade: 4
          symulacja_nieaktualizowane: 3
          apt_hold: [example]
          held_candidates: 1
          restart: true
          pakiety: [never-export-this]
""")
        eventfile = self.root / "events.jsonl"
        env = dict(os.environ, ANSIBLE_CALLBACK_PLUGINS=str(console.REPO / "callback_plugins"),
                   ANSIBLE_CALLBACKS_ENABLED="sakura_report",
                   SAKURA_REPORT_EVENTS=str(eventfile), ANSIBLE_STDOUT_CALLBACK="default")
        p = subprocess.run(["ansible-playbook", "-i", "localhost,", str(play)],
                           env=env, cwd=self.root, capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        raw = eventfile.read_text()
        self.assertNotIn("never-export-this", raw)
        events = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual([e["root"] for e in events if e["type"] == "health"], [80])
        self.assertEqual([e["kandydaci"] for e in events if e["type"] == "audit"], [7])
        self.assertEqual([e["held_candidates"] for e in events if e["type"] == "audit"], [1])
        self.assertEqual(len([e for e in events if e["type"] == "service"]), 2)
        self.assertTrue(any(e["type"] == "stats" for e in events))


if __name__ == "__main__":
    unittest.main()
