"""Stage 11 (issue #41): sakura-reports install and operations, without root.

The full install, update, rollback, backup, restore, retention, disable and uninstall run
as root in tests/reports_ops_lab (CI job and lab container). These tests pin what that lab
cannot show cheaply: the rendered unit and configuration, the release's module closure,
settings validation, and that a backup holds no session, token or readable secret.
"""
import ast
import grp
import io
import re
from contextlib import closing
import json
import os
from pathlib import Path
import pwd
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from sakura_reports_web import admin, config as web_config

REPO = Path(__file__).resolve().parent.parent
ME = pwd.getpwuid(os.getuid())


def settings(**changes):
    value = {"version": 1, "controller_user": ME.pw_name, "controller_root": "/srv/sakura/lab",
             "source": "/srv/sakura/ansible-sakura", "publication_dir": "/var/lib/sakura-reports-publication",
             "domain": "reports.example.org", "port": 8470, "auth": ["local"], "oidc": None, "email_link": False}
    value.update(changes)
    return value


class RenderTests(unittest.TestCase):
    def test_configuration_is_accepted_by_the_viewer(self):
        for s in (settings(), settings(auth=["local", "oidc"], oidc={"issuer": "https://id.example.org/realms/x",
                                                                    "client_id": "sakura-reports",
                                                                    "required_role": "sakura-reports-viewer"})):
            with self.subTest(auth=s["auth"]):
                cfg = web_config.parse(admin.render_config(s))
                self.assertEqual((cfg.host, cfg.port), ("127.0.0.1", 8470))
                self.assertEqual(cfg.allowed_hosts, ("reports.example.org",))
                self.assertEqual(cfg.public_origin, "https://reports.example.org")
                self.assertEqual(str(cfg.publication_dir), "/var/lib/sakura-reports-publication")
                self.assertTrue(cfg.hsts)

    def test_unit_is_sandboxed_and_independent_of_sakura_ansible(self):
        unit = admin.render_unit(settings())
        lines = set(unit.splitlines())
        for required in ("User=sakura-reports", "NoNewPrivileges=yes", "ProtectSystem=strict", "ProtectHome=yes",
                         "PrivateTmp=yes", "PrivateDevices=yes", "CapabilityBoundingSet=", "RestrictSUIDSGID=yes",
                         "SystemCallFilter=@system-service", "ProtectProc=invisible", "UMask=0077", "MemoryDenyWriteExecute=yes",
                         "ReadWritePaths=/var/lib/sakura-reports", "IPAddressDeny=any", "IPAddressAllow=localhost",
                         "RestartPreventExitStatus=2"):
            self.assertIn(required, lines)
        hidden = next(line for line in lines if line.startswith("InaccessiblePaths="))
        for path in (ME.pw_dir, "/srv/sakura/lab", "/srv/sakura/ansible-sakura", "/var/backups/sakura-reports",
                     "/etc/sakura-reports/backup.key"):
            self.assertIn("-" + path, hidden.split("=", 1)[1].split())
        for word in ("sakura-ansible", "Requires=", "BindsTo=", "PartOf=", "Before=", "Conflicts="):
            self.assertNotIn(word, unit)
        self.assertNotIn("0.0.0.0", unit)

    def test_oidc_unit_may_reach_the_identity_provider(self):
        unit = admin.render_unit(settings(auth=["oidc"], oidc={"issuer": "https://id.example.org", "client_id": "c",
                                                               "required_role": "r"}))
        self.assertNotIn("IPAddressDeny=any", unit)

    def test_nothing_hardcodes_a_production_address(self):
        s = settings(domain="viewer.lab.example")
        text = admin.render_config(s) + admin.render_unit(s) + admin.render_nginx(s) + admin.render_command()
        self.assertIn("viewer.lab.example", admin.render_nginx(s))
        self.assertNotIn("reports.example.org", text)
        source = (REPO / "sakura_reports_web" / "admin.py").read_text()
        self.assertNotRegex(source, r"https://(?!\{|['\"]|\.\.\.)[a-z]")  # no literal origin besides placeholders

    def test_nginx_example_replaces_forwarded_for_and_listens_only_on_https_upstream_loopback(self):
        site = admin.render_nginx(settings())
        self.assertIn("proxy_pass http://127.0.0.1:8470;", site)
        self.assertIn("proxy_set_header X-Forwarded-For $remote_addr;", site)
        self.assertNotIn("$proxy_add_x_forwarded_for", site)
        self.assertIn("return 301 https://reports.example.org$request_uri;", site)

    def test_installed_command_runs_with_a_clean_environment(self):
        command = admin.render_command()
        self.assertIn("exec /usr/bin/env -i ", command)
        self.assertIn("-s -m sakura_reports_web.admin", command)


