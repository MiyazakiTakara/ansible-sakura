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
    way round. Refused and cancelled attempts are audited too. Entries hold
    the time, the operating-system account that ran the command, the action,
    the account name, the outcome and a fixed reason: never a password, hash
    or other secret. ``sakura-reports user audit`` reads them.

Schema check
    An existing database is accepted only when its tables, indexes, triggers
    and views are exactly the ones this version creates (their stored SQL is
    compared), not merely when ``schema_version`` matches.

Sessions (stage 5)
    Every account has a ``session_epoch``. Changing the password and
    disabling the account move it forward; deleting removes the row (IDs are
    never reused, and the session's ``user_id`` becomes NULL). Every request
    compares the session with the account row, so these changes end the
    account's sessions at once. Schema version 2 adds the ``sessions``,
    ``login_events`` and ``login_throttle`` tables (see ``sessions.py``); a
    version 1 database gains them, in one transaction, the first time it is
    opened for writing.
    ``verify`` returns the exact account row it checked the password against
    (ID, hash and epoch, read again after Argon2id), so a change made while
    the hash was being computed fails the sign-in instead of passing it.

Passwords
    Argon2id (RFC 9106 second recommended setting: 64 MiB, 3 passes,
    parallelism 4, 16-byte salt, 32-byte hash) through argon2-cffi. Passwords
    are NFC-normalised, 8 to 1024 characters, printable (spaces and any
    script allowed, so pass phrases work), not the account name and not built
    only from entries of the local list ``common-passwords.txt``. There are no
    composition rules and no expiry (NIST SP 800-63B). They are read only
    interactively (see ``cli``).
"""
import contextlib
from dataclasses import dataclass
import datetime as dt
import errno
import os
import re
from pathlib import Path
import sqlite3
import stat
import threading
import time
import unicodedata
from urllib.parse import quote

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

DB_NAME = "accounts.sqlite3"
AUXILIARY = ("-wal", "-shm", "-journal")
BUSY_SECONDS = 10
SCHEMA_VERSION = 3
USERNAME = re.compile(r"[a-z][a-z0-9._-]{0,63}")
MIN_PASSWORD, MAX_PASSWORD = 8, 1024
ACTIONS = frozenset(("add", "passwd", "disable", "enable", "delete", "command"))
OUTCOMES = frozenset(("done", "refused", "cancelled"))
COMMON_PASSWORDS = Path(__file__).resolve().parent / "common-passwords.txt"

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
        action TEXT NOT NULL CHECK (action IN ('add', 'passwd', 'disable', 'enable', 'delete', 'command')),
        username TEXT NOT NULL,
        outcome TEXT NOT NULL CHECK (outcome IN ('done', 'refused', 'cancelled')),
        reason TEXT NOT NULL DEFAULT ''
    ) STRICT""",
)


def _normalise(text):
    return " ".join(text.split())


# Version 2 (stage 5): server-side sessions, the sign-in log and sign-in throttling.
# Session IDs and throttle keys are stored only as SHA-256 digests.
SCHEMA_V2 = (
    """CREATE TABLE sessions (
        id_hash TEXT PRIMARY KEY NOT NULL CHECK (length(id_hash) = 64),
        method TEXT NOT NULL CHECK (method IN ('local', 'oidc')),
        user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
        subject TEXT NOT NULL,
        session_epoch INTEGER NOT NULL,
        created_at INTEGER NOT NULL,
        last_seen INTEGER NOT NULL,
        expires_at INTEGER NOT NULL
    ) STRICT""",
    """CREATE INDEX sessions_user ON sessions (user_id)""",
    """CREATE TABLE login_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at TEXT NOT NULL,
        method TEXT NOT NULL CHECK (method IN ('local', 'oidc')),
        account TEXT NOT NULL,
        outcome TEXT NOT NULL CHECK (outcome IN ('signed_in', 'failed', 'rate_limited', 'busy', 'signed_out',
                                                 'expired', 'revoked')),
        client TEXT NOT NULL
    ) STRICT""",
    """CREATE TABLE login_throttle (
        key TEXT PRIMARY KEY NOT NULL CHECK (length(key) = 64),
        failures INTEGER NOT NULL,
        window_start INTEGER NOT NULL,
        locked_until INTEGER NOT NULL
    ) STRICT""",
    """CREATE TABLE login_attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT NOT NULL CHECK (length(key) = 64),
        expires_at INTEGER NOT NULL
    ) STRICT""",
    """CREATE INDEX login_attempts_key ON login_attempts (key)""",
    """CREATE INDEX sessions_expiry ON sessions (expires_at)""",
    """CREATE INDEX login_events_at ON login_events (at)""",
)


