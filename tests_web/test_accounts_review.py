"""Regression tests for the PR #49 review (issue #41, stage 4). Viewer venv only."""
from concurrent.futures import ProcessPoolExecutor
import hashlib
import multiprocessing
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock

from sakura_reports_web import accounts as acc, cli

from tests_web.test_accounts import OTHER, PASSWORD, DataDir


class PasswordPolicyTests(unittest.TestCase):
    """Point 1 (minimum 8, as decided by the owner): 8 to 1024 characters, pass phrases and Unicode,
    a local list of common passwords."""

    def test_length_limits(self):
        self.assertIn("at least 8", acc.password_problem("alice", "violet1"))  # 7
        self.assertIsNone(acc.password_problem("alice", "violet12"))  # 8
        self.assertIsNone(acc.password_problem("alice", "żółw kot"))  # 8 Unicode characters
        long = ("violet tram gravel orbit " * 50)[:1024]
        self.assertIsNone(acc.password_problem("alice", long))
        self.assertIn("at most 1024", acc.password_problem("alice", long + "x"))

    def test_pass_phrases_and_unicode_without_composition_rules(self):
        for password in ("violet tram gravel orbit", "Zażółć gęślą jaźń 2024", "桜の花が静かに咲いている春の朝です",
                         "пароль из четырёх разных слов", "only lower case letters here", "SHOUTING IS FINE TOO",
                         "🌸 cherry blossom over the river 🌸"):
            with self.subTest(password):
                self.assertIsNone(acc.password_problem("alice", password))

    def test_common_and_context_passwords_are_refused(self):
        for password in ("Password2024!Password", "correct horse battery staple", "Sakura-Reports-2026!!",
                         "qwerty qwerty qwerty", "123456789012345", "Passw0rd-Passw0rd", "1qaz2wsx3edc4rfv",
                         "zaq12wsx zaq12wsx", "Admin Admin Admin 1", "ILoveYou-ILoveYou!", "haslo123haslo123",
                         "alice.kowalska-1990", "kowalska kowalska 2", "Ansible-Ansible-1!",
                         "ｐａｓｓｗｏｒｄｐａｓｓｗｏｒｄ", "the quick brown fox jumps over the lazy dog"):
            with self.subTest(password):
                self.assertIn("too common", acc.password_problem("alice.kowalska", password))

    def test_the_list_is_local_and_well_formed(self):
        lines = acc.COMMON_PASSWORDS.read_text(encoding="utf-8").splitlines()
        entries = [line for line in lines if line and not line.startswith("#")]
        self.assertGreater(len(entries), 100)
        self.assertEqual(len(entries), len(set(entries)))
        for entry in entries:
            self.assertRegex(entry, r"^[a-z0-9]+$")
        self.assertTrue(lines[0].startswith("# Sakura Reports"))

    def test_no_expiry_or_category_rule(self):
        self.assertNotIn("expires", " ".join(acc.SCHEMA))
        for password in ("lowercase words", "UPPERCASE WORDS", "7382 9104 kot", "ąęśćżźół"):
            with self.subTest(password):
                self.assertIsNone(acc.password_problem("bob", password))


class Racing:
    """An Argon2id hasher that runs ``during`` while the password is being verified."""

    def __init__(self, during):
        self.during = during
        self.calls = 0
        self.real = acc.HASHER

    def __getattr__(self, name):  # hash() and the rest go to the real hasher
        return getattr(self.real, name)

    def verify(self, stored, password):
        self.calls += 1
        self.during()
        return self.real.verify(stored, password)


class VerifyRaceTests(DataDir):
    """Points 2 and 9: changes made while Argon2id runs never pass a sign-in."""

    def setUp(self):
        super().setUp()
        self.add()

    def other(self):
        return acc.AccountStore.open(self.data)

    def verify_while(self, during, password=PASSWORD):
        racing = Racing(during)
        with self.store() as store, mock.patch.object(acc, "HASHER", racing):
            result = store.verify("alice", password)
        self.assertEqual(racing.calls, 1)
        return result

    def test_no_change_gives_the_exact_verified_account(self):
        with self.store() as store:
            before = store.account("alice")
        result = self.verify_while(lambda: None)
        self.assertEqual(result, acc.Verified(before.id, "alice", before.session_epoch))

    def test_changes_during_verification(self):
        def passwd():
            with self.other() as s:
                s.passwd("test", "alice", OTHER)

        def same_password_again():  # same password, new hash and epoch
            with self.other() as s:
                s.passwd("test", "alice", PASSWORD)

        def disable():
            with self.other() as s:
                s.disable("test", "alice")

        def disable_enable():
            with self.other() as s:
                s.disable("test", "alice")
                s.enable("test", "alice")

        def delete():
            with self.other() as s:
                s.delete("test", "alice")

        def recreate():  # same name, same password, another account
            with self.other() as s:
                s.delete("test", "alice")
                s.add("test", "alice", PASSWORD)

        def hash_swap():  # only the stored hash changes
            with self.other() as s, s.transaction() as c:
                c.execute("UPDATE users SET password_hash = ? WHERE username = 'alice'",
                          (acc.hash_password(PASSWORD),))

        for change in (passwd, same_password_again, disable, disable_enable, delete, recreate, hash_swap):
            with self.subTest(change.__name__):
                self.assertIsNone(self.verify_while(change))
                with self.store() as store:
                    if store.account("alice") is None:
                        store.add("test", "alice", PASSWORD)
                    elif store.account("alice").disabled:
                        store.enable("test", "alice")
                    store.passwd("test", "alice", PASSWORD)

    def test_the_result_matches_the_session_check(self):
        result = self.verify_while(lambda: None)
        with self.store() as store:
            self.assertTrue(store.session_valid(result.id, result.session_epoch))
            store.disable("test", "alice")
            self.assertFalse(store.session_valid(result.id, result.session_epoch))