class SettingsTests(unittest.TestCase):
    def args(self, root, **changes):
        values = {"controller_user": ME.pw_name, "controller_root": str(root), "domain": "reports.example.org",
                  "port": 8470, "publication_dir": "/var/lib/sakura-reports-publication", "auth": "local",
                  "oidc_issuer": None, "oidc_client_id": "sakura-reports", "oidc_role": "viewer",
                  "email_link": False}
        values.update(changes)
        return mock.Mock(**values)

    def controller(self, tmp):
        source = Path(tmp) / "src"
        (source / "sakura_reports_web").mkdir(parents=True)
        (source / ".git").mkdir()
        (source / "sakura-inventory.py").write_text("")
        root = Path(tmp) / "lab"
        root.mkdir()
        (root / "inventory.ini").write_text("")
        (root / "sakura-inventory.py").symlink_to(source / "sakura-inventory.py")
        return root, source

    def test_valid_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, source = self.controller(tmp)
            if ME.pw_uid == 0:
                self.skipTest("the controller must not be root")
            s = admin.settings_from(self.args(root))
            self.assertEqual((s["source"], s["domain"], s["auth"]), (str(source.resolve()), "reports.example.org",
                                                                     ["local"]))

    def test_refusals(self):
        if ME.pw_uid == 0:
            self.skipTest("the controller must not be root")
        with tempfile.TemporaryDirectory() as tmp:
            root, source = self.controller(tmp)
            bad = {
                "domain": ["https://reports.example.org", "reports.example.org:443", "reports", "10.0.0.1", "a b.org",
                           "reports.example.org/x", ""],
                "port": [80, 70000],
                "auth": ["ldap", ""],
                "publication_dir": ["relative/dir", str(root / "pub"), str(source / "pub"), ME.pw_dir + "/pub",
                                    "/var/lib/../tmp/x", "/var/lib/with space"],
                "controller_user": ["root", "sakura-reports", "no-such-account-xyz", "Bad Name"],
                "controller_root": [str(Path(tmp)), "relative"],
            }
            for field, values in bad.items():
                for value in values:
                    with self.subTest(field=field, value=value), self.assertRaises(admin.Failure):
                        admin.settings_from(self.args(root, **{field: value}))
            with self.assertRaises(admin.Failure):
                admin.settings_from(self.args(root, auth="oidc"))  # an issuer is required
            with self.assertRaises(admin.Failure):
                admin.settings_from(self.args(root, auth="oidc", oidc_issuer="http://id.example.org"))


class ReleaseTests(unittest.TestCase):
    def test_release_modules_are_exactly_the_viewer_import_closure(self):
        """The release carries the viewer and the six modules it imports, and never controller code."""
        seen, todo = set(), ["sakura_reports_web"]
        while todo:
            name = todo.pop()
            paths = (list((REPO / name).glob("*.py")) if (REPO / name).is_dir() else [REPO / (name + ".py")])
            for path in paths:
                for node in ast.walk(ast.parse(path.read_text())):
                    names = ([a.name for a in node.names] if isinstance(node, ast.Import) else
                             [node.module] if isinstance(node, ast.ImportFrom) and node.module and not node.level
                             else [])
                    for module in names:
                        top = module.split(".")[0]
                        if top.startswith("sakura") and top != "sakura_reports_web" and top not in seen:
                            seen.add(top)
                            todo.append(top)
        self.assertEqual(seen, set(admin.MODULES))
        for sensitive in ("sakura_console", "sakura_cli", "sakura_backup", "sakura_vault", "sakura_mail"):
            self.assertNotIn(sensitive, admin.MODULES)

    def test_admin_imports_only_the_standard_library(self):
        """The first install runs this module with the system python3, before any virtual environment."""
        tree = ast.parse((REPO / "sakura_reports_web" / "admin.py").read_text())
        top = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                top |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                top.add(node.module.split(".")[0])
        self.assertLessEqual(top, set(sys.stdlib_module_names))

    def test_check_flag_checks_like_a_start_and_serves_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            pub = Path(tmp) / "pub"
            data = Path(tmp) / "data"
            pub.mkdir(mode=0o750)
            data.mkdir(mode=0o700)
            cfg = Path(tmp) / "config.toml"
            cfg.write_text(f'publication_dir = "{pub}"\npublication_owner = "nobody"\n'
                           f'publication_group = "{grp.getgrgid(os.getgid()).gr_name}"\n'
                           f'data_dir = "{data}"\nallowed_hosts = ["reports.example.org"]\npublic_url = "https://reports.example.org"\n'
                           '[auth]\nmethods = ["local"]\n')
            os.chmod(cfg, 0o600)
            result = subprocess.run([sys.executable, "-s", "-m", "sakura_reports_web", "--config", str(cfg), "--check"],
                                    cwd=REPO, capture_output=True, text=True, timeout=60)
            # Without root the directories cannot be set up as required, so --check gives the same refusal a
            # start would, and returns at once. The lab shows "ready to start" for a real installation.
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("refusing to start: every parent of publication_dir", result.stderr)
            self.assertNotIn("Uvicorn", result.stderr)


