"""Stage 4 (issue #41): local accounts and the ``sakura-reports`` CLI. Viewer venv only."""
import contextlib
import dataclasses
import io
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
import warnings

from sakura_reports_web import accounts as acc, auth, cli, config as cfg
from sakura_reports_web import __main__ as launcher

PASSWORD = "Correct-Horse-Battery-7"
OTHER = "Another-Long-Passphrase-9"


class DataDir(unittest.TestCase):
    """A private data directory and a configuration that names it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        os.chmod(self.base, 0o700)
        self.data = self.base / "data"
        self.data.mkdir(mode=0o700)
        os.chmod(self.data, 0o700)
        self.config = self.base / "config.toml"
        self.config.write_text(f'''
publication_dir = "/srv/published"
publication_owner = "sakura"
publication_group = "sakura-reports"
data_dir = "{self.data}"
allowed_hosts = ["reports.example.edu"]
public_url = "https://reports.example.edu"

[auth]
methods = ["local"]
''')
        os.chmod(self.config, 0o600)
        self.prompts = []

    def cli(self, *argv, passwords=(), lines=()):
        passwords, lines = list(passwords), list(lines)

        def read_password(prompt):
            self.prompts.append(prompt)
            if not passwords:
                raise AssertionError("unexpected password prompt")
            value = passwords.pop(0)
            if isinstance(value, BaseException):
                raise value
            return value

        def read_line(prompt):
            self.prompts.append(prompt)
            return lines.pop(0)

        out, err = io.StringIO(), io.StringIO()
        code = cli.main(["--config", str(self.config), *argv], read_password, read_line, out, err)
        return code, out.getvalue(), err.getvalue()

    def add(self, name="alice", password=PASSWORD):
        code, out, err = self.cli("user", "add", name, passwords=[password, password])
        self.assertEqual(code, 0, err)

    def store(self):
        return acc.AccountStore.open(self.data)

    def everything_on_disk(self):
        return b"".join(p.read_bytes() for p in self.data.iterdir())


class PasswordAndNameTests(unittest.TestCase):
    def test_account_names(self):
        for good in ("alice", "a", "j.kowalski", "ops_team-2", "a" * 64):
            self.assertTrue(acc.valid_username(good), good)
        for bad in ("", "Alice", "1alice", "-alice", ".alice", "al ice", "alice@example", "a" * 65, "ąla",
                    "alice\n", None, 5, "../x"):
            self.assertFalse(acc.valid_username(bad), repr(bad))

    def test_password_rules(self):
        self.assertIsNone(acc.password_problem("alice", PASSWORD))
        for password, reason in (("short7", "at least 8"), ("x" * 1025, "at most 1024"),
                                 ("Tab\tinside-a-password", "control"), ("ALICE", "at least"),
                                 ("alice violet tram 1", None), ("aaaaaaaaaaaaaaaa", "repeat"),
                                 ("abababababababab", "repeat"), (None, "text")):
            with self.subTest(password=password):
                problem = acc.password_problem("alice", password)
                if reason is None:
                    self.assertIsNone(problem)
                else:
                    self.assertIn(reason, problem)
                    if isinstance(password, str):
                        self.assertNotIn(password, problem)
        self.assertIn("account name", acc.password_problem("alice.example.org", "Alice.Example.Org"))

    def test_argon2id_with_the_documented_cost(self):
        stored = acc.hash_password(PASSWORD)
        self.assertTrue(stored.startswith("$argon2id$v=19$m=65536,t=3,p=4$"), stored)
        self.assertNotEqual(stored, acc.hash_password(PASSWORD))  # a fresh salt each time
        self.assertTrue(acc.HASHER.verify(stored, PASSWORD))
        self.assertNotIn(PASSWORD, stored)

    def test_passwords_are_normalised(self):
        composed, decomposed = "Zażółć-gęślą-jaźń", "Zaz\u0307o\u0301ł\u0107-ge\u0328s\u0301la\u0328-jaz\u0301n\u0301"
        self.assertNotEqual(composed, decomposed)
        self.assertTrue(acc.HASHER.verify(acc.hash_password(decomposed), composed))


class StorageTests(DataDir):
    def test_no_default_accounts(self):
        code, out, err = self.cli("user", "list")
        self.assertEqual(code, 2)  # nothing to list: no database until the first account
        self.assertIn("no account database yet", err)
        self.assertEqual(list(self.data.iterdir()), [])
        with acc.AccountStore.open(self.data, create=True) as store:
            self.assertEqual(store.accounts(), [])
            self.assertEqual(store.connection.execute("SELECT count(*) FROM users").fetchone(), (0,))
        code, out, err = self.cli("user", "list")
        self.assertEqual((code, out.strip()), (0, "No accounts. Add one with: sakura-reports user add NAME"))

    def test_database_and_auxiliary_files_are_private(self):
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        self.add()
        with self.store() as store:  # an open WAL connection keeps -wal and -shm on disk
            store.disable("test", "alice")
            names = sorted(p.name for p in self.data.iterdir())
            self.assertIn("accounts.sqlite3", names)
            for path in self.data.iterdir():
                info = path.lstat()
                self.assertEqual((stat.S_IMODE(info.st_mode), info.st_uid, info.st_nlink),
                                 (0o600, os.getuid(), 1), path.name)
        self.assertEqual(stat.S_IMODE(self.data.stat().st_mode), 0o700)
        self.assertEqual(os.umask(old), 0o022)  # the caller's umask is restored
        os.umask(old)

    def test_unsafe_data_directories_are_refused(self):
        for mode in (0o750, 0o755, 0o770, 0o701):
            with self.subTest(oct(mode)):
                os.chmod(self.data, mode)
                code, _, err = self.cli("user", "list")
                self.assertEqual(code, 2)
                self.assertIn("0700", err)
        os.chmod(self.data, 0o700)
        link = self.base / "link"
        link.symlink_to(self.data)
        with self.assertRaisesRegex(acc.UnsafeStorage, "without links"):
            acc.check_data_dir(link)
        with self.assertRaisesRegex(acc.UnsafeStorage, "does not exist"):
            acc.check_data_dir(self.base / "missing")
        with self.assertRaisesRegex(acc.UnsafeStorage, "absolute"):
            acc.check_data_dir("relative")
        with mock.patch.object(acc.os, "geteuid", return_value=0):
            with self.assertRaisesRegex(acc.UnsafeStorage, "not as root"):
                acc.check_data_dir(self.data)
        with mock.patch.object(acc.os, "geteuid", return_value=os.getuid() + 1):
            with self.assertRaisesRegex(acc.UnsafeStorage, "not owned by this account"):
                acc.check_data_dir(self.data)
        os.chmod(self.base, 0o777)
        with self.assertRaisesRegex(acc.UnsafeStorage, "parent"):
            acc.check_data_dir(self.data)
        os.chmod(self.base, 0o700)

    def test_unsafe_database_files_are_refused(self):
        self.add()
        db = self.data / acc.DB_NAME
        for mode in (0o644, 0o640, 0o604, 0o400):
            with self.subTest(oct(mode)):
                os.chmod(db, mode)
                code, _, err = self.cli("user", "list")
                self.assertEqual(code, 2)
                self.assertIn("mode 0600", err)
        os.chmod(db, 0o600)
        extra = self.base / "copy"
        os.link(db, extra)
        self.assertEqual(self.cli("user", "list")[0], 2)  # a second link
        extra.unlink()
        for suffix in acc.AUXILIARY:
            with self.subTest(suffix):
                aux = self.data / (acc.DB_NAME + suffix)
                existed = aux.exists()
                backup = aux.read_bytes() if existed else None
                aux.unlink(missing_ok=True)
                aux.symlink_to(self.base / "elsewhere")
                self.assertEqual(self.cli("user", "list")[0], 2)
                aux.unlink()
                aux.write_bytes(backup or b"")
                os.chmod(aux, 0o644)
                self.assertEqual(self.cli("user", "list")[0], 2)
                if existed:
                    os.chmod(aux, 0o600)
                else:
                    aux.unlink()
        self.assertEqual(self.cli("user", "list")[0], 0)
        moved = self.base / "db"
        os.rename(db, moved)
        db.symlink_to(moved)
        self.assertEqual(self.cli("user", "list")[0], 2)

    def test_unknown_layouts_and_versions_are_refused(self):
        self.add()
        with sqlite3.connect(self.data / acc.DB_NAME) as c:
            c.execute("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
        code, _, err = self.cli("user", "list")
        self.assertEqual(code, 2)
        self.assertIn("schema version", err)
        for path in self.data.iterdir():
            path.unlink()
        fd = os.open(self.data / acc.DB_NAME, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        with sqlite3.connect(self.data / acc.DB_NAME) as c:
            c.execute("CREATE TABLE other (x)")
        code, _, err = self.cli("user", "list")
        self.assertEqual(code, 2)
        self.assertIn("unknown layout", err)

    def test_the_schema_has_no_roles(self):
        self.add()
        with self.store() as store:
            columns = [row[1] for row in store.connection.execute("PRAGMA table_info(users)")]
        self.assertEqual(columns, ["id", "username", "password_hash", "disabled", "session_epoch", "created_at",
                                   "password_changed_at", "updated_at"])
        self.assertFalse({"role", "roles", "admin", "is_admin", "permissions"} & set(columns))


class CommandTests(DataDir):
    def test_every_command(self):
        self.add("alice")
        self.add("bob", OTHER)
        code, out, err = self.cli("user", "list")
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("Account"))
        self.assertTrue(lines[1].startswith("alice") and "enabled" in lines[1])
        self.assertTrue(lines[2].startswith("bob"))

        self.assertEqual(self.cli("user", "disable", "bob")[:2], (0, "Disabled bob. Its sessions have ended.\n"))
        self.assertIn("disabled", self.cli("user", "list")[1].splitlines()[2])
        self.assertEqual(self.cli("user", "enable", "bob")[:2], (0, "Enabled bob.\n"))
        code, out, _ = self.cli("user", "passwd", "bob", passwords=[PASSWORD, PASSWORD])
        self.assertEqual((code, out), (0, "Password changed for bob. Its sessions have ended.\n"))
        with self.store() as store:
            self.assertIsNotNone(store.verify("bob", PASSWORD))
            self.assertIsNone(store.verify("bob", OTHER))
        code, out, _ = self.cli("user", "delete", "bob", lines=["bob"])
        self.assertEqual((code, out), (0, "Deleted bob. Its sessions have ended.\n"))
        self.assertEqual(self.cli("user", "delete", "alice", "--yes")[0], 0)
        self.assertEqual(self.cli("user", "list")[1].strip(), "No accounts. Add one with: sakura-reports user add NAME")

    def test_refusals(self):
        self.add()
        cases = (
            (("user", "add", "alice"), [PASSWORD, PASSWORD], [], "account exists"),
            (("user", "add", "Bad Name"), [], [], "invalid account name"),
            (("user", "passwd", "nobody"), [], [], "no such account"),
            (("user", "disable", "nobody"), [], [], "no such account"),
            (("user", "enable", "nobody"), [], [], "no such account"),
            (("user", "delete", "nobody"), [], [], "no such account"),
            (("user", "add", "carol"), [PASSWORD, OTHER], [], "the passwords differ"),
            (("user", "add", "carol"), ["short1"], [], "at least 8"),
            (("user", "passwd", "alice"), ["alice"], [], "at least 8"),
            (("user", "delete", "alice"), [], ["alicia"], "did not match"),
            (("user", "add", "carol"), [KeyboardInterrupt()], [], "cancelled"),
            (("user", "add", "carol"), [EOFError()], [], "cancelled"),
        )
        for argv, passwords, lines, message in cases:
            with self.subTest(argv=argv, message=message):
                code, out, err = self.cli(*argv, passwords=passwords, lines=lines)
                self.assertEqual(code, 1)
                self.assertIn(message, err)
                self.assertNotIn(PASSWORD, err + out)
        with self.store() as store:
            self.assertEqual([a.username for a in store.accounts()], ["alice"])
            self.assertIsNotNone(store.verify("alice", PASSWORD))  # unchanged by the refused passwd

    def test_no_password_prompt_for_an_impossible_change(self):
        self.add()
        self.prompts.clear()
        self.assertEqual(self.cli("user", "add", "alice")[0], 1)
        self.assertEqual(self.cli("user", "passwd", "nobody")[0], 1)
        self.assertEqual(self.prompts, [])

    def test_passwords_are_never_taken_from_arguments(self):
        for argv in (("user", "add", "alice", "--password", PASSWORD), ("--password=" + PASSWORD, "user", "list"),
                     ("user", "add", "alice", "-p", PASSWORD), ("user", "passwd", "alice", "--pass=" + PASSWORD),
                     ("user", "add", "alice", PASSWORD), ("user", "add", PASSWORD),
                     ("user", "add", "alice", "--secret", PASSWORD), ("user", PASSWORD)):
            with self.subTest(argv=argv):
                self.prompts.clear()
                code, out, err = self.cli(*argv)
                self.assertEqual(code, 2 if argv != ("user", "add", PASSWORD) else 1)
                self.assertNotIn(PASSWORD, out + err)
                self.assertEqual(self.prompts, [])
        self.assertFalse((self.data / acc.DB_NAME).exists() and self.store().accounts())

    def test_passwords_need_a_terminal_without_echo(self):
        real_open = os.open

        def no_tty(path, *args, **kwargs):
            if path == "/dev/tty":
                raise OSError("no tty")
            return real_open(path, *args, **kwargs)

        with mock.patch.object(cli.os, "open", no_tty):
            with self.assertRaisesRegex(cli.Usage, "terminal is required"):
                cli.terminal_password("Password: ")
            out, err = io.StringIO(), io.StringIO()
            code = cli.main(["--config", str(self.config), "user", "add", "alice"], out=out, err=err)
            self.assertEqual(code, 2)
            self.assertIn("never read from a pipe", err.getvalue())

        def echoing(prompt):
            warnings.warn("Can not control echo on the terminal.", cli.getpass.GetPassWarning)
            return PASSWORD

        with mock.patch.object(cli.os, "open", return_value=os.open(os.devnull, os.O_RDONLY)), \
                mock.patch.object(cli.getpass, "getpass", echoing):
            with self.assertRaisesRegex(cli.Usage, "cannot hide"):
                cli.terminal_password("Password: ")
        with mock.patch("builtins.open", side_effect=OSError("no tty")):
            with self.assertRaisesRegex(cli.Usage, "--yes"):
                cli.terminal_line("Name: ")

    def test_root_and_other_accounts_are_refused(self):
        with mock.patch.object(acc.os, "geteuid", return_value=0), mock.patch.object(
                cli.pwd, "getpwuid", return_value=mock.Mock(pw_name="root")):
            code, _, err = self.cli("user", "list")
        self.assertEqual(code, 2)
        self.assertIn("not as root", err)

    def test_help_and_usage_errors(self):
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            self.assertEqual(cli.main(["--help"]), 0)
        self.assertIn("sakura-reports", shown.getvalue())
        for argv in ((), ("user",), ("user", "rename", "alice"), ("users", "list")):
            with self.subTest(argv=argv):
                self.assertEqual(self.cli(*argv)[0], 2)

    def test_configuration_problems_stop_the_cli(self):
        self.config.write_text("data_dir = 5\n")
        self.assertEqual(self.cli("user", "list")[0], 2)
        os.chmod(self.config, 0o666)
        self.assertEqual(self.cli("user", "list")[0], 2)

    def test_data_dir_is_separate_from_publication(self):
        base = cfg.parse(self.config.read_text())
        self.assertEqual(base.data_dir, self.data)
        for data_dir in ("/srv/published", "/srv/published/accounts", "/srv"):
            with self.subTest(data_dir), self.assertRaisesRegex(cfg.ConfigError, "separate"):
                cfg.parse(self.config.read_text().replace(str(self.data), data_dir))
        for data_dir in ("relative", "/", "/var/lib/../x", 5):
            with self.subTest(data_dir), self.assertRaises(cfg.ConfigError):
                text = self.config.read_text().replace(f'"{self.data}"', repr(data_dir).replace("'", '"'))
                cfg.parse(text)


class AuditTests(DataDir):
    def test_every_change_and_refusal_is_audited_without_secrets(self):
        self.add()
        self.cli("user", "passwd", "alice", passwords=[OTHER, OTHER])
        self.cli("user", "disable", "alice")
        self.cli("user", "enable", "alice")
        self.cli("user", "add", "alice", passwords=[PASSWORD, PASSWORD])
        self.cli("user", "disable", "nobody")
        self.cli("user", "add", "Bad Name")
        self.cli("user", "delete", "alice", "--yes")
        with self.store() as store:
            rows = store.audit_entries()
            hashes = [r[0] for r in store.connection.execute("SELECT password_hash FROM users")]
        self.assertEqual([(r[2], r[3], r[4], r[5]) for r in rows], [
            ("add", "alice", "done", ""),
            ("passwd", "alice", "done", ""),
            ("disable", "alice", "done", ""),
            ("enable", "alice", "done", ""),
            ("add", "alice", "refused", "account exists"),
            ("disable", "nobody", "refused", "no such account"),
            ("add", "(invalid name)", "refused", "invalid account name"),
            ("delete", "alice", "done", ""),
        ])
        for row in rows:
            self.assertRegex(row[0], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")
            self.assertTrue(row[1])
            text = "|".join(map(str, row))
            for secret in (PASSWORD, OTHER, "$argon2"):
                self.assertNotIn(secret, text)
        self.assertEqual(hashes, [])
        disk = self.everything_on_disk()
        for secret in (PASSWORD, OTHER):
            self.assertNotIn(secret.encode(), disk)

    def test_the_actor_names_the_sudo_caller(self):
        with mock.patch.dict(os.environ, {"SUDO_USER": "admin"}):
            self.add()
        with mock.patch.dict(os.environ, {"SUDO_USER": "x; DROP TABLE audit"}):
            self.cli("user", "disable", "alice")
        with self.store() as store:
            actors = [r[1] for r in store.audit_entries()]
        self.assertTrue(actors[0].endswith(" (sudo by admin)"), actors[0])
        self.assertNotIn("DROP", actors[1])


class TransactionTests(DataDir):
    def test_a_change_without_its_audit_entry_is_rolled_back(self):
        self.add()
        failing = mock.patch.object(acc.AccountStore, "_audit", side_effect=sqlite3.OperationalError("disk"))
        with failing:
            code, _, err = self.cli("user", "add", "bob", passwords=[OTHER, OTHER])
        self.assertEqual(code, 2)
        self.assertNotIn("disk", err)
        with failing:
            self.assertEqual(self.cli("user", "disable", "alice")[0], 2)
            self.assertEqual(self.cli("user", "passwd", "alice", passwords=[OTHER, OTHER])[0], 2)
            self.assertEqual(self.cli("user", "delete", "alice", "--yes")[0], 2)
        with self.store() as store:
            self.assertEqual([(a.username, a.disabled, a.session_epoch) for a in store.accounts()],
                             [("alice", False, 0)])
            self.assertIsNotNone(store.verify("alice", PASSWORD))
            self.assertEqual(len(store.audit_entries()), 1)

    def test_concurrent_adds_of_one_name(self):
        acc.AccountStore.open(self.data, create=True).close()
        results = []
        barrier = threading.Barrier(4)

        def add(password):
            with acc.AccountStore.open(self.data) as store:
                barrier.wait()
                try:
                    store.add("test", "alice", password)
                    results.append("added")
                except acc.AccountError as error:
                    results.append(str(error))
        threads = [threading.Thread(target=add, args=(PASSWORD + str(i),)) for i in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(sorted(results), ["account exists"] * 3 + ["added"])
        with self.store() as store:
            self.assertEqual(len(store.accounts()), 1)
            self.assertEqual([r[4] for r in store.audit_entries()].count("done"), 1)


class SessionPreparationTests(DataDir):
    def session(self, name="alice"):
        with self.store() as store:
            account = store.account(name)
            return account.id, account.session_epoch

    def valid(self, session):
        with self.store() as store:
            return store.session_valid(*session)

    def test_sessions_end_on_password_change_disable_and_delete(self):
        self.add()
        first = self.session()
        self.assertTrue(self.valid(first))
        self.cli("user", "passwd", "alice", passwords=[OTHER, OTHER])
        self.assertFalse(self.valid(first))
        second = self.session()
        self.assertTrue(self.valid(second))
        self.cli("user", "disable", "alice")
        self.assertFalse(self.valid(second))
        self.cli("user", "enable", "alice")
        self.assertFalse(self.valid(second))  # re-enabling does not revive old sessions
        third = self.session()
        self.assertTrue(self.valid(third))
        self.cli("user", "delete", "alice", "--yes")
        self.assertFalse(self.valid(third))
        self.add()
        fourth = self.session()
        self.assertNotEqual(fourth[0], third[0])  # IDs are never reused
        self.assertFalse(self.valid(third))
        self.assertTrue(self.valid(fourth))

    def test_verify_is_the_same_work_for_every_failure(self):
        self.add()
        self.add("bob", OTHER)
        self.cli("user", "disable", "bob")
        with self.store() as store:
            self.assertEqual(store.verify("alice", PASSWORD).username, "alice")
            for name, password in (("alice", OTHER), ("bob", OTHER), ("nobody", PASSWORD), ("Bad Name", PASSWORD),
                                   ("alice", None)):
                hasher = mock.Mock(wraps=acc.HASHER)
                with self.subTest(name=name), mock.patch.object(acc, "HASHER", hasher):
                    self.assertIsNone(store.verify(name, password))
                    self.assertEqual(hasher.verify.call_count, 1)


class CommandWrapperTests(DataDir):
    """The ``sakura-reports`` command, run as a real process without a terminal."""

    def run_command(self, *argv, stdin=""):
        command = Path(cli.__file__).resolve().parent / "sakura-reports"
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "SAKURA_REPORTS_VENV": sys.prefix}
        return subprocess.run([str(command), "--config", str(self.config), *argv], input=stdin, env=env,
                              capture_output=True, text=True, timeout=60, start_new_session=True)

    def test_help_and_argument_passwords(self):
        result = self.run_command("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("user", result.stdout)
        result = self.run_command("user", "add", "alice", "--password", PASSWORD)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn(PASSWORD, result.stdout + result.stderr)

    def test_a_password_on_standard_input_is_refused(self):
        result = self.run_command("user", "add", "alice", stdin=f"{PASSWORD}\n{PASSWORD}\n")
        self.assertEqual(result.returncode, 2)
        self.assertIn("terminal is required", result.stderr)
        self.assertNotIn(PASSWORD, result.stdout + result.stderr)
        self.assertFalse(any(self.data.iterdir()) and acc.AccountStore.open(self.data).accounts())

    def test_list_through_the_command(self):
        self.add()
        result = self.run_command("user", "list")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("alice", result.stdout)


class StageFiveStartTests(DataDir):
    def test_local_sign_in_starts_on_a_safe_database_and_oidc_needs_its_settings(self):
        self.add()
        config = cfg.load(self.config)
        self.assertIsInstance(auth.from_config(config), auth.SessionAuthenticator)
        with self.assertRaises(auth.NotAvailable):
            auth.from_config(dataclasses.replace(config, auth_methods=("local", "oidc")))


if __name__ == "__main__":
    unittest.main()
