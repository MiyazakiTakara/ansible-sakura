"""Server-side sessions and local sign-in (issue #41, stage 5).

Sessions
    A session ID is 32 random bytes from ``secrets`` (43 URL-safe characters).
    Only its SHA-256 digest is stored, in the ``sessions`` table of the account
    database, so a copy of the database cannot be used to take over a session.
    Every protected request looks the session up again and checks:

    - the idle limit (``sessions.idle_minutes``, default 30) and the absolute
      limit (``sessions.max_hours``, default 12, counted from sign-in);
    - for a local account: the account still exists, is enabled and has the
      ``session_epoch`` recorded at sign-in.

    A password change, disable or delete also deletes the account's sessions
    in the same transaction, so they end at once. A new ID is issued at every
    sign-in, and an ID the server did not issue is never adopted (no session
    fixation). Signing out deletes the row.

Sign-in throttling
    Failed attempts are counted per account name and per client address
    (stored as SHA-256 digests, so attempted names are not kept). 5 failures
    for one name within 15 minutes pause that name for 5 minutes; 20 failures
    from one address within 15 minutes pause that address for 15 minutes.
    While paused, no password is checked. At most
    ``auth.max_concurrent_hashes`` Argon2id verifications run at once (64 MiB
    each); a sign-in that cannot start one within 10 seconds is answered
    "busy" without checking the password.

Sign-in log
    ``login_events`` records signed in, failed, rate limited, busy, signed
    out, expired and revoked, with the time, the method, the account name only
    when the account exists (else "(unknown account)") and the client address.
    Never a password, session ID or digest. Entries older than 180 days are
    removed.

Fail-closed
    Any problem with the database (unsafe files, wrong schema, SQLite error)
    raises ``Unavailable``. The application answers 503 and serves nothing.
"""
from dataclasses import dataclass
import datetime as dt
import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time

from . import accounts as acc

TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
ACCOUNT_LIMIT, ACCOUNT_WINDOW, ACCOUNT_PAUSE = 5, 15 * 60, 5 * 60
CLIENT_LIMIT, CLIENT_WINDOW, CLIENT_PAUSE = 20, 15 * 60, 15 * 60
HASH_WAIT = 10.0
TOUCH_EVERY = 30          # seconds between last_seen updates of one session
EVENT_DAYS = 180
UNKNOWN = "(unknown account)"


class Unavailable(Exception):
    """The account database cannot be used: fail closed."""


@dataclass(frozen=True)
class Session:
    name: str
    method: str
    user_id: int
    token: str

    def form_token(self):
        """The CSRF token for forms of this session (derived; never stored)."""
        return form_token(self.token, b"session form")


@dataclass(frozen=True)
class SignIn:
    outcome: str            # signed_in, failed, rate_limited, busy
    token: str | None = None


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def form_token(secret, purpose):
    return hmac.new(secret.encode("ascii"), b"sakura-reports " + purpose, hashlib.sha256).hexdigest()


def new_token():
    return secrets.token_urlsafe(32)


def valid_token(value):
    return isinstance(value, str) and TOKEN.fullmatch(value) is not None