class BackupTests(unittest.TestCase):
    def setUp(self):
        try:
            from cryptography.fernet import Fernet
        except ImportError:  # pragma: no cover - the viewer environment always has it
            self.skipTest("cryptography is not installed")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.layout = admin.Layout(self.tmp.name)
        for path in (self.layout.etc, self.layout.data, self.layout.backups):
            path.mkdir(parents=True)
        self.layout.key.write_bytes(Fernet.generate_key() + b"\n")
        self.layout.config.write_text(admin.render_config(settings()))
        self.layout.install.write_text(json.dumps(settings()))
        self.layout.secret.write_text("oidc-secret-value-123\n")
        db = sqlite3.connect(self.layout.data / "accounts.sqlite3")
        db.executescript("""
            PRAGMA journal_mode = WAL;
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
            INSERT INTO meta VALUES ('schema_version', '3');
            CREATE TABLE users (name TEXT, hash TEXT);
            CREATE TABLE sessions (id TEXT, user TEXT);
            CREATE TABLE oidc_sessions (id TEXT, refresh_token TEXT);
            CREATE TABLE oidc_requests (state TEXT);
            CREATE TABLE login_attempts (who TEXT);
            CREATE TABLE login_throttle (who TEXT);
            INSERT INTO users VALUES ('alice', '$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA');
            INSERT INTO sessions VALUES ('session-secret-abc', 'alice');
            INSERT INTO oidc_sessions VALUES ('s', 'refresh-token-secret-xyz');
            INSERT INTO oidc_requests VALUES ('state-1');
            INSERT INTO login_attempts VALUES ('alice');
            INSERT INTO login_throttle VALUES ('alice');
        """)
        db.commit()
        self.addCleanup(db.close)  # an open writer, as while the service runs
        patches = [mock.patch.object(admin, "L", self.layout), mock.patch.object(admin.os, "chown")]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_damaged_database_is_named_and_never_half_backed_up(self):
        """Stage 12 audit: a damaged database stops a backup with a way out, and leaves no partial backup."""
        damaged = Path(self.tmp.name) / "damaged"
        damaged.mkdir()
        (damaged / "accounts.sqlite3").write_bytes(b"not a database" * 200)
        with mock.patch.object(admin, "L", admin.Layout(self.tmp.name)) as layout:
            layout.data = damaged
            with self.assertRaisesRegex(admin.DamagedDatabase, "restore a backup.*--no-backup"):
                admin.create_backup()
            self.assertEqual(admin.backup_ids(), [])
            self.assertEqual([p.name for p in self.layout.backups.iterdir()], [])
            ident = admin.create_backup(with_database=False)
        manifest = admin.verify_backup(ident)
        self.assertNotIn("accounts.sqlite3.enc", manifest["files"])
        self.assertIsNone(manifest["db_schema"])

    def test_backup_is_encrypted_and_holds_no_session_or_token(self):
        ident = admin.create_backup()
        folder = self.layout.backups / ident
        raw = b"".join(p.read_bytes() for p in folder.iterdir())
        for secret in (b"$argon2id", b"alice", b"session-secret-abc", b"refresh-token-secret-xyz",
                       b"oidc-secret-value-123"):
            self.assertNotIn(secret, raw)
        for path in folder.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        fernet, fingerprint = admin._fernet()
        manifest = admin.verify_backup(ident)
        self.assertEqual((manifest["key"], manifest["db_schema"]), (fingerprint, 3))
        with tempfile.TemporaryDirectory() as tmp:
            restored = Path(tmp) / "db"
            restored.write_bytes(fernet.decrypt((folder / "accounts.sqlite3.enc").read_bytes()))
            with sqlite3.connect(restored) as db:
                self.assertEqual(db.execute("SELECT name FROM users").fetchall(), [("alice",)])
                for table in admin.TRANSIENT_TABLES:
                    self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        self.assertEqual(fernet.decrypt((folder / "oidc-client-secret.enc").read_bytes()), b"oidc-secret-value-123\n")
        # The live database still has its sessions: only the copy is cleaned.
        with sqlite3.connect(self.layout.data / "accounts.sqlite3") as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sessions").fetchone()[0], 1)

    def test_tampering_is_detected(self):
        ident = admin.create_backup()
        folder = self.layout.backups / ident
        with open(folder / "config.toml", "a") as stream:
            stream.write("# changed\n")
        with self.assertRaisesRegex(admin.Failure, "checksum mismatch"):
            admin.verify_backup(ident)
        ident = admin.create_backup()
        (self.layout.backups / ident / "extra").write_text("x")
        with self.assertRaisesRegex(admin.Failure, "unexpected"):
            admin.verify_backup(ident)
        for bad in ("../etc", "20261216T000000-zzzzzzzz", ""):
            with self.assertRaises(admin.Failure):
                admin.verify_backup(bad)

    def test_only_the_newest_backups_are_kept(self):
        idents = []
        with mock.patch.object(admin, "now_stamp", side_effect=[f"20261216T0000{i:02d}" for i in range(13)]):
            for _ in range(13):
                idents.append(admin.create_backup())
        self.assertEqual(admin.backup_ids(), sorted(idents, reverse=True)[:admin.KEEP_BACKUPS])

    def test_a_backup_made_in_the_same_second_as_others_is_never_the_one_pruned(self):
        with mock.patch.object(admin, "now_stamp", return_value="20261216T000000"):
            for _ in range(admin.KEEP_BACKUPS * 2):
                newest = admin.create_backup()
                self.assertIn(newest, admin.backup_ids())
                self.assertLessEqual(len(admin.backup_ids()), admin.KEEP_BACKUPS)