class SchemaStructureTests(DataDir):
    """Point 3: the stored structure is compared, not only schema_version."""

    def tamper(self, *statements):
        self.add()
        with sqlite3.connect(self.data / acc.DB_NAME) as c:
            for statement in statements:
                c.execute(statement)
        with self.assertRaisesRegex(acc.UnsafeStorage, "structure|layout|schema version"):
            acc.AccountStore.open(self.data)
        for path in list(self.data.iterdir()):
            path.unlink()

    def test_changed_structures_are_refused(self):
        cases = {
            "extra column": ["ALTER TABLE users ADD COLUMN role TEXT"],
            "extra index": ["CREATE INDEX x ON audit(actor)"],
            "extra trigger": ["CREATE TRIGGER t AFTER INSERT ON audit BEGIN DELETE FROM audit; END"],
            "extra view": ["CREATE VIEW v AS SELECT * FROM users"],
            "extra table": ["CREATE TABLE roles (name TEXT)"],
            "weakened check": ["DROP TABLE users", "CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, "
                               "password_hash TEXT, disabled INTEGER, session_epoch INTEGER, created_at TEXT, "
                               "password_changed_at TEXT, updated_at TEXT)"],
            "missing table": ["DROP TABLE audit"],
            "second meta row": ["INSERT INTO meta (key, value) VALUES ('x', 'y')"],
            "no version": ["DELETE FROM meta"],
        }
        for name, statements in cases.items():
            with self.subTest(name):
                self.tamper(*statements)

    def test_the_created_schema_is_accepted(self):
        self.add()
        with self.store() as store:
            self.assertEqual(store._objects(), acc.EXPECTED_OBJECTS)


class UriTests(DataDir):
    """Point 4: special characters in the path reach SQLite as a path."""

    def test_special_characters_in_data_dir(self):
        for name in ("da ta", "q?mode=memory", "hash#frag", "per%20cent", "ü-ß", "semi;colon&amp"):
            with self.subTest(name):
                data = self.base / name
                data.mkdir(mode=0o700)
                os.chmod(data, 0o700)
                with acc.AccountStore.open(data, create=True) as store:
                    store.add("test", "alice", PASSWORD)
                self.assertTrue((data / acc.DB_NAME).is_file())
                with acc.AccountStore.open(data) as store:
                    self.assertEqual([a.username for a in store.accounts()], ["alice"])
                strays = {p.name for p in self.base.iterdir()} - {"data", "config.toml", name}
                strays -= {n for n in strays if (self.base / n).is_dir()}
                self.assertEqual(strays, set())

    def test_the_uri_encodes_every_reserved_character(self):
        self.assertEqual(acc.sqlite_uri("/a b/c?d#e%f"), "file:/a%20b/c%3Fd%23e%25f?mode=rw")
        self.assertEqual(acc.sqlite_uri("/x", "ro"), "file:/x?mode=ro")