# Version 3 (stage 6): Keycloak sign-in. Pending authorisation requests, the
# OIDC part of a session, and two more sign-in outcomes. login_events is
# rebuilt (SQLite cannot change a CHECK in place); its rows are kept.
LOGIN_EVENTS_V3 = """CREATE TABLE login_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at TEXT NOT NULL,
        method TEXT NOT NULL CHECK (method IN ('local', 'oidc')),
        account TEXT NOT NULL,
        outcome TEXT NOT NULL CHECK (outcome IN ('signed_in', 'failed', 'rate_limited', 'busy', 'signed_out',
                                                 'expired', 'revoked', 'no_role', 'sso_failed')),
        client TEXT NOT NULL
    ) STRICT"""
SCHEMA_V3 = (
    """DROP INDEX login_events_at""",
    """ALTER TABLE login_events RENAME TO login_events_v2""",
    LOGIN_EVENTS_V3,
    """INSERT INTO login_events (id, at, method, account, outcome, client)
        SELECT id, at, method, account, outcome, client FROM login_events_v2""",
    """DROP TABLE login_events_v2""",
    """CREATE INDEX login_events_at ON login_events (at)""",
    """CREATE TABLE oidc_requests (
        state_hash TEXT PRIMARY KEY NOT NULL CHECK (length(state_hash) = 64),
        binding_hash TEXT NOT NULL CHECK (length(binding_hash) = 64),
        client_hash TEXT NOT NULL CHECK (length(client_hash) = 64),
        nonce TEXT NOT NULL,
        verifier TEXT NOT NULL,
        next TEXT NOT NULL,
        expires_at INTEGER NOT NULL
    ) STRICT""",
    """CREATE INDEX oidc_requests_expiry ON oidc_requests (expires_at)""",
    """CREATE TABLE oidc_sessions (
        id_hash TEXT PRIMARY KEY NOT NULL REFERENCES sessions(id_hash) ON DELETE CASCADE,
        settings_hash TEXT NOT NULL CHECK (length(settings_hash) = 64),
        username TEXT NOT NULL,
        refresh_token TEXT NOT NULL,
        checked_at INTEGER NOT NULL
    ) STRICT""",
)
# The statements that take a database from version N to N + 1.
MIGRATIONS = {1: SCHEMA_V2, 2: SCHEMA_V3}


def create_schema(connection, version=None):
    """Create the schema of ``version`` (default: current) in an empty database, step by step.

    A new database goes through the same steps as an upgraded one, so both
    end with exactly the same stored SQL.
    """
    version = SCHEMA_VERSION if version is None else version
    for statement in SCHEMA:
        connection.execute(statement)
    for step in range(1, version):
        for statement in MIGRATIONS[step]:
            connection.execute(statement)
    connection.execute("INSERT INTO meta (key, value) VALUES ('schema_version', ?)", (str(version),))


