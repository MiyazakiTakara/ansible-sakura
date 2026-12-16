import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch, call

import sakura_backup as backup
import sakura_console as core
import sakura_cli as cli

BASE = "[ubuntu]\nnode ansible_connection=local\n[linux:children]\nubuntu\n"
REV = "a" * 40


class BackupTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.root = self.home / "work"
        self.root.mkdir(mode=0o700)
        (self.root / "inventory.ini").write_text(BASE)
        (self.root / "ansible.cfg").write_text("[defaults]\n")
        self.store = core.Store(self.root)
        home = patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)
        rev = patch.object(backup, "revision", return_value=REV)
        rev.start()
        self.addCleanup(rev.stop)

    def test_roundtrip_and_exclusions(self):
        core.atomic_json(self.store.history / "old.json", {"status": "OK"})
        core.atomic_json(self.store.base / "settings.json", {"time": "07:00"})
        (self.root / "local.yml").write_text("---\n")
        (self.root / "host_vars").mkdir()
        (self.root / "host_vars/node.yml").write_text("value: 1\n")
        (self.root / "host_vars/nested").mkdir()
        (self.root / "host_vars/nested/config.json").write_text("{}\n")
        (self.root / "not-managed.txt").write_text("excluded")
        (self.home / ".ssh").mkdir()
        (self.home / ".ssh/private").write_text("never copy")
        old_umask = os.umask(0o022)
        try:
            m = backup.create(self.store)
        finally:
            os.umask(old_umask)
        self.assertEqual(backup.ids(self.store), [m["id"]])
        self.assertEqual(backup.verify(self.store), m)
        self.assertIn("data/host_vars/node.yml", m["files"])
        self.assertIn("data/.sakura-automation/reports/old.json", m["files"])
        self.assertFalse(any("private" in p or "not-managed" in p or "run.lock" in p for p in m["files"]))
        path = backup.choose(self.store)
        self.assertEqual(path.stat().st_mode & 0o777, 0o700)
        self.assertEqual((path / "data/inventory.ini").stat().st_mode & 0o777, 0o600)
        self.assertEqual((path / "data/host_vars/nested").stat().st_mode & 0o777, 0o700)
        (self.root / "inventory.ini").write_text(BASE + "# later\n")
        dest = self.home / "recovered"
        old_umask = os.umask(0o022)
        try:
            with patch("sakura_jobs.inventory_targets", return_value=({"linux"}, {"node"})):
                self.assertEqual(backup.restore(self.store, m["id"], dest), dest)
        finally:
            os.umask(old_umask)
        self.assertEqual((dest / "host_vars/nested").stat().st_mode & 0o777, 0o700)
        self.assertEqual((dest / "inventory.ini").read_text(), BASE)
        self.assertEqual((self.root / "inventory.ini").read_text(), BASE + "# later\n")
        self.assertEqual(core.Store(dest).load_report(dest / ".sakura-automation/reports/old.json"), {"status": "OK"})
        with self.assertRaisesRegex(ValueError, "Destination"):
            backup.restore(self.store, m["id"], dest)

    def test_publication_settings_and_ledger_are_backed_up_and_checked(self):
        # Stage 11 (issue #41): publish.json, report-link.json and the retention ledger.
        files = {"publish.json": {"version": 1, "directory": "/var/lib/sakura-reports-publication"},
                 "report-link.json": {"version": 1, "base_url": "https://reports.example.org"},
                 "publication-removed.json": {"version": 2, "removed": {"20261101T000000-0123456789ab":
                                                                        "2026-12-01T00:00:00+00:00"}}}
        for name, value in files.items():
            core.atomic_json(self.store.base / name, value)
        m = backup.create(self.store)
        for name in files:
            self.assertIn("data/.sakura-automation/" + name, m["files"])
            self.assertEqual((backup.choose(self.store) / "data/.sakura-automation" / name).stat().st_mode & 0o777,
                             0o600)
        dest = self.home / "recovered"
        with patch("sakura_jobs.inventory_targets", return_value=({"linux"}, {"node"})):
            backup.restore(self.store, m["id"], dest)
        for name, value in files.items():
            self.assertEqual(json.loads((dest / ".sakura-automation" / name).read_text()), value)
        for name, broken in (("publish.json", {"version": 1, "directory": "relative"}),
                             ("report-link.json", {"version": 1, "base_url": "http://reports.example.org"}),
                             ("publication-removed.json", {"version": 2, "removed": {"x": 1}}),
                             ("publication-removed.queue.json", {"version": 1, "removed": {}})):
            with self.subTest(file=name):
                core.atomic_json(self.store.base / name, broken)
                m = backup.create(self.store)
                with patch("sakura_jobs.inventory_targets", return_value=({"linux"}, {"node"})):
                    with self.assertRaisesRegex(ValueError, "recovered"):
                        backup.restore(self.store, m["id"], self.home / ("bad-" + name))
                self.assertFalse((self.home / ("bad-" + name)).exists())
                if name in files:
                    core.atomic_json(self.store.base / name, files[name])
                else:
                    (self.store.base / name).unlink()

    def test_an_older_backup_never_forgets_later_removals(self):
        # Stage 11 review: the live removal register is merged into the recovered copy.
        old = {"20261101T000000-0123456789ab": "2026-12-01T00:00:00+00:00"}
        core.atomic_json(self.store.base / "publication-removed.json", {"version": 2, "removed": old})
        m = backup.create(self.store)
        later = {**old, "20261201T000000-0123456789ab": "2026-12-15T00:00:00+00:00"}
        core.atomic_json(self.store.base / "publication-removed.json", {"version": 2, "removed": later})
        core.atomic_json(self.store.base / "publication-removed.queue.json",
                         {"version": 2, "removed": {"20261202T000000-0123456789ab": "2026-12-16T00:00:00+00:00"}})
        with patch("sakura_jobs.inventory_targets", return_value=({"linux"}, {"node"})), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            dest = backup.restore(self.store, m["id"], self.home / "recovered")
        recovered = json.loads((dest / ".sakura-automation/publication-removed.json").read_text())["removed"]
        self.assertEqual(set(recovered), set(later) | {"20261202T000000-0123456789ab"})
        self.assertIn("2 report IDs removed since this backup were carried over", out.getvalue())
        # A damaged live register does not stop the recovery; the markers still protect.
        (self.store.base / "publication-removed.json").write_text("{broken")
        with patch("sakura_jobs.inventory_targets", return_value=({"linux"}, {"node"})), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            dest = backup.restore(self.store, m["id"], self.home / "recovered-2")
        self.assertIn("Warning: the live removal register is unusable", out.getvalue())
        self.assertEqual(set(json.loads((dest / ".sakura-automation/publication-removed.json").read_text())["removed"]),
                         set(old))

    def test_corruption_and_extra_files(self):
        m = backup.create(self.store)
        path = backup.choose(self.store, m["id"])
        (path / "data/inventory.ini").write_text("damaged")
        with self.assertRaisesRegex(ValueError, "checksum"):
            backup.verify(self.store)
        with self.assertRaises(ValueError):
            backup.restore(self.store, m["id"], self.home / "recovered")
        self.assertFalse((self.home / "recovered").exists())
        (path / "data/inventory.ini").write_text(BASE)
        (path / "extra").write_text("unexpected")
        with self.assertRaisesRegex(ValueError, "unexpected"):
            backup.verify(self.store)

    def test_unsafe_sources_never_publish_snapshot(self):
        (self.root / "host_vars").symlink_to(self.home, target_is_directory=True)
        with self.assertRaises(ValueError):
            backup.create(self.store)
        self.assertEqual(backup.ids(self.store), [])
        (self.root / "host_vars").unlink()
        core.atomic_json(self.store.base / "settings.json", {"smtp_password": "legacy"})
        with self.assertRaisesRegex(ValueError, "SMTP"):
            backup.create(self.store)
        self.assertEqual(backup.ids(self.store), [])

    def test_reject_manifest_traversal_and_backup_symlink(self):
        m = backup.create(self.store)
        path = backup.choose(self.store)
        m["files"]["data/../../outside"] = {"size": 0, "sha256": "0"*64}
        core.atomic_json(path / "manifest.json", m)
        with self.assertRaisesRegex(ValueError, "file record"):
            backup.verify(self.store)
        with self.assertRaisesRegex(ValueError, "ID"):
            backup.choose(self.store, "../outside")
        shutil.rmtree(path)
        path.symlink_to(self.home, target_is_directory=True)
        with self.assertRaises(ValueError):
            backup.verify(self.store)

    def test_failed_validation_removes_recovered_tree(self):
        m = backup.create(self.store)
        dest = self.home / "recovered"
        with patch("sakura_jobs.inventory_targets", side_effect=ValueError("Invalid inventory")):
            with self.assertRaisesRegex(ValueError, "Invalid inventory"):
                backup.restore(self.store, m["id"], dest)
        self.assertFalse(dest.exists())
        self.assertEqual((self.root / "inventory.ini").read_text(), BASE)

    def test_backup_cannot_run_during_job(self):
        with self.store.lock():
            with self.assertRaisesRegex(ValueError, "Another Sakura"):
                backup.create(self.store)

    def test_pause_only_active_timer_and_restore_after_failure(self):
        import sakura_jobs as jobs
        from sakura_daily_schedule import properties
        timer = "sakura-ansible-daily.timer"
        service = "sakura-ansible-daily.service"
        disabled = "sakura-ansible-job-0123456789ab.timer"
        job = {"id": "0123456789ab", "name": "Lab", "task": "health",
               "target": "node", "frequency": "daily", "time": "07:00"}
        jobs.save_job(self.store, job)
        with patch.object(core, "systemctl"):
            core.install_timer(self.store, {"time": "06:30"})
            jobs.install_job(self.store, job)
        units = backup.unit_files(self.store, strict=True)
        states = {name: "active" if name == timer else "inactive" for name in units}
        def state(name):
            return {"LoadState": "loaded", "ActiveState": states[name],
                    "UnitFileState": "enabled" if name == timer else "disabled",
                    "FragmentPath": str(units[name]), "DropInPaths": "", "NeedDaemonReload": "no"}
        def systemctl(action, *names, **kwargs):
            if action == "show":
                data = state(names[0])
                return subprocess.CompletedProcess([], 0,
                    "\n".join(f"{key}={value}" for key, value in data.items()), "")
            for name in names:
                states[name] = "inactive" if action == "stop" else "active"
        with patch.object(core, "systemctl", side_effect=systemctl) as ctl:
            with self.assertRaisesRegex(ValueError, "test failure"):
                with backup.paused_timers(self.store):
                    self.assertEqual(states[timer], "inactive")
                    self.assertEqual(states[disabled], "inactive")
                    raise ValueError("test failure")
            changes = [c for c in ctl.call_args_list if c.args[0] != "show"]
            self.assertEqual(changes, [call("stop", timer), call("start", timer)])
            states[service] = "active"
            ctl.reset_mock()
            with self.assertRaisesRegex(ValueError, "running"):
                with backup.paused_timers(self.store):
                    self.fail("Running service was not blocked")
            self.assertFalse(any(c.args[0] != "show" for c in ctl.call_args_list))


    def test_cli_preview_has_no_restore_side_effect(self):
        m = backup.create(self.store)
        args = cli.parser().parse_args(["restore", m["id"]])
        with patch.object(backup, "restore") as restore:
            self.assertEqual(backup.command(self.store, args), 0)
            restore.assert_not_called()


    def test_unit_detection_uses_actual_generated_units(self):
        import sakura_jobs as jobs
        with patch.object(core, "systemctl"):
            core.install_timer(self.store, {"time": "06:30"})
            job = {"id": "0123456789ab", "name": "Lab", "task": "health",
                   "target": "node", "frequency": "daily", "time": "07:00"}
            jobs.install_job(self.store, job)
        files = backup.unit_files(self.store, strict=True)
        self.assertEqual(len(files), 4)
        with patch.object(backup, "unit_state", return_value={"ActiveState": "active", "UnitFileState": "enabled"}):
            m = backup.create(self.store)
        self.assertEqual(len(m["timers"]), 2)
        self.assertEqual(len([p for p in m["files"] if p.startswith("units/")]), 4)
        self.assertTrue(all(v["ActiveState"] == "active" for v in m["timers"].values()))

    @unittest.skipUnless(shutil.which("git"), "Git unavailable")
    def test_real_fast_forward_creates_snapshot_before_code_change(self):
        origin = self.home / "origin"
        clone = self.home / "repo"
        def git(path, *args):
            return subprocess.check_output(["git", "-C", str(path), *args],
                                           text=True, stderr=subprocess.DEVNULL).strip()
        origin.mkdir()
        git(origin, "init", "-b", "main")
        git(origin, "config", "user.email", "test@example.invalid")
        git(origin, "config", "user.name", "Sakura CI")
        (origin / "code").write_text("before")
        git(origin, "add", "code")
        git(origin, "commit", "-m", "before")
        before = git(origin, "rev-parse", "HEAD")
        git(self.home, "clone", str(origin), str(clone))
        (origin / "code").write_text("after")
        git(origin, "commit", "-am", "after")
        after = git(origin, "rev-parse", "HEAD")
        with patch.object(core, "REPO", clone), patch.object(backup, "revision", side_effect=lambda: git(clone, "rev-parse", "HEAD")):
            self.assertEqual(backup.update(self.store), 0)
            m = backup.verify(self.store)
            self.assertEqual(m["revision"], before)
            self.assertEqual(git(clone, "rev-parse", "HEAD"), after)
            self.assertEqual((clone / "code").read_text(), "after")
            self.assertEqual(backup.update(self.store), 0)
            self.assertEqual(len(backup.ids(self.store)), 1)