class ParentDirectoryTests(DataDir):
    """Point 5: data_dir and every directory above it."""

    def test_every_parent_is_checked(self):
        deep = self.base / "a" / "b"
        deep.mkdir(parents=True, mode=0o700)
        data = deep / "data"
        data.mkdir(mode=0o700)
        os.chmod(data, 0o700)
        acc.check_data_dir(data)
        for parent, mode in ((self.base / "a", 0o770), (self.base / "a", 0o757), (deep, 0o775), (self.base, 0o1777)):
            with self.subTest(parent=parent.name, mode=oct(mode)):
                old = parent.stat().st_mode
                os.chmod(parent, mode)
                try:
                    with self.assertRaisesRegex(acc.UnsafeStorage, "parent"):
                        acc.check_data_dir(data)
                finally:
                    os.chmod(parent, old)
        real = os.lstat

        def foreign(path, *args, **kwargs):
            info = real(path, *args, **kwargs)
            if str(path) == str(self.base / "a"):
                values = list(info)
                values[4] = os.getuid() + 1
                return os.stat_result(values)
            return info
        with mock.patch.object(acc.os, "lstat", foreign):
            with self.assertRaisesRegex(acc.UnsafeStorage, "owned by root or the service account"):
                acc.check_data_dir(data)

    def test_links_anywhere_in_the_path_are_refused(self):
        os.symlink(self.base, self.base.parent / (self.base.name + "-link"))
        self.addCleanup(os.unlink, self.base.parent / (self.base.name + "-link"))
        with self.assertRaisesRegex(acc.UnsafeStorage, "without links"):
            acc.check_data_dir(self.base.parent / (self.base.name + "-link") / "data")

    def test_a_file_in_place_of_a_parent(self):
        with mock.patch.object(acc.os.path, "realpath", side_effect=lambda p: os.fspath(p)):
            with self.assertRaises(acc.UnsafeStorage):
                acc.check_data_dir(self.config / "data")


def _open_and_add(data, name):
    with acc.AccountStore.open(data, create=True) as store:
        try:
            store.add("test", name, PASSWORD)
            return "added"
        except acc.AccountError as error:
            return str(error)


class ConcurrencyTests(DataDir):
    """Point 6: first initialisation and account operations from many openers at once."""

    def test_concurrent_initialisation_in_threads(self):
        barrier = threading.Barrier(8)
        errors = []

        def first_open():
            try:
                barrier.wait()
                acc.AccountStore.open(self.data, create=True).close()
            except Exception as error:  # pragma: no cover - reported below
                errors.append(repr(error))
        threads = [threading.Thread(target=first_open) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(errors, [])
        with self.store() as store:
            self.assertEqual(store._objects(), acc.EXPECTED_OBJECTS)
            self.assertEqual(store.connection.execute("SELECT count(*) FROM meta").fetchone(), (1,))

    def test_concurrent_initialisation_in_processes(self):
        context = multiprocessing.get_context("spawn")
        with ProcessPoolExecutor(6, mp_context=context) as pool:
            results = list(pool.map(_open_and_add, [self.data] * 6, ["alice"] * 3 + ["bob", "carol", "dave"]))
        self.assertEqual(sorted(results), ["account exists"] * 2 + ["added"] * 4)
        with self.store() as store:
            self.assertEqual([a.username for a in store.accounts()], ["alice", "bob", "carol", "dave"])
            self.assertEqual(store._objects(), acc.EXPECTED_OBJECTS)

    def test_concurrent_operations_stay_consistent(self):
        for name in ("alice", "bob"):
            self.add(name)
        barrier = threading.Barrier(6)
        done = []

        def worker(name, operations):
            with acc.AccountStore.open(self.data) as store:
                barrier.wait()
                for operation in operations:
                    getattr(store, operation)("test", name, *((OTHER,) if operation == "passwd" else ()))
                    done.append((name, operation))
        plans = [("alice", ["disable", "enable"] * 3), ("alice", ["passwd"] * 2), ("alice", ["disable"] * 3),
                 ("bob", ["passwd"] * 2), ("bob", ["disable", "enable"] * 2), ("bob", ["enable"] * 3)]
        threads = [threading.Thread(target=worker, args=plan) for plan in plans]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(120)
        self.assertEqual(len(done), sum(len(p[1]) for p in plans))
        with self.store() as store:
            for name in ("alice", "bob"):
                bumps = sum(1 for n, op in done if n == name and op in ("passwd", "disable"))
                self.assertEqual(store.account(name).session_epoch, bumps, name)
            audited = [r for r in store.audit_entries() if r[2] != "add"]
            self.assertEqual(len(audited), len(done))
            self.assertTrue(all(r[4] == "done" for r in audited))


class RefusalAuditTests(DataDir):
    """Point 7: refused and cancelled administrative operations are audited, without secrets."""

    def test_refusals_and_cancellations(self):
        self.add()
        weak = "qwerty qwerty qwerty"
        self.cli("user", "add", "bob", passwords=[PASSWORD, OTHER])
        self.cli("user", "add", "bob", passwords=[weak])
        self.cli("user", "add", "bob", passwords=[KeyboardInterrupt()])
        self.cli("user", "passwd", "alice", passwords=[EOFError()])
        self.cli("user", "passwd", "alice", passwords=[OTHER, PASSWORD])
        self.cli("user", "delete", "alice", lines=["alicia"])
        self.cli("user", "add", "bob", "--password", PASSWORD)
        self.cli("user", "add", "bob", passwords=[cli.Usage("no terminal")])
        with self.store() as store:
            rows = store.audit_entries()
        self.assertEqual([(r[2], r[3], r[4], r[5]) for r in rows[1:]], [
            ("add", "bob", "refused", "passwords differ"),
            ("add", "bob", "refused", "password rejected"),
            ("add", "bob", "cancelled", "cancelled at the prompt"),
            ("passwd", "alice", "cancelled", "cancelled at the prompt"),
            ("passwd", "alice", "refused", "passwords differ"),
            ("delete", "alice", "cancelled", "confirmation did not match"),
            ("command", "", "refused", "password given as an argument"),
            ("add", "bob", "refused", "no terminal"),
        ])
        text = "|".join("|".join(map(str, r)) for r in rows)
        for secret in (PASSWORD, OTHER, weak, "$argon2"):
            self.assertNotIn(secret, text)
        self.assertNotIn(PASSWORD.encode(), self.everything_on_disk())


class AuditCommandTests(DataDir):
    """Point 8: ``user audit --limit N`` reads the log and changes nothing."""

    def digest(self):
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(self.data.iterdir())}

    def test_reading_the_log(self):
        self.add()
        for _ in range(3):
            self.cli("user", "disable", "alice")
            self.cli("user", "enable", "alice")
        code, out, err = self.cli("user", "audit", "--limit", "2")
        self.assertEqual(code, 0, err)
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("Time (UTC)"))
        self.assertEqual(len(lines), 3)
        self.assertIn("disable", lines[1])
        self.assertIn("enable", lines[2])
        code, out, _ = self.cli("user", "audit")
        self.assertEqual(len(out.splitlines()), 1 + 7)  # all 7, fewer than the default 50
        for _ in range(50):
            self.cli("user", "disable", "nobody")
        code, out, _ = self.cli("user", "audit")
        self.assertEqual(len(out.splitlines()), 1 + 50)
        self.assertNotIn("$argon2", out)

    def test_the_command_is_read_only(self):
        self.add()
        with self.store():  # keep -wal and -shm present, as with a running viewer
            before = self.digest()
            self.assertEqual(self.cli("user", "audit", "--limit", "5")[0], 0)
            self.assertEqual(self.digest(), before)
        with acc.AccountStore.open(self.data, read_only=True) as store:
            with self.assertRaises(sqlite3.Error):
                store.connection.execute("DELETE FROM audit")
            with self.assertRaises(sqlite3.Error):
                store.record("test", "add", "x", "refused", "x")

    def test_limits_and_missing_database(self):
        code, _, err = self.cli("user", "audit")
        self.assertEqual(code, 2)
        self.assertIn("no account database", err)
        self.add()
        for limit in ("0", "1001", "-1", "abc", "1e3", "", " 5", "05000"):
            with self.subTest(limit):
                self.assertEqual(self.cli("user", "audit", "--limit", limit)[0], 2)
        self.assertEqual(self.cli("user", "audit", "--limit", "1000")[0], 0)
        self.assertEqual(self.cli("user", "audit", "--limit", "1")[0], 0)


