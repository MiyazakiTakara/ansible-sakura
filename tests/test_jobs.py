import json
import os
import subprocess
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

import sakura_console as core
import sakura_jobs as jobs
from sakura_report_html import display_status, display_title, display_delivery


class JobsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "ansible.cfg").write_text("[defaults]\n")
        (self.root / "inventory.ini").write_text(
            "[ubuntu]\nnode-a\nnode-b\n[oracle_linux]\nnode-c\n"
            "[linux:children]\nubuntu\noracle_linux\n"
            "[production]\nnode-a\nnode-c\n")
        self.store = core.Store(self.root)
        self.job = {"id": "012345abcdef", "name": "Morning audit", "task": "audit",
                    "target": "ubuntu", "frequency": "weekdays", "time": "07:15"}

    def test_playbook_discovery_uses_real_files_and_marks_unreviewed(self):
        directory = self.root / "playbooks"
        directory.mkdir()
        for filename in ("diagnostyka.yml", "aktualizacje-audyt-szczegolowy.yml",
                         "new-report.yaml", "restart.yml", "README.md"):
            (directory / filename).write_text("---\n")
        (directory / "directory.yml").mkdir()
        (directory / "linked.yml").symlink_to(directory / "diagnostyka.yml")
        with patch.object(core, "REPO", self.root):
            self.assertEqual(jobs.playbook_choices(), [
                ("aktualizacje-audyt-szczegolowy.yml", "audit"),
                ("diagnostyka.yml", "health"),
                ("new-report.yaml", None),
                ("restart.yml", None)])
            (directory / "later.yml").write_text("---\n")
            self.assertIn(("later.yml", None), jobs.playbook_choices())

    def test_playbook_menu_blocks_unreviewed_and_keeps_legacy_daily(self):
        ui = MagicMock()
        with patch.object(jobs, "playbook_choices", return_value=[
                ("diagnostyka.yml", "health"), ("restart.yml", None)]):
            ui.menu.side_effect = [1, 0]
            self.assertEqual(jobs.choose_playbook(ui), "health")
            ui.message.assert_called_once()
            self.assertEqual(ui.menu.call_args_list[0].args[1],
                             ["diagnostyka.yml", "restart.yml [not schedulable]"])
            ui.menu.side_effect = [0]
            self.assertEqual(jobs.choose_playbook(ui, "daily"), "daily")
            self.assertIn("Daily report (combined, legacy)", ui.menu.call_args.args[1])

    def test_schedule_label_uses_actual_timer_state(self):
        for props, expected in (
                ({"LoadState": "not-found"}, "Disabled"),
                ({"LoadState": "loaded", "ActiveState": "active",
                  "UnitFileState": "enabled"}, "Enabled"),
                ({"LoadState": "loaded", "ActiveState": "inactive",
                  "UnitFileState": "disabled"}, "Disabled"),
                ({"LoadState": "loaded", "ActiveState": "inactive",
                  "UnitFileState": "enabled"}, "Enabled (inactive)"),
                ({"LoadState": "loaded", "ActiveState": "active",
                  "UnitFileState": "disabled"}, "Active (not enabled)"),
                ({"LoadState": "loaded", "ActiveState": "failed",
                  "UnitFileState": "enabled"}, "Failed"),
                ({"error": "systemd query failed"}, "Unknown"),
                ({}, "Unknown")):
            with self.subTest(props=props), patch.object(jobs, "timer_properties", return_value=props):
                self.assertEqual(jobs.schedule_label("test"), expected)
        with patch.object(jobs, "timer_properties", side_effect=subprocess.TimeoutExpired("systemctl", 30)):
            self.assertEqual(jobs.schedule_label("test"), "Unknown")

    def test_job_label_refreshes_when_timer_changes(self):
        with patch.object(jobs, "timer_properties", side_effect=[
                {"LoadState": "loaded", "ActiveState": "active", "UnitFileState": "enabled"},
                {"LoadState": "loaded", "ActiveState": "inactive", "UnitFileState": "disabled"}]) as props:
            self.assertEqual(jobs.job_label(self.job),
                             "[Enabled] Morning audit | ubuntu | weekdays 07:15")
            self.assertEqual(jobs.job_label(self.job),
                             "[Disabled] Morning audit | ubuntu | weekdays 07:15")
            self.assertEqual(props.call_count, 2)
            props.assert_called_with(jobs.unit_name(self.job))


    def test_roundtrip(self):
        jobs.save_job(self.store, self.job)
        self.assertEqual(jobs.jobs(self.store), [self.job])
        self.assertEqual(jobs.job_path(self.store, self.job["id"]).stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.root / ".config/systemd/user").exists())

    def test_invalid_job_fields(self):
        for key, value in (("id", "../bad"), ("target", "all:!node-a"), ("task", "reboot"),
                           ("frequency", "hourly"), ("time", "25:00"), ("name", "a\nb")):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    jobs.validate(dict(self.job, **{key: value}))

    @unittest.skipUnless(shutil.which("ansible-inventory") and shutil.which("ansible"),
                         "Ansible not installed")
    def test_real_inventory_selection(self):
        # Synthetic inventory contains no credentials; expose CLI diagnostics in CI.
        p = subprocess.run(['ansible-inventory', '-i', str(self.root / 'inventory.ini'), '--graph'],
                           cwd=self.root, env=dict(os.environ, ANSIBLE_CONFIG=str(self.root / 'ansible.cfg'),
                           ANSIBLE_LOG_PATH='/dev/null', ANSIBLE_DEBUG='False', LC_ALL='C.UTF-8',
                           PYTHONWARNINGS="ignore:DSA is deprecated and support will be removed in a future release"),
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse(p.stderr.strip(), p.stderr)
        groups, hosts = jobs.inventory_targets(self.store)
        self.assertIn("ubuntu", groups)
        self.assertIn("node-a", hosts)
        self.assertEqual(jobs.selected_hosts(self.store, "audit", "ubuntu"), {"node-a", "node-b"})
        self.assertEqual(jobs.selected_hosts(self.store, "health", "node-c"), {"node-c"})
        with self.assertRaises(ValueError):
            jobs.selected_hosts(self.store, "daily", "production")
        with self.assertRaises(ValueError):
            jobs.selected_hosts(self.store, "audit", "deleted-node")

    def test_unit_generation_preserves_daily_timer(self):
        with patch.object(jobs.Path, "home", return_value=self.root), patch.object(core, "systemctl") as ctl:
            directory = self.root / ".config/systemd/user"
            directory.mkdir(parents=True)
            existing = directory / (core.UNIT + ".timer")
            existing.write_text("existing timer")
            jobs.install_job(self.store, self.job)
            service, timer = jobs.unit_paths(self.job)
            self.assertIn('"--scheduled-job" "012345abcdef"', service.read_text())
            self.assertNotIn("WorkingDirectory=", service.read_text())
            self.assertIn("OnCalendar=Mon..Fri *-*-* 07:15:00 Europe/Warsaw", timer.read_text())
            self.assertIn("Persistent=true", timer.read_text())
            self.assertEqual(existing.read_text(), "existing timer")
            ctl.assert_called_once_with("daemon-reload")

    def test_unmanaged_unit_is_not_overwritten(self):
        with patch.object(jobs.Path, "home", return_value=self.root):
            directory = self.root / ".config/systemd/user"
            directory.mkdir(parents=True)
            path = directory / (jobs.unit_name(self.job) + ".timer")
            path.write_text("unmanaged")
            with self.assertRaises(ValueError):
                jobs.install_job(self.store, self.job)
            self.assertEqual(path.read_text(), "unmanaged")

    def test_activation_gate(self):
        with patch.object(jobs, "timer_properties", return_value={"LoadState": "not-found"}), \
                patch.object(core, "check_key"), patch.object(jobs.subprocess, "run") as process, \
                patch.object(jobs, "selected_hosts", return_value={"node-a"}), \
                patch.object(self.store, "run", return_value={"status": "BŁĄD"}), \
                patch.object(jobs, "install_job") as install, patch.object(core, "systemctl") as ctl:
            process.return_value.returncode = 0
            process.return_value.stdout = "yes\n"
            with self.assertRaises(ValueError):
                jobs.enable_job(self.store, self.job)
            install.assert_not_called()
            ctl.assert_not_called()

    def test_active_job_cannot_be_edited(self):
        with patch.object(jobs, "timer_properties", return_value={
                "LoadState": "loaded", "ActiveState": "active", "UnitFileState": "enabled"}):
            with self.assertRaises(ValueError):
                jobs.assert_disabled(self.job)

    def test_scoped_run_records_target_and_missing_hosts(self):
        run = {"task": "audit", "rc": 0, "events": [
            {"type": "audit", "host": "node-a", "kandydaci": 0, "held_candidates": 0,
             "ubuntu_security": 0, "symulacja_upgrade": 0, "hold": 0, "restart": False},
            {"type": "stats", "hosts": {"node-a": {"ok": 4}}}]}
        with patch.object(core, "selected_hosts", return_value={"node-a", "node-b"}), \
                patch.object(self.store, "run_one", return_value=run) as execute:
            report = self.store.run("audit", unattended=True, target="ubuntu", title="Morning audit")
        execute.assert_called_once_with("audit", self.store.config(), True, target="ubuntu")
        self.assertEqual(report["status"], "BŁĄD")
        self.assertEqual(report["target"], "ubuntu")
        self.assertEqual(report["title"], "Morning audit")
        self.assertIn("node-b", json.dumps(report))

    def test_deleted_target_creates_error_report(self):
        with patch.object(core, "selected_hosts", side_effect=ValueError("Target no longer exists")), \
                patch.object(self.store, "run_one") as execute:
            report = self.store.run("audit", unattended=True, target="deleted", title="Removed host")
        self.assertEqual(report["status"], "BŁĄD")
        self.assertEqual(len(self.store.reports()), 1)
        execute.assert_not_called()

    def test_warsaw_timestamp_and_legacy_labels(self):
        self.assertEqual(jobs.next_local("Thu 2026-12-10 05:30:00 UTC"), "10.12.2026 06:30:00 CET")
        self.assertEqual(display_status("OSTRZEŻENIE"), "WARNING")
        self.assertEqual(display_title("Raport dzienny"), "Daily report")
        self.assertEqual(display_delivery("Wysłano"), "Sent")


if __name__ == "__main__":
    unittest.main()