def _objects_of(connection):
    return {(row[0], row[1]): _normalise(row[2] or "") for row in connection.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_autoindex_%'")}


def _expected(version):
    connection = sqlite3.connect(":memory:")
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        create_schema(connection, version)
        return _objects_of(connection)
    finally:
        connection.close()


# What sqlite_master must hold for each version, apart from SQLite's automatic indexes.
EXPECTED = {version: _expected(version) for version in range(1, SCHEMA_VERSION + 1)}
EXPECTED_V1 = EXPECTED[1]
EXPECTED_OBJECTS = EXPECTED[SCHEMA_VERSION]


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


@dataclass(frozen=True)
class Verified:
    """The exact account a password was verified against: what a session records."""
    id: int
    username: str
    session_epoch: int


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
    if common(username, password):
        return "the password is too common or too easy to guess; a few unrelated words work well"
    return None


_COMMON = None


def _common_words():
    global _COMMON
    if _COMMON is None:
        words = set()
        for line in COMMON_PASSWORDS.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                if not re.fullmatch(r"[a-z0-9]+", line):
                    raise ValueError("common-passwords.txt holds an invalid entry")
                words.add(line)
        _COMMON = frozenset(words)
    return _COMMON


def common(username, password):
    """True when the password is built only from list entries, the account name's parts and digits."""
    core = "".join(ch for ch in unicodedata.normalize("NFKC", password).casefold() if ch.isalnum())
    if not core:
        return True
    words = set(_common_words())
    words.update(part for part in re.split(r"[._-]", (username or "").casefold()) if len(part) >= 3)
    longest = max(map(len, words))
    # reachable[i]: core[:i] can be split into list words and digit runs.
    reachable = [True] + [False] * len(core)
    for end in range(1, len(core) + 1):
        for start in range(max(0, end - longest), end):
            if reachable[start] and core[start:end] in words:
                reachable[end] = True
                break
        if not reachable[end] and core[end - 1].isdigit():
            start = end - 1
            while start > 0 and core[start - 1].isdigit():
                start -= 1
            reachable[end] = any(reachable[i] for i in range(start, end))
    return reachable[-1]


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
    _check_parents(path, uid)


def _check_parents(path, uid):
    """Every directory above data_dir, up to /, must be one that no other account can change.

    Each must be a directory (not a link), owned by root or this account, and
    not writable by group or others. A sticky world-writable parent such as
    /tmp is accepted only when root owns it, since then others cannot rename
    or replace entries they do not own.
    """
    parent = os.path.dirname(path)
    while True:
        try:
            info = os.lstat(parent)
        except OSError:
            raise UnsafeStorage("a parent of data_dir cannot be checked") from None
        if not stat.S_ISDIR(info.st_mode):
            raise UnsafeStorage("a parent of data_dir is not a directory")
        if info.st_uid not in (0, uid):
            raise UnsafeStorage("every parent of data_dir must be owned by root or the service account")
        sticky = bool(info.st_mode & stat.S_ISVTX)
        if info.st_mode & 0o022 and not (sticky and info.st_uid == 0):
            raise UnsafeStorage("a parent of data_dir can be changed by other accounts")
        if parent == "/":
            return
        parent = os.path.dirname(parent)


def sqlite_uri(path, mode="rw"):
    """A read-write SQLite URI for ``path``: every character outside unreserved ones and / is %-encoded.

    Without this, a "?" or "#" in the path would start the query or fragment,
    and "%" would be read as an escape.
    """
    return "file:" + quote(os.fspath(path), safe="/") + "?mode=" + mode


def check_files(path):
    """The database and SQLite's auxiliary files: private regular files or absent. Raises UnsafeStorage."""
    uid = os.geteuid()
    for suffix in ("",) + AUXILIARY:
        name = os.path.join(path, DB_NAME + suffix)
        try:
            info = os.lstat(name)
            if info.st_nlink == 0 and suffix:
                # SQLite deletes -wal and -shm when the last connection closes. lstat can catch the
                # file in that moment, with no link left: look again, and an absent file is fine.
                info = os.lstat(name)
        except FileNotFoundError:
            continue
        if info.st_nlink == 0 and suffix:
            continue  # removed again meanwhile: no name points to it any more
        if not _private(info, uid):
            raise UnsafeStorage(f"{DB_NAME + suffix} must be a regular file owned by this account, mode 0600, "
                                "with one link")


STAGES = ("data directory", "files", "connect", "configure", "schema")
_CREATING = threading.Lock()


def _tagged(error, stage):
    if getattr(error, "storage_stage", None) is None:
        try:
            error.storage_stage = stage
        except AttributeError:  # an exception type without a __dict__
            pass
    return error


@contextlib.contextmanager
def _stage(stage):
    """Mark an error raised while opening the store with the step it came from."""
    try:
        yield
    except BaseException as error:
        _tagged(error, stage)
        raise


def _create_file(path):
    """Create the database file 0600. Only the CLI creates it; the lock keeps the umask change to one thread."""
    with _CREATING:
        old_umask = os.umask(0o077)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            os.close(fd)
        except FileExistsError:
            pass  # another process created it first; it is checked like any other
        finally:
            os.umask(old_umask)


def storage_error(error):
    """A safe description of an account storage error: the step, the error class and SQLite's code name.

    Never the message of a SQLite or OS error: it can quote a path or a statement.
    The UnsafeStorage texts are fixed strings of this module and are kept.
    """
    stage = getattr(error, "storage_stage", None) or "query"
    kind = type(error).__name__
    code = getattr(error, "sqlite_errorname", None)
    if isinstance(error, OSError) and error.errno is not None:
        code = errno.errorcode.get(error.errno, str(error.errno))
    detail = str(error) if isinstance(error, UnsafeStorage) else ""
    return stage, " ".join(x for x in (kind, code, detail and f"({detail})") if x)


class AccountStore:
    """The account database. Open with ``AccountStore.open(data_dir)``; use as a context manager."""

    def __init__(self, data_dir, connection):
        self.data_dir = data_dir
        self.connection = connection

    @classmethod
    def open(cls, data_dir, create=False, read_only=False):
        """Open the store. ``read_only`` opens SQLite read-only with ``query_only``: nothing can change.

        A failure carries ``storage_stage`` (see ``STAGES``), so the viewer can
        log where opening stopped without quoting a path, a query or a value.
        """
        if create and read_only:
            raise ValueError("a read-only store cannot be created")
        data_dir = os.fspath(data_dir)
        with _stage("data directory"):
            check_data_dir(data_dir)
        with _stage("files"):
            check_files(data_dir)
        path = os.path.join(data_dir, DB_NAME)
        if not os.path.lexists(path):
            if not create:
                raise _tagged(UnsafeStorage("no account database yet; add the first account with "
                                            "'sakura-reports user add'"), "files")
            with _stage("files"):
                _create_file(path)
                check_files(data_dir)
        with _stage("connect"):
            connection = sqlite3.connect(sqlite_uri(path, "ro" if read_only else "rw"), uri=True,
                                         isolation_level=None, timeout=10)
        store = cls(data_dir, connection)
        try:
            if read_only:
                with _stage("configure"):
                    connection.execute("PRAGMA busy_timeout = 10000")
                    connection.execute("PRAGMA trusted_schema = OFF")
                    connection.execute("PRAGMA query_only = ON")
                with _stage("schema"):
                    store._check_schema(store._objects())
            else:
                with _stage("configure"):
                    store._configure()
                with _stage("schema"):
                    store._migrate()
            with _stage("files"):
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
        c.execute("PRAGMA busy_timeout = 10000")  # first, so that the others wait for a concurrent opener
        for pragma in ("foreign_keys = ON", "trusted_schema = OFF", "secure_delete = ON", "cell_size_check = ON",
                       "synchronous = FULL"):
            c.execute("PRAGMA " + pragma)
        self._wal()

    def _wal(self):
        """Switch to WAL once; it is stored in the file, so later opens only read it.

        Switching needs an exclusive lock, and SQLite answers "database is
        locked" at once (without its busy handler) when another connection is
        opening at the same moment. So the switch is retried for up to the
        busy timeout, the same time any other statement would wait.
        """
        c = self.connection
        deadline = time.monotonic() + BUSY_SECONDS
        delay = 0.005
        while True:
            if c.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal":
                return
            try:
                if c.execute("PRAGMA journal_mode = WAL").fetchone()[0].lower() == "wal":
                    return
            except sqlite3.OperationalError as error:
                if "locked" not in str(error) and "busy" not in str(error):
                    raise
            if time.monotonic() > deadline:
                raise sqlite3.OperationalError("database is locked")
            time.sleep(delay)
            delay = min(delay * 2, 0.1)

    def _objects(self):
        return _objects_of(self.connection)

    def _migrate(self):
        c = self.connection
        # Decided inside one write transaction, so concurrent first opens create the schema once.
        with self.transaction():
            objects = self._objects()
            if not objects:
                create_schema(c)
                return
            # An older database is upgraded one version at a time, all in this transaction,
            # and only when its structure is exactly that of the version it claims.
            version = self._version()
            while version in {str(v) for v in MIGRATIONS} and objects == EXPECTED[int(version)]:
                for statement in MIGRATIONS[int(version)]:
                    c.execute(statement)
                version = str(int(version) + 1)
                c.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (version,))
                objects = self._objects()
        self._check_schema(objects)

    def _version(self):
        """The recorded schema version; None only when there is no meta table.

        Any other error (a busy or damaged database) is raised as it is: it
        must not be reported as an unsupported schema version.
        """
        try:
            row = self.connection.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        except sqlite3.OperationalError as error:
            if str(error).startswith("no such table"):
                return None
            raise
        return row[0] if row else None

    def _check_schema(self, objects):
        if ("table", "meta") not in objects:
            raise UnsafeStorage("the account database has an unknown layout")
        if self._version() != str(SCHEMA_VERSION):
            raise UnsafeStorage("the account database has an unsupported schema version; the viewer's start "
                                "or a command that changes accounts updates an older database")
        if objects != EXPECTED_OBJECTS:
            raise UnsafeStorage("the account database structure differs from this version's schema")
        if self.connection.execute("SELECT count(*) FROM meta").fetchone()[0] != 1:
            raise UnsafeStorage("the account database structure differs from this version's schema")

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

    def audit_entries(self, limit=None):
        """Audit entries, oldest first; with ``limit``, only the newest ``limit`` of them."""
        if limit is None:
            return self.connection.execute(
                "SELECT at, actor, action, username, outcome, reason FROM audit ORDER BY id").fetchall()
        rows = self.connection.execute(
            "SELECT at, actor, action, username, outcome, reason FROM audit ORDER BY id DESC LIMIT ?",
            (limit,)).fetchall()
        return rows[::-1]

    def record(self, actor, action, username, outcome, reason):
        """Audit an attempt that changed nothing: refused or cancelled before any change."""
        if action not in ACTIONS or outcome not in OUTCOMES - {"done"}:
            raise ValueError("unknown audit action or outcome")
        with self.transaction():
            self._audit(actor, action, username, outcome, reason)

    # Changes -----------------------------------------------------------

    def _audit(self, actor, action, username, outcome, reason=""):
        self.connection.execute(
            "INSERT INTO audit (at, actor, action, username, outcome, reason) VALUES (?, ?, ?, ?, ?, ?)",
            (now(), actor, action, username if valid_username(username) else
             ("" if username is None else "(invalid name)"), outcome, reason))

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

    _ROW = "SELECT id, username, password_hash, disabled, session_epoch FROM users WHERE {} = ?"

    def verify(self, username, password):
        """``Verified`` for a correct password of an enabled account, else None. Same work either way.

        The row is read before Argon2id and read again by ID afterwards. The
        sign-in passes only when the account still has the same ID, name,
        hash and session epoch and is still enabled, so a password change,
        disable, delete or delete-and-recreate made meanwhile fails it.
        """
        row = None
        if valid_username(username):
            row = self.connection.execute(self._ROW.format("username"), (username,)).fetchone()
        usable = row is not None and not row[3]
        stored = row[2] if usable else _DUMMY_HASH
        try:
            HASHER.verify(stored, unicodedata.normalize("NFC", password if isinstance(password, str) else ""))
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return None
        if not usable:
            return None
        again = self.connection.execute(self._ROW.format("id"), (row[0],)).fetchone()
        if again != row:
            return None
        return Verified(row[0], row[1], row[4])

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