if __name__ == "__main__":
    unittest.main()



class WalSwitchTests(unittest.TestCase):
    """SQLite answers "database is locked" at once, without its busy handler, to a WAL switch made while
    another connection opens the file. Seen in CI as rare failures of the concurrency tests (PR #51)."""

    class Flaky:
        """A connection whose WAL switch fails ``failures`` times, or always with ``error``."""

        def __init__(self, connection, failures, error="database is locked"):
            self.connection, self.failures, self.error, self.attempts = connection, failures, error, 0

        def execute(self, sql, *args):
            if sql == "PRAGMA journal_mode = WAL":
                self.attempts += 1
                if self.attempts <= self.failures:
                    raise sqlite3.OperationalError(self.error)
            return self.connection.execute(sql, *args)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "db.sqlite3")

    def store(self, failures, error="database is locked"):
        connection = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(connection.close)
        flaky = self.Flaky(connection, failures, error)
        return acc.AccountStore(None, flaky), flaky

    def test_the_switch_is_retried(self):
        store, flaky = self.store(3)
        store._wal()
        self.assertEqual(flaky.attempts, 4)
        self.assertEqual(flaky.connection.execute("PRAGMA journal_mode").fetchone()[0], "wal")

    def test_a_database_already_in_wal_needs_no_switch(self):
        self.store(0)[0]._wal()
        store, flaky = self.store(100)
        store._wal()
        self.assertEqual(flaky.attempts, 0)

    def test_it_gives_up_after_the_busy_time(self):
        store, _ = self.store(10 ** 6)
        with mock.patch.object(acc, "BUSY_SECONDS", 0.05), self.assertRaises(sqlite3.OperationalError):
            store._wal()

    def test_other_errors_are_not_retried(self):
        store, flaky = self.store(10 ** 6, "disk I/O error")
        with self.assertRaises(sqlite3.OperationalError):
            store._wal()
        self.assertEqual(flaky.attempts, 1)
