"""Stage 11 (issue #41): sakura-reports install and operations, without root.

The full install, update, rollback, backup, restore, retention, disable and uninstall run
as root in tests/reports_ops_lab (CI job and lab container). These tests pin what that lab
cannot show cheaply: the rendered unit and configuration, the release's module closure,
settings validation, and that a backup holds no session, token or readable secret.
"""
import ast
import grp
import io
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
        self.assertEqual(manifest["key"], fingerprint)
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
