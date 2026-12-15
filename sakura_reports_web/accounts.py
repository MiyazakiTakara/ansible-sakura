"""Local accounts (issue #41, stage 4): SQLite with Argon2id, managed only by the CLI.

There are no default accounts, no self-registration and no administration
page. Every account has the same, single right: reading published reports.
The schema has no role column, so no account can be given more.

Storage
    ``<data_dir>/accounts.sqlite3``. ``data_dir`` belongs to the viewer's
    service account, mode 0700. The database and SQLite's own files (``-wal``,
    ``-shm``, ``-journal``) must be regular files owned by that account, mode
    0600, with one link; they are checked every time the database is opened
    and after every change. The process umask is 0077 while it is open.

Transactions and audit
    Every change runs in one ``BEGIN IMMEDIATE`` transaction together with its
    audit entry, so a change is never recorded without its entry or the other
    way round. Refused attempts are audited too. Entries hold the time, the
    operating-system account that ran the command, the action, the account
    name and the outcome: never a password, hash or other secret.

Sessions (prepared for stage 5)
    Every account has a ``session_epoch``. Changing the password, disabling
    and deleting the account each move it forward (deleting removes the row,
    and IDs are never reused), so a session that recorded ``(user_id,
    epoch)`` at sign-in is no longer valid: see ``session_valid``.

Passwords
    Argon2id (RFC 9106 second recommended setting: 64 MiB, 3 passes,
    parallelism 4, 16-byte salt, 32-byte hash) through argon2-cffi. Passwords
    are NFC-normalised, 12 to 1024 characters, printable, and not the account
    name. They are read only interactively (see ``cli``).
"""
from dataclasses import dataclass
import datetime as dt
import os
import re
import sqlite3
import stat
import unicodedata

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

DB_NAME = "accounts.sqlite3"
AUXILIARY = ("-wal", "-shm", "-journal")
SCHEMA_VERSION = 1
USERNAME = re.compile(r"[a-z][a-z0-9._-]{0,63}")
MIN_PASSWORD, MAX_PASSWORD = 12, 1024
ACTIONS = frozenset(("add", "passwd", "disable", "enable", "delete"))
OUTCOMES = frozenset(("done", "refused"))

HASHER = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4, hash_len=32, salt_len=16,
                        type=Type.ID)

SCHEMA = (
    """CREATE TABLE meta (key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL) STRICT""",
    """CREATE TABLE users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL CHECK (password_hash LIKE '$argon2id$%'),
        disabled INTEGER NOT NULL DEFAULT 0 CHECK (disabled IN (0, 1)),
        session_epoch INTEGER NOT NULL DEFAULT 0 CHECK (session_epoch >= 0),
        created_at TEXT NOT NULL,
        password_changed_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    ) STRICT""",
    """CREATE TABLE audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at TEXT NOT NULL,
        actor TEXT NOT NULL,
        action TEXT NOT NULL CHECK (action IN ('add', 'passwd', 'disable', 'enable', 'delete')),
        username TEXT NOT NULL,
        outcome TEXT NOT NULL CHECK (outcome IN ('done', 'refused')),
        reason TEXT NOT NULL DEFAULT ''
    ) STRICT""",
)


class AccountError(Exception):
    """A refused account operation. The message names the problem, never a secret."""


class UnsafeStorage(Exception):
    """The data directory or the database files are not private to the service account."""


@dataclass(frozen=True)
class Account:
    id: int
    username: str
    disabled: bool
    session_epoch: int
    created_at: str
    password_changed_at: str


def now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def valid_username(value):
    return isinstance(value, str) and USERNAME.fullmatch(value) is not None


def password_problem(username, password):
    """Why the password is not acceptable, or None. Never quotes the password."""
    if not isinstance(password, str):
        return "the password must be text"
    password = unicodedata.normalize("NFC", password)
    if len(password) < MIN_PASSWORD:
        return f"the password must have at least {MIN_PASSWORD} characters"
    if len(password) > MAX_PASSWORD:
        return f"the password must have at most {MAX_PASSWORD} characters"
    if not password.isprintable():
        return "the password must not contain control characters"
    if password.strip().casefold() == (username or "").casefold():
        return "the password must not be the account name"
    if len(set(password)) < 4:
        return "the password must not repeat the same few characters"
    return None