class CommandLineTests(unittest.TestCase):
    def test_every_documented_command_parses(self):
        p = admin.parser()
        for argv in (["install", "--controller-user", "u", "--controller-root", "/r", "--domain", "d.example"],
                     ["status"], ["check"], ["start"], ["stop"], ["restart"], ["logs", "--lines", "5"], ["update"],
                     ["rollback"], ["disable"], ["backup"], ["backup", "list"], ["backup", "verify"],
                     ["restore", "20261216T000000-0a1b2c3d", "--confirm", "RESTORE"],
                     ["uninstall", "--confirm", "UNINSTALL", "--purge"]):
            with self.subTest(argv=argv):
                p.parse_args(argv)

    def test_root_commands_refuse_other_accounts(self):
        if os.geteuid() == 0:
            self.skipTest("runs as root")
        for argv in (["install", "--controller-user", "u", "--controller-root", "/r", "--domain", "d.example"],
                     ["check"], ["start"], ["update"], ["backup"], ["uninstall", "--confirm", "UNINSTALL"]):
            with self.subTest(argv=argv), mock.patch("sys.stderr", new=io.StringIO()) as err:
                self.assertEqual(admin.main(argv), 1)
                self.assertIn("root", err.getvalue())

    def test_repository_wrapper_refuses_install_without_root(self):
        if os.geteuid() == 0:
            self.skipTest("runs as root")
        result = subprocess.run(["bash", str(REPO / "sakura_reports_web" / "sakura-reports"), "install"],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 1)
        self.assertIn("as root", result.stderr)


if __name__ == "__main__":
    unittest.main()