class SessionManager:
    def __init__(self, data_dir, idle_minutes=30, max_hours=12, max_concurrent_hashes=2, clock=time.time):
        self.data_dir = data_dir
        self.idle = idle_minutes * 60
        self.longest = max_hours * 3600
        self.clock = clock
        self.hashing = threading.BoundedSemaphore(max_concurrent_hashes)

    def open(self):
        """The account store; raises Unavailable instead of any storage error."""
        try:
            return acc.AccountStore.open(self.data_dir)
        except (acc.UnsafeStorage, sqlite3.Error, OSError) as error:
            raise Unavailable(type(error).__name__) from None

    def check(self):
        """Used at start: the database must open and match the schema."""
        self.open().close()

    def _run(self, work):
        try:
            with self.open() as store:
                return work(store)
        except sqlite3.Error as error:
            raise Unavailable(type(error).__name__) from None

    # Sign-in -----------------------------------------------------------

    def sign_in(self, username, password, client):
        return self._run(lambda store: self._sign_in(store, username, password, client))

    def _sign_in(self, store, username, password, client):
        now = int(self.clock())
        name = username if acc.valid_username(username) else None
        account_key = digest("account:" + (username or "")[:256])
        client_key = digest("client:" + client)
        if self._paused(store, account_key, now) or self._paused(store, client_key, now):
            self._event(store, "rate_limited", name, client)
            return SignIn("rate_limited")
        if not self.hashing.acquire(timeout=HASH_WAIT):
            self._event(store, "busy", name, client)
            return SignIn("busy")
        try:
            verified = store.verify(name or "", password)
        finally:
            self.hashing.release()
        if verified is None:
            with store.transaction():
                self._failure(store, account_key, now, ACCOUNT_LIMIT, ACCOUNT_WINDOW, ACCOUNT_PAUSE)
                self._failure(store, client_key, now, CLIENT_LIMIT, CLIENT_WINDOW, CLIENT_PAUSE)
                self._event(store, "failed", name, client, transaction=False)
            return SignIn("failed")
        token = new_token()
        with store.transaction() as c:
            # Created only if the account is still exactly the one verified.
            created = c.execute(
                "INSERT INTO sessions (id_hash, method, user_id, subject, session_epoch, created_at, last_seen, "
                "expires_at) SELECT ?, 'local', id, username, session_epoch, ?, ?, ? FROM users "
                "WHERE id = ? AND username = ? AND session_epoch = ? AND disabled = 0",
                (digest(token), now, now, now + self.longest, verified.id, verified.username,
                 verified.session_epoch)).rowcount
            if created:
                c.execute("DELETE FROM login_throttle WHERE key = ?", (account_key,))
                self._prune(c, now)
            self._event(store, "signed_in" if created else "failed", verified.username, client, transaction=False)
        return SignIn("signed_in", token) if created else SignIn("failed")

    @staticmethod
    def _paused(store, key, now):
        row = store.connection.execute("SELECT locked_until FROM login_throttle WHERE key = ?", (key,)).fetchone()
        return row is not None and row[0] > now

    @staticmethod
    def _failure(store, key, now, limit, window, pause):
        c = store.connection
        row = c.execute("SELECT failures, window_start FROM login_throttle WHERE key = ?", (key,)).fetchone()
        failures, start = (1, now) if row is None or now - row[1] >= window else (row[0] + 1, row[1])
        locked_until = 0
        if failures >= limit:
            failures, start, locked_until = 0, now, now + pause
        c.execute("INSERT INTO login_throttle (key, failures, window_start, locked_until) VALUES (?, ?, ?, ?) "
                  "ON CONFLICT (key) DO UPDATE SET failures = excluded.failures, "
                  "window_start = excluded.window_start, locked_until = excluded.locked_until",
                  (key, failures, start, locked_until))

    def _prune(self, c, now):
        c.execute("DELETE FROM sessions WHERE expires_at <= ? OR last_seen <= ?", (now, now - self.idle))
        c.execute("DELETE FROM login_throttle WHERE locked_until <= ? AND window_start <= ?",
                  (now, now - max(ACCOUNT_WINDOW, CLIENT_WINDOW)))
        cutoff = (dt.datetime.fromtimestamp(now, dt.timezone.utc) - dt.timedelta(days=EVENT_DAYS)).isoformat()
        c.execute("DELETE FROM login_events WHERE at < ?", (cutoff,))

    def _event(self, store, outcome, name, client, transaction=True):
        if name is not None and store.account(name) is None:
            name = None

        def write():
            store.connection.execute(
                "INSERT INTO login_events (at, method, account, outcome, client) VALUES (?, 'local', ?, ?, ?)",
                (acc.now(), name or UNKNOWN, outcome, client))
        if transaction:
            with store.transaction():
                write()
        else:
            write()

    # Every protected request -------------------------------------------

    def resume(self, token, client):
        """(Session, None) for a valid session, else (None, reason): missing, expired or revoked."""
        if not valid_token(token):
            return None, "missing"
        return self._run(lambda store: self._resume(store, token, client))

    def _resume(self, store, token, client):
        now = int(self.clock())
        key = digest(token)
        row = store.connection.execute(
            "SELECT s.method, s.user_id, s.subject, s.session_epoch, s.last_seen, s.expires_at, "
            "u.username, u.disabled, u.session_epoch FROM sessions s LEFT JOIN users u ON u.id = s.user_id "
            "WHERE s.id_hash = ?", (key,)).fetchone()
        if row is None:
            return None, "missing"
        method, user_id, subject, epoch, last_seen, expires_at, username, disabled, current = row
        reason = None
        if method == "local" and (username is None or disabled or current != epoch or username != subject):
            reason = "revoked"
        elif now - last_seen > self.idle or now >= expires_at:
            reason = "expired"
        elif method != "local":
            reason = "revoked"  # stage 6 adds OIDC sessions and their revalidation
        if reason:
            with store.transaction() as c:
                c.execute("DELETE FROM sessions WHERE id_hash = ?", (key,))
                c.execute("INSERT INTO login_events (at, method, account, outcome, client) VALUES (?, ?, ?, ?, ?)",
                          (acc.now(), method, username or UNKNOWN, reason, client))
            return None, reason
        if now - last_seen >= TOUCH_EVERY:
            with store.transaction() as c:
                c.execute("UPDATE sessions SET last_seen = ? WHERE id_hash = ?", (now, key))
        return Session(username, method, user_id, token), None

    def sign_out(self, session, client):
        def work(store):
            with store.transaction() as c:
                c.execute("DELETE FROM sessions WHERE id_hash = ?", (digest(session.token),))
                c.execute("INSERT INTO login_events (at, method, account, outcome, client) VALUES (?, ?, ?, ?, ?)",
                          (acc.now(), session.method, session.name, "signed_out", client))
        self._run(work)