def hash_password(password):
    return HASHER.hash(unicodedata.normalize("NFC", password))


# Verified when an account is missing or disabled, so the answer takes as long either way.
_DUMMY_HASH = HASHER.hash("sakura-reports dummy password for timing")


def _private(info, uid):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == uid and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_nlink == 1)


def check_data_dir(path):
    """The data directory must be real, owned by this account and private (0700). Raises UnsafeStorage."""
    path = os.fspath(path)
    uid = os.geteuid()
    if uid == 0:
        raise UnsafeStorage("run account commands as the viewer's service account, not as root")
    if not os.path.isabs(path) or os.path.realpath(path) != path or os.path.normpath(path) != path:
        raise UnsafeStorage("data_dir must be a real absolute path without links")
    try:
        info = os.lstat(path)
    except OSError:
        raise UnsafeStorage("data_dir does not exist; create it for the service account with mode 0700") from None
    if not stat.S_ISDIR(info.st_mode):
        raise UnsafeStorage("data_dir is not a directory")
    if info.st_uid != uid:
        raise UnsafeStorage("data_dir is not owned by this account; run as the viewer's service account")
    if stat.S_IMODE(info.st_mode) != 0o700:
        raise UnsafeStorage("data_dir must have mode 0700")
    parent = os.path.dirname(path)
    pinfo = os.lstat(parent)
    if pinfo.st_uid not in (0, uid) or (pinfo.st_mode & 0o022 and not pinfo.st_mode & stat.S_ISVTX):
        raise UnsafeStorage("the parent of data_dir can be changed by other accounts")


def check_files(path):
    """The database and SQLite's auxiliary files: private regular files or absent. Raises UnsafeStorage."""
    uid = os.geteuid()
    for suffix in ("",) + AUXILIARY:
        name = os.path.join(path, DB_NAME + suffix)
        try:
            info = os.lstat(name)
        except FileNotFoundError:
            continue
        if not _private(info, uid):
            raise UnsafeStorage(f"{DB_NAME + suffix} must be a regular file owned by this account, mode 0600, "
                                "with one link")