class LockAndUndoTests(unittest.TestCase):
    """Stage 11 review: one administrative operation at a time; failed steps are undone."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.object(admin, "L", admin.Layout(self.tmp.name))
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_second_operation_is_refused_while_one_runs(self):
        with admin.admin_lock():
            child = subprocess.run(
                [sys.executable, "-c", "import sys; from sakura_reports_web import admin; "
                 "admin.L = admin.Layout(sys.argv[1])\ntry:\n with admin.admin_lock(): print('got it')\n"
                 "except admin.Failure as e: print(e)", self.tmp.name], cwd=REPO, capture_output=True, text=True)
            self.assertIn("another sakura-reports operation is running", child.stdout)
        with admin.admin_lock():
            pass  # released

    def test_locked_commands(self):
        self.assertEqual(admin.LOCKED, {"install", "update", "rollback", "restore", "disable", "uninstall", "start",
                                        "email-link"})
        calls = []
        with mock.patch.object(admin, "need_root"), \
                mock.patch.object(admin, "admin_lock", side_effect=lambda: calls.append("lock") or
                                  mock.MagicMock()), \
                mock.patch.dict(admin.COMMANDS, {name: (lambda args: calls.append("ran") or 0)
                                                 for name in admin.COMMANDS}):
            for argv in (["update"], ["rollback"], ["backup"], ["backup", "create"], ["disable"], ["start"],
                         ["restore", "20261216T000000-0a1b2c3d", "--confirm", "RESTORE"],
                         ["uninstall", "--confirm", "UNINSTALL"]):
                calls.clear()
                admin.main(argv)
                self.assertEqual(calls, ["lock", "ran"], argv)
            for argv in (["status"], ["backup", "list"], ["stop"], ["logs"]):
                calls.clear()
                admin.main(argv)
                self.assertEqual(calls, ["ran"], argv)

    def test_snapshot_and_undo(self):
        existing = Path(self.tmp.name) / "existing"
        existing.write_text("old")
        os.chmod(existing, 0o640)
        missing = Path(self.tmp.name) / "missing"
        snapshots = [admin.Snapshot(existing), admin.Snapshot(missing)]
        existing.write_text("new")
        missing.write_text("created")
        undo = admin.Undo()
        order = []
        for snapshot in snapshots:
            undo.add("put back", snapshot.put_back)
        undo.add("first", lambda: order.append("first"))
        undo.add("broken", lambda: 1 / 0)
        with mock.patch.object(admin.os, "chown"):
            failed = undo.run()
        self.assertEqual((existing.read_text(), existing.stat().st_mode & 0o777, missing.exists()), ("old", 0o640, False))
        self.assertEqual(order, ["first"])
        self.assertEqual(len(failed), 1)
        self.assertIn("ZeroDivisionError", failed[0])


class UpdateRollbackTests(unittest.TestCase):
    """Stage 11 review: any failure while switching rolls back; a changed schema brings the database back."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.layout = admin.Layout(self.tmp.name)
        self.layout.releases.mkdir(parents=True)
        self.old = self.layout.releases / "aaaaaaaaaaaa-20261201T000000"
        self.new = self.layout.releases / "bbbbbbbbbbbb-20261216T000000"
        for release in (self.old, self.new):
            (release / "sakura_reports_web").mkdir(parents=True)
        admin.link(Path("releases") / self.old.name, self.layout.current)
        self.schema = [3]
        self.events = []
        patches = [
            mock.patch.object(admin, "L", self.layout),
            mock.patch.object(admin, "need_root"),
            mock.patch.object(admin, "load_settings", return_value=settings()),
            mock.patch.object(admin, "resolve_revision", return_value="b" * 40),
            mock.patch.object(admin, "release_revision", return_value="a" * 40),
            mock.patch.object(admin, "create_backup", return_value="20261216T000000-0a1b2c3d"),
            mock.patch.object(admin, "export_release", return_value=self.new),
            mock.patch.object(admin, "build_venv"),
            mock.patch.object(admin, "check_release", return_value=(True, "ready")),
            mock.patch.object(admin, "db_schema", side_effect=lambda path=None: self.schema[0]),
            mock.patch.object(admin, "systemctl", side_effect=lambda *a, **k: self.events.append(a)),
            mock.patch.object(admin, "_staged_database", side_effect=lambda ident: self.events.append(("stage", ident))),
            mock.patch.object(admin, "_install_database", side_effect=lambda staged: self.schema.__setitem__(0, 3)),
            mock.patch.object(admin, "prune_releases"),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def current(self):
        return os.readlink(self.layout.current)

    def test_an_exception_while_switching_rolls_back(self):
        attempts = []

        def switch(release, s):
            attempts.append(release.name)
            if release == self.new:
                raise OSError("disk full")
            return True

        with mock.patch.object(admin, "switch", side_effect=switch), mock.patch("sys.stdout", new=io.StringIO()):
            with self.assertRaisesRegex(admin.Failure, r"update failed \(OSError: disk full\); rolled back"):
                admin.update(mock.Mock(revision="HEAD", force=False))
        self.assertEqual(attempts, [self.new.name, self.old.name])
        self.assertFalse(self.layout.previous.is_symlink())

    def test_an_interruption_while_switching_rolls_back_too(self):
        def switch(release, s):
            if release == self.new:
                raise KeyboardInterrupt()
            admin.link(Path("releases") / release.name, self.layout.current)
            return True

        with mock.patch.object(admin, "switch", side_effect=switch), mock.patch("sys.stdout", new=io.StringIO()):
            with self.assertRaisesRegex(admin.Failure, "KeyboardInterrupt"):
                admin.update(mock.Mock(revision="HEAD", force=False))
        self.assertEqual(self.current(), "releases/" + self.old.name)

    def test_a_changed_schema_is_put_back_before_the_old_release_starts(self):
        def switch(release, s):
            if release == self.new:
                self.schema[0] = 4  # the new release migrated the database, then failed
                return False
            self.events.append(("start old with schema", self.schema[0]))
            return True

        with mock.patch.object(admin, "switch", side_effect=switch), mock.patch("sys.stdout", new=io.StringIO()):
            with self.assertRaises(admin.Failure):
                admin.update(mock.Mock(revision="HEAD", force=False))
        self.assertIn(("stage", "20261216T000000-0a1b2c3d"), self.events)
        self.assertEqual(self.events[-1], ("start old with schema", 3))

    def test_a_failed_check_that_migrated_is_put_back_too(self):
        def check(release, config=None):
            self.schema[0] = 4
            return False, "refusing to start"

        with mock.patch.object(admin, "check_release", side_effect=check), \
                mock.patch.object(admin, "switch", return_value=True) as switch, \
                mock.patch("sys.stdout", new=io.StringIO()):
            with self.assertRaisesRegex(admin.Failure, "cannot start"):
                admin.update(mock.Mock(revision="HEAD", force=False))
        self.assertEqual(self.schema[0], 3)
        switch.assert_called_once_with(self.old, settings())
        self.assertFalse(self.new.exists())

    def test_manual_rollback_refuses_a_newer_schema_without_a_backup(self):
        admin.link(Path("releases") / self.new.name, self.layout.current)
        admin.link(Path("releases") / self.old.name, self.layout.previous)
        (self.old / "sakura_reports_web" / "accounts.py").write_text("SCHEMA_VERSION = 3\n")
        self.schema[0] = 4
        with mock.patch.object(admin, "backup_ids", return_value=["20261216T000000-0a1b2c3d"]), \
                mock.patch.object(admin, "_manifest", return_value={"db_schema": 3}), \
                mock.patch.object(admin, "switch") as switch:
            with self.assertRaisesRegex(admin.Failure, "--with-backup 20261216T000000-0a1b2c3d"):
                admin.rollback(mock.Mock(with_backup=None))
            switch.assert_not_called()
            with mock.patch.object(admin, "verify_backup", return_value={"id": "20261216T000000-0a1b2c3d",
                                                                         "db_schema": 3}), \
                    mock.patch("sys.stdout", new=io.StringIO()):
                switch.return_value = True
                admin.rollback(mock.Mock(with_backup="20261216T000000-0a1b2c3d"))
            switch.assert_called_once_with(self.old, settings())
        self.assertEqual(self.schema[0], 3)  # the backup's database went in before the old release started
        self.assertEqual(os.readlink(self.layout.previous), "releases/" + self.new.name)


class RestoreConsistencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.layout = admin.Layout(self.tmp.name)
        self.layout.unit.parent.mkdir(parents=True)
        self.s = settings()
        patch = mock.patch.object(admin, "L", self.layout)
        patch.start()
        self.addCleanup(patch.stop)
        self.layout.unit.write_text(admin.render_unit(self.s))

    def problems(self, s=None, install=None, config=None, secret=False):
        s = s or self.s
        return admin.restored_settings_problems(s, install or dict(s), config or admin.render_config(s), secret)

    def test_a_matching_backup_has_no_problems(self):
        self.assertEqual(self.problems(), [])
        self.assertEqual(self.problems(install={**self.s, "installed": "2026-01-01", "email_link": True}), [])

    def test_mismatches_are_named(self):
        other = dict(self.s)
        cases = {
            "install.json differs from this installation: domain": dict(install={**other, "domain": "x.example"}),
            "install.json differs from this installation: controller_user": dict(install={**other,
                                                                                    "controller_user": "someone"}),
            "allowed_hosts and public_url": dict(config=admin.render_config({**other, "domain": "x.example"})),
            "listen port": dict(config=admin.render_config({**other, "port": 8471})),
            "publication_dir": dict(config=admin.render_config({**other, "publication_dir": "/srv/other/pub"})),
            "sign-in methods": dict(config=admin.render_config({**other, "auth": ["local", "oidc"], "oidc": {
                "issuer": "https://id.example.org", "client_id": "c", "required_role": "r"}})),
            "refused by the viewer": dict(config="not toml ["),
        }
        for expected, kwargs in cases.items():
            with self.subTest(expected=expected):
                self.assertTrue(any(expected in p for p in self.problems(**kwargs)), self.problems(**kwargs))
        self.layout.unit.write_text("edited\n")
        self.assertTrue(any("systemd unit" in p for p in self.problems()))

    def test_keycloak_settings_and_secret(self):
        oidc = {"issuer": "https://id.example.org/realms/x", "client_id": "sakura-reports",
                "required_role": "sakura-reports-viewer"}
        s = settings(auth=["local", "oidc"], oidc=oidc)
        self.layout.unit.write_text(admin.render_unit(s))
        self.assertEqual(self.problems(s=s, secret=True), [])
        self.assertTrue(any("client secret" in p for p in self.problems(s=s, secret=False)))
        wrong = admin.render_config({**s, "oidc": {**oidc, "required_role": "admin"}})
        self.assertTrue(any("Keycloak settings" in p for p in self.problems(s=s, config=wrong, secret=True)))


class PublicationSwitchTests(unittest.TestCase):
    """Stage 11 review: disable and uninstall turn publication and the link off; stop does not."""

    def setUp(self):
        self.calls = []
        patches = [mock.patch.object(admin, "need_root"),
                   mock.patch.object(admin, "load_settings", return_value=settings(email_link=True)),
                   mock.patch.object(admin, "systemctl", side_effect=lambda *a, **k: self.calls.append(a)),
                   mock.patch.object(admin, "healthy", return_value=True),
                   mock.patch.object(admin, "controller_command",
                                     side_effect=lambda s, *a, **k: self.calls.append(("sakura",) + a)),
                   mock.patch("sys.stdout", new=io.StringIO())]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_stop_only_stops(self):
        admin.stop(None)
        self.assertEqual(self.calls, [("stop", admin.UNIT)])

    def test_disable_turns_publication_and_link_off(self):
        with mock.patch.object(admin, "publication_state",
                               return_value=("/var/lib/sakura-reports-publication", "https://reports.example.org")):
            admin.disable(None)
        self.assertEqual(self.calls, [("disable", "--now", admin.UNIT), ("sakura", "publication", "link", "off"),
                                      ("sakura", "publication", "disable")])

    def test_start_turns_them_on_again_after_the_health_check(self):
        with mock.patch.object(admin, "publication_state", return_value=(None, None)):
            admin.start(None)
        self.assertEqual(self.calls, [("enable", "--now", admin.UNIT),
                                      ("sakura", "publication", "enable", "/var/lib/sakura-reports-publication"),
                                      ("sakura", "publication", "link", "on", "https://reports.example.org")])
        self.calls.clear()
        with mock.patch.object(admin, "healthy", return_value=False), \
                mock.patch.object(admin, "publication_state", return_value=(None, None)):
            with self.assertRaises(admin.Failure):
                admin.start(None)
        self.assertNotIn("sakura", [c[0] for c in self.calls])


class RestoreTransactionTests(unittest.TestCase):
    """Stage 12 audit: restore is undone when the service does not come back, and recovers a damaged database."""

    def setUp(self):
        BackupTests.setUp(self)
        self.layout.config.write_text(admin.render_config(settings()))  # now with this layout's data directory
        release = self.layout.releases / "aaaaaaaaaaaa-20261201T000000"
        release.mkdir(parents=True)
        admin.link(Path("releases") / release.name, self.layout.current)
        self.ident = admin.create_backup()
        self.events = []
        patches = [mock.patch.object(admin, "need_root"),
                   mock.patch.object(admin, "load_settings", return_value=settings()),
                   mock.patch.object(admin, "restored_settings_problems", return_value=[]),
                   mock.patch.object(admin, "uid", return_value=os.getuid()),
                   mock.patch.object(admin, "gid", return_value=os.getgid()),
                   mock.patch.object(admin, "check_release", side_effect=self.check),
                   mock.patch.object(admin, "systemctl", side_effect=lambda *a, **k: self.events.append(a)),
                   mock.patch("sys.stdout", new=io.StringIO())]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.db = self.layout.data / "accounts.sqlite3"

    def check(self, release, config):
        text = Path(config).read_text()
        data = re.search(r'data_dir = "([^"]+)"', text).group(1)
        self.events.append(("checked with", data))
        with closing(sqlite3.connect(Path(data) / "accounts.sqlite3")) as db:
            db.execute("SELECT count(*) FROM users").fetchone()
        return True, "ready"

    def users(self):
        with closing(sqlite3.connect(self.db)) as db:
            return [row[0] for row in db.execute("SELECT name FROM users ORDER BY name")]

    def test_the_backup_is_checked_with_its_own_database(self):
        with mock.patch.object(admin, "healthy", return_value=True):
            admin.restore(mock.Mock(backup_id=self.ident, confirm="RESTORE"))
        checked = [e[1] for e in self.events if e[0] == "checked with"]
        self.assertEqual(len(checked), 1)
        self.assertNotEqual(checked[0], str(self.layout.data))
        self.assertFalse(Path(checked[0]).exists())

    def test_a_restore_whose_service_does_not_come_back_is_undone(self):
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("INSERT INTO users VALUES ('bob', 'x')")
            db.commit()
        config = self.layout.config.read_bytes()
        with mock.patch.object(admin, "healthy", side_effect=[False, True]):
            with self.assertRaisesRegex(admin.Failure, "restore failed and was undone; the service runs as before"):
                admin.restore(mock.Mock(backup_id=self.ident, confirm="RESTORE"))
        self.assertEqual(self.users(), ["alice", "bob"])
        self.assertEqual(self.layout.config.read_bytes(), config)
        self.assertEqual(sorted(p.name for p in self.layout.data.iterdir() if p.name.startswith(".")), [])
        self.assertEqual(self.events[-1], ("start", admin.UNIT))

    def test_a_damaged_database_is_replaced_and_kept_aside(self):
        for extra in ("-wal", "-shm"):
            Path(str(self.db) + extra).unlink(missing_ok=True)
        self.db.write_bytes(b"not a database" * 200)
        with mock.patch.object(admin, "healthy", return_value=True):
            admin.restore(mock.Mock(backup_id=self.ident, confirm="RESTORE"))
        self.assertEqual(self.users(), ["alice"])
        kept = list(self.layout.data.glob("accounts.sqlite3.damaged-*"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_bytes(), b"not a database" * 200)
        self.assertEqual(kept[0].stat().st_mode & 0o777, 0o600)
        # Two backups made in the same second have no reliable order, so find it by its reason.
        made = [admin.verify_backup(i) for i in admin.backup_ids() if i != self.ident]
        self.assertEqual([(m["reason"], "accounts.sqlite3.enc" in m["files"]) for m in made],
                         [("before restore", False)])


class EmailLinkTests(unittest.TestCase):
    """Stage 12: the e-mail link alone can be withdrawn, and 'start' keeps that choice."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.layout = admin.Layout(self.tmp.name)
        self.layout.install.parent.mkdir(parents=True)
        self.layout.install.write_text(json.dumps({**settings(email_link=True), "version": 1}))
        self.calls, self.origin = [], "https://reports.example.org"

        def controller(s, *argv, **k):
            self.calls.append(argv)
            if argv[:2] == ("publication", "link"):
                self.origin = argv[3] if argv[2] == "on" else None

        patches = [mock.patch.object(admin, "L", self.layout), mock.patch.object(admin, "need_root"),
                   mock.patch.object(admin, "write_file", side_effect=lambda p, d, m, *a: Path(p).write_text(d)),
                   mock.patch.object(admin, "controller_command", side_effect=controller),
                   mock.patch.object(admin, "publication_state",
                                     side_effect=lambda s: ("/var/lib/sakura-reports-publication", self.origin)),
                   mock.patch.object(admin, "systemctl"), mock.patch("sys.stdout", new=io.StringIO())]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def recorded(self):
        return json.loads(self.layout.install.read_text())["email_link"]

    def test_off_is_kept_by_start_and_on_needs_a_healthy_viewer(self):
        admin.email_link(mock.Mock(action="off"))
        self.assertEqual((self.calls, self.origin, self.recorded()), ([("publication", "link", "off")], None, False))
        self.assertEqual(admin.email_link(mock.Mock(action="status")), 0)
        self.calls.clear()
        with mock.patch.object(admin, "healthy", return_value=True):
            admin.start(None)
        self.assertEqual((self.calls, self.origin), ([], None))
        with mock.patch.object(admin, "healthy", return_value=False):
            with self.assertRaisesRegex(admin.Failure, "would lead nowhere"):
                admin.email_link(mock.Mock(action="on"))
        self.assertFalse(self.recorded())
        with mock.patch.object(admin, "healthy", return_value=True):
            admin.email_link(mock.Mock(action="on"))
        self.assertEqual((self.origin, self.recorded()), ("https://reports.example.org", True))

    def test_status_reports_a_mismatch(self):
        self.origin = None
        self.assertEqual(admin.email_link(mock.Mock(action="status")), 1)