class AccountStore:
    """The account database. Open with ``AccountStore.open(data_dir)``; use as a context manager."""

    def __init__(self, data_dir, connection):
        self.data_dir = data_dir
        self.connection = connection

    @classmethod
    def open(cls, data_dir, create=False):
        data_dir = os.fspath(data_dir)
        check_data_dir(data_dir)
        check_files(data_dir)
        path = os.path.join(data_dir, DB_NAME)
        old_umask = os.umask(0o077)
        try:
            if not os.path.lexists(path):
                if not create:
                    raise UnsafeStorage("no account database yet; add the first account with "
                                        "'sakura-reports user add'")
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                os.close(fd)
            connection = sqlite3.connect("file:" + path + "?mode=rw", uri=True, isolation_level=None,
                                         timeout=10)
        finally:
            os.umask(old_umask)
        store = cls(data_dir, connection)
        try:
            store._configure()
            store._migrate()
            check_files(data_dir)
        except BaseException:
            connection.close()
            raise
        return store

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self.connection.close()

    def _configure(self):
        c = self.connection
        for pragma in ("foreign_keys = ON", "trusted_schema = OFF", "secure_delete = ON", "cell_size_check = ON",
                       "journal_mode = WAL", "synchronous = FULL", "busy_timeout = 10000"):
            c.execute("PRAGMA " + pragma)

    def _migrate(self):
        c = self.connection
        tables = {row[0] for row in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "meta" not in tables:
            if tables - {"sqlite_sequence"}:
                raise UnsafeStorage("the account database has an unknown layout")
            with self.transaction():
                for statement in SCHEMA:
                    c.execute(statement)
                c.execute("INSERT INTO meta (key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
            return
        row = c.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        if row is None or row[0] != str(SCHEMA_VERSION):
            raise UnsafeStorage("the account database has an unsupported schema version")

    def transaction(self):
        return _Transaction(self.connection)

    # Queries -----------------------------------------------------------

    def accounts(self):
        rows = self.connection.execute(
            "SELECT id, username, disabled, session_epoch, created_at, password_changed_at FROM users "
            "ORDER BY username")
        return [Account(r[0], r[1], bool(r[2]), r[3], r[4], r[5]) for r in rows]

    def account(self, username):
        row = self.connection.execute(
            "SELECT id, username, disabled, session_epoch, created_at, password_changed_at FROM users "
            "WHERE username = ?", (username,)).fetchone()
        return Account(row[0], row[1], bool(row[2]), row[3], row[4], row[5]) if row else None

    def audit_entries(self):
        return self.connection.execute(
            "SELECT at, actor, action, username, outcome, reason FROM audit ORDER BY id").fetchall()

    # Changes -----------------------------------------------------------

    def _audit(self, actor, action, username, outcome, reason=""):
        self.connection.execute(
            "INSERT INTO audit (at, actor, action, username, outcome, reason) VALUES (?, ?, ?, ?, ?, ?)",
            (now(), actor, action, username if valid_username(username) else "(invalid name)", outcome, reason))

    def _refuse(self, actor, action, username, reason, message=None):
        with self.transaction():
            self._audit(actor, action, username, "refused", reason)
        raise AccountError(message or reason)

    def add(self, actor, username, password):
        if not valid_username(username):
            self._refuse(actor, "add", username, "invalid account name")
        problem = password_problem(username, password)
        if problem:
            self._refuse(actor, "add", username, "password rejected", problem)
        password_hash = hash_password(password)
        with self.transaction():
            if self.account(username) is not None:
                self._audit(actor, "add", username, "refused", "account exists")
                refused = True
            else:
                stamp = now()
                self.connection.execute(
                    "INSERT INTO users (username, password_hash, created_at, password_changed_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?)", (username, password_hash, stamp, stamp, stamp))
                self._audit(actor, "add", username, "done")
                refused = False
        if refused:
            raise AccountError("account exists")
        self._after_change()

    def passwd(self, actor, username, password):
        if self.account(username) is None:
            self._refuse(actor, "passwd", username, "no such account")
        problem = password_problem(username, password)
        if problem:
            self._refuse(actor, "passwd", username, "password rejected", problem)
        password_hash = hash_password(password)
        self._update(actor, "passwd", username,
                     "password_hash = ?, password_changed_at = ?, session_epoch = session_epoch + 1",
                     (password_hash, now()))

    def disable(self, actor, username):
        self._update(actor, "disable", username, "disabled = 1, session_epoch = session_epoch + 1", ())

    def enable(self, actor, username):
        self._update(actor, "enable", username, "disabled = 0", ())

    def delete(self, actor, username):
        with self.transaction():
            gone = self.connection.execute("DELETE FROM users WHERE username = ?", (username,)).rowcount == 0
            self._audit(actor, "delete", username, "refused" if gone else "done", "no such account" if gone else "")
        if gone:
            raise AccountError("no such account")
        self._after_change()

    def _update(self, actor, action, username, assignments, values):
        with self.transaction():
            changed = self.connection.execute(
                f"UPDATE users SET {assignments}, updated_at = ? WHERE username = ?",
                (*values, now(), username)).rowcount
            self._audit(actor, action, username, "done" if changed else "refused", "" if changed else
                        "no such account")
        if not changed:
            raise AccountError("no such account")
        self._after_change()

    def _after_change(self):
        check_files(self.data_dir)

    # Stage 5 interface -------------------------------------------------

    def verify(self, username, password):
        """The account for a correct password of an enabled account, else None. Same work either way."""
        row = None
        if valid_username(username):
            row = self.connection.execute(
                "SELECT id, password_hash, disabled FROM users WHERE username = ?", (username,)).fetchone()
        stored = row[1] if row and not row[2] else _DUMMY_HASH
        try:
            HASHER.verify(stored, unicodedata.normalize("NFC", password if isinstance(password, str) else ""))
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return None
        if stored is _DUMMY_HASH:
            return None
        return self.account(username)

    def session_valid(self, user_id, epoch):
        """True only while the account exists, is enabled and has not changed since the session began."""
        row = self.connection.execute("SELECT disabled, session_epoch FROM users WHERE id = ?",
                                      (user_id,)).fetchone()
        return row is not None and not row[0] and row[1] == epoch


class _Transaction:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        self.connection.execute("BEGIN IMMEDIATE")
        return self.connection

    def __exit__(self, kind, value, traceback):
        if kind is None:
            self.connection.execute("COMMIT")
        else:
            self.connection.execute("ROLLBACK")
        return False
