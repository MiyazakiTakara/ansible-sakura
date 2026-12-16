"""Server-side sessions and local sign-in (issue #41, stage 5).

Sessions
    A session ID is 32 random bytes from ``secrets`` (43 URL-safe characters).
    Only its SHA-256 digest is stored, in the ``sessions`` table of the account
    database, so a copy of the database cannot be used to take over a session.
    Every protected request looks the session up again and checks:

    - the time limits. A session has ended when ``now >= last_seen + idle``
      or ``now >= created_at + max``, where idle is ``sessions.idle_minutes``
      (default 30) and max is ``sessions.max_hours`` (default 12). The same
      rule is used for requests and for cleanup (``ended`` and ``ENDED_SQL``).
      ``last_seen`` is written at most every 30 seconds;
    - for a local account: the account still exists with the same ID and name,
      is enabled and has the ``session_epoch`` recorded at sign-in.

    A password change, disable or delete therefore ends the account's
    sessions at their next request. A new ID is issued at every sign-in, the
    session the browser presented before is deleted, and an ID the server did
    not issue is never adopted (no session fixation). Signing out deletes the
    row.

Sign-in throttling
    Attempts are limited per account name and per client address (both
    stored as SHA-256 digests, so attempted names are not kept): 5 for one
    name within 15 minutes, then that name is paused for 5 minutes; 20 from
    one address within 15 minutes, then that address is paused for 15 minutes.

    Every attempt first reserves a place, in one write transaction: it is
    refused when a key is paused or when its failures in the window plus the
    attempts still in progress reach the limit. Parallel attempts therefore
    cannot run more password checks than the limit allows. The pause is
    checked again after waiting for an Argon2id slot and once more before the
    session is created. A failure adds to the count; reaching the limit sets
    ``locked_until`` to ``max(locked_until, now + pause)``, so no attempt
    ever shortens or removes an active pause. A success clears the name's
    failure count, never its pause. A reservation left by a crashed worker
    expires after ``RESERVATION`` seconds.

    At most ``auth.max_concurrent_hashes`` Argon2id verifications run at once
    (64 MiB each); a sign-in that cannot start one within 10 seconds is
    answered "busy" without checking the password.

Sign-in log
    ``login_events`` records signed in, failed, rate limited, busy, signed
    out, expired and revoked, with the time, the method, the account name only
    when the account exists (else "(unknown account)") and the client address.
    Never a password, session ID or digest.

Cleanup
    At most every ``MAINTAIN_EVERY`` seconds, any request (not only a
    successful sign-in) removes ended sessions, expired reservations, idle
    throttle rows and sign-in log entries older than 180 days, at most
    ``MAINTAIN_BATCH`` rows of each per run. The viewer's start runs it, and a
    background thread runs it every ``MAINTAIN_EVERY`` seconds while the
    viewer is up, so it does not depend on traffic.

Fail-closed
    Any problem with the database (unsafe files, wrong schema, SQLite error)
    raises ``Unavailable``. The application answers 503 and serves nothing.
"""
from dataclasses import dataclass
import datetime as dt
import hashlib
import hmac
import logging
import re
import secrets
import sqlite3
import threading
import time

from . import accounts as acc

TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
FORM_TOKEN = re.compile(r"[0-9a-f]{64}")
ACCOUNT_LIMIT, ACCOUNT_WINDOW, ACCOUNT_PAUSE = 5, 15 * 60, 5 * 60
CLIENT_LIMIT, CLIENT_WINDOW, CLIENT_PAUSE = 20, 15 * 60, 15 * 60
HASH_WAIT = 10.0
RESERVATION = 120         # seconds a reservation outlives a crashed worker
TOUCH_EVERY = 30          # seconds between last_seen updates of one session
EVENT_DAYS = 180
MAINTAIN_EVERY = 60
MAINTAIN_BATCH = 500
UNKNOWN = "(unknown account)"
LOG = logging.getLogger("sakura.reports.web")
# A session has ended when either limit is reached (parameters: now, idle seconds, now).
ENDED_SQL = "(expires_at <= ? OR last_seen + ? <= ?)"


class Unavailable(Exception):
    """The account database cannot be used: fail closed.

    ``stage`` and ``reason`` say where and why (see ``accounts.storage_error``):
    safe to log, never a path, a statement, a token or an account name.
    """

    def __init__(self, stage="query", reason=""):
        super().__init__(f"{stage}: {reason}" if reason else stage)
        self.stage, self.reason = stage, reason

    @classmethod
    def of(cls, error):
        return cls(*acc.storage_error(error))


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
    outcome: str            # signed_in, failed, rate_limited, busy; for OIDC also no_role, sso_failed
    token: str | None = None
    next: str | None = None  # OIDC: the target stored when the sign-in started


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def form_token(secret, purpose):
    return hmac.new(secret.encode("ascii"), b"sakura-reports " + purpose, hashlib.sha256).hexdigest()


def form_token_matches(posted, expected):
    """Constant-time comparison of a posted form token, after checking its format (never raises)."""
    return isinstance(posted, str) and FORM_TOKEN.fullmatch(posted) is not None \
        and hmac.compare_digest(posted, expected)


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
        self._maintained = None
        self._maintaining = threading.Lock()
        self.oidc = None  # sso.OidcSignIn when Keycloak sign-in is configured
        # The sign-in methods currently configured. A session of any other method ends at its next
        # request and is removed by cleanup, so turning a method off also ends its existing sessions.
        self.methods = frozenset(("local",))

    def open(self):
        """The account store; raises Unavailable instead of any storage error."""
        try:
            return acc.AccountStore.open(self.data_dir)
        except (acc.UnsafeStorage, sqlite3.Error, OSError) as error:
            raise Unavailable.of(error) from None

    def check(self):
        """Used at start: the database must open and match the schema. Also cleans up."""
        self._run(lambda store: self.maintain(store, force=True))

    def _run(self, work):
        try:
            with self.open() as store:
                return work(store)
        except sqlite3.Error as error:
            raise Unavailable.of(error) from None

    def ended(self, last_seen, expires_at, now):
        """The one expiry rule (ENDED_SQL is the same rule for cleanup)."""
        return now >= expires_at or now >= last_seen + self.idle

    # Cleanup -----------------------------------------------------------

    def maintain(self, store, force=False):
        """Bounded cleanup, at most every MAINTAIN_EVERY seconds per process."""
        now = int(self.clock())
        with self._maintaining:
            if not force and self._maintained is not None and now - self._maintained < MAINTAIN_EVERY:
                return False
            self._maintained = now
        cutoff = (dt.datetime.fromtimestamp(now, dt.timezone.utc) - dt.timedelta(days=EVENT_DAYS)).isoformat()
        window = max(ACCOUNT_WINDOW, CLIENT_WINDOW)
        methods = sorted(self.methods)
        with store.transaction() as c:
            for table, condition, args in (
                    ("sessions", ENDED_SQL, (now, self.idle, now)),
                    ("sessions", f"method NOT IN ({', '.join('?' * len(methods))})", tuple(methods)),
                    ("login_attempts", "expires_at <= ?", (now,)),
                    ("oidc_requests", "expires_at <= ?", (now,)),
                    ("login_throttle", "locked_until <= ? AND window_start <= ?", (now, now - window)),
                    ("login_events", "at < ?", (cutoff,))):
                c.execute(f"DELETE FROM {table} WHERE rowid IN "
                          f"(SELECT rowid FROM {table} WHERE {condition} LIMIT {MAINTAIN_BATCH})", args)
        return True

    def maintenance_loop(self, stop, interval=MAINTAIN_EVERY):
        """Run cleanup until ``stop`` (a threading.Event) is set, so it does not depend on traffic."""
        while not stop.wait(interval):
            try:
                self._run(lambda store: self.maintain(store, force=True))
            except Exception as error:  # noqa: BLE001 - requests fail closed on their own; keep trying
                LOG.warning("Session cleanup failed: %s", type(error).__name__)

    # Sign-in -----------------------------------------------------------

    def sign_in(self, username, password, client, previous=None):
        """Check a local password and create a session. ``previous`` is the session cookie the browser sent."""
        return self._run(lambda store: self._sign_in(store, username, password, client, previous))

    @staticmethod
    def _keys(username, client):
        return ((digest("account:" + (username or "")[:256]), ACCOUNT_LIMIT, ACCOUNT_WINDOW, ACCOUNT_PAUSE),
                (digest("client:" + client), CLIENT_LIMIT, CLIENT_WINDOW, CLIENT_PAUSE))

    def _sign_in(self, store, username, password, client, previous):
        self.maintain(store)
        name = username if acc.valid_username(username) else None
        keys = self._keys(username, client)
        reserved = self._reserve(store, keys)
        if reserved is None:
            self._event(store, "rate_limited", name, client)
            return SignIn("rate_limited")
        try:
            if not self.hashing.acquire(timeout=HASH_WAIT):
                with store.transaction():
                    self._release(store, reserved)
                    self._event(store, "busy", name, client, transaction=False)
                return SignIn("busy")
            try:
                if self._any_paused(store, keys, int(self.clock())):  # paused while this attempt waited
                    with store.transaction():
                        self._release(store, reserved)
                        self._event(store, "rate_limited", name, client, transaction=False)
                    return SignIn("rate_limited")
                verified = store.verify(name or "", password)
            finally:
                self.hashing.release()
            now = int(self.clock())
            if verified is None:
                with store.transaction():
                    self._release(store, reserved)
                    for key, limit, window, pause in keys:
                        self._failure(store, key, now, limit, window, pause)
                    self._event(store, "failed", name, client, transaction=False)
                return SignIn("failed")
            return self._create(store, verified, keys, reserved, client, previous, now)
        except BaseException:
            try:
                with store.transaction():
                    self._release(store, reserved)
            except Exception:  # noqa: BLE001 - the reservation expires on its own
                pass
            raise

    def _reserve(self, store, keys):
        """Reservation IDs, or None when a key is paused or its budget is in use. One write transaction."""
        now = int(self.clock())
        c = store.connection
        with store.transaction():
            c.execute("DELETE FROM login_attempts WHERE expires_at <= ?", (now,))
            for key, limit, window, _ in keys:
                row = c.execute("SELECT failures, window_start, locked_until FROM login_throttle WHERE key = ?",
                                (key,)).fetchone()
                failures = 0
                if row is not None:
                    if row[2] > now:
                        return None
                    failures = row[0] if now - row[1] < window else 0
                pending = c.execute("SELECT count(*) FROM login_attempts WHERE key = ?", (key,)).fetchone()[0]
                if failures + pending >= limit:
                    return None
            return [c.execute("INSERT INTO login_attempts (key, expires_at) VALUES (?, ?)",
                              (key, now + RESERVATION)).lastrowid for key, *_ in keys]

    @staticmethod
    def _release(store, reserved):
        store.connection.executemany("DELETE FROM login_attempts WHERE id = ?", [(i,) for i in reserved])

    @staticmethod
    def _any_paused(store, keys, now):
        c = store.connection
        for key, *_ in keys:
            row = c.execute("SELECT locked_until FROM login_throttle WHERE key = ?", (key,)).fetchone()
            if row is not None and row[0] > now:
                return True
        return False

    @staticmethod
    def _failure(store, key, now, limit, window, pause):
        c = store.connection
        row = c.execute("SELECT failures, window_start, locked_until FROM login_throttle WHERE key = ?",
                        (key,)).fetchone()
        locked_until = row[2] if row else 0
        if row is None or now - row[1] >= window:
            failures, start = 1, now
        else:
            failures, start = row[0] + 1, row[1]
        if failures >= limit:
            failures, start = 0, now
            locked_until = max(locked_until, now + pause)  # never shortened by a later attempt
        c.execute("INSERT INTO login_throttle (key, failures, window_start, locked_until) VALUES (?, ?, ?, ?) "
                  "ON CONFLICT (key) DO UPDATE SET failures = excluded.failures, "
                  "window_start = excluded.window_start, "
                  "locked_until = max(login_throttle.locked_until, excluded.locked_until)",
                  (key, failures, start, locked_until))

    def _create(self, store, verified, keys, reserved, client, previous, now):
        token = new_token()
        account_key = keys[0][0]
        with store.transaction() as c:
            self._release(store, reserved)
            if self._any_paused(store, keys, now):
                # A parallel failure paused this name or address while the password was checked.
                self._event(store, "rate_limited", verified.username, client, transaction=False)
                return SignIn("rate_limited")
            # Created only if the account is still exactly the one verified.
            created = c.execute(
                "INSERT INTO sessions (id_hash, method, user_id, subject, session_epoch, created_at, last_seen, "
                "expires_at) SELECT ?, 'local', id, username, session_epoch, ?, ?, ? FROM users "
                "WHERE id = ? AND username = ? AND session_epoch = ? AND disabled = 0",
                (digest(token), now, now, now + self.longest, verified.id, verified.username,
                 verified.session_epoch)).rowcount
            if created:
                c.execute("UPDATE login_throttle SET failures = 0 WHERE key = ?", (account_key,))
                if valid_token(previous):
                    c.execute("DELETE FROM sessions WHERE id_hash = ?", (digest(previous),))
            self._event(store, "signed_in" if created else "failed", verified.username, client, transaction=False)
        return SignIn("signed_in", token) if created else SignIn("failed")

    def _event(self, store, outcome, name, client, transaction=True, method="local"):
        if name is not None and method == "local" and store.account(name) is None:
            name = None

        def write():
            store.connection.execute(
                "INSERT INTO login_events (at, method, account, outcome, client) VALUES (?, ?, ?, ?, ?)",
                (acc.now(), method, name or UNKNOWN, outcome, client))
        if transaction:
            with store.transaction():
                write()
        else:
            write()

    # Every protected request -------------------------------------------

    def resume(self, token, client, revalidate=True):
        """(Session, None) for a valid session, else (None, reason): missing, expired, revoked, and for
        Keycloak sessions also no_role or sso_failed (see sso.OidcSignIn.revalidate).

        "missing" means no session cookie. A well-formed ID with no session
        (ended and cleaned up, or never issued) counts as expired.
        """
        if not valid_token(token):
            return None, "missing"

        def work(store):
            try:
                return self._resume(store, token, client, revalidate)
            finally:
                self.maintain(store)  # after this request's own check, so its notice is kept
        return self._run(work)

    def _resume(self, store, token, client, revalidate=True):
        now = int(self.clock())
        key = digest(token)
        row = store.connection.execute(
            "SELECT s.method, s.user_id, s.subject, s.session_epoch, s.last_seen, s.expires_at, "
            "u.username, u.disabled, u.session_epoch, o.username FROM sessions s "
            "LEFT JOIN users u ON u.id = s.user_id LEFT JOIN oidc_sessions o ON o.id_hash = s.id_hash "
            "WHERE s.id_hash = ?", (key,)).fetchone()
        if row is None:
            return None, "expired"
        method, user_id, subject, epoch, last_seen, expires_at, username, disabled, current, sso_name = row
        if method == "oidc":
            username = sso_name  # Keycloak identities never touch local accounts (user_id is NULL)
        def end(reason):
            with store.transaction() as c:
                c.execute("DELETE FROM sessions WHERE id_hash = ?", (key,))
                c.execute("INSERT INTO login_events (at, method, account, outcome, client) VALUES (?, ?, ?, ?, ?)",
                          (acc.now(), method, username or UNKNOWN, reason, client))

        reason = None
        if method not in self.methods:
            reason = "revoked"  # the method was turned off
        elif method == "local" and (username is None or disabled or current != epoch or username != subject):
            reason = "revoked"
        elif self.ended(last_seen, expires_at, now):
            reason = "expired"
        elif method == "oidc":
            if self.oidc is None or user_id is not None:
                reason = "revoked"
            elif revalidate:
                # Ends the session itself on failure, under its per-session lock.
                ended = self.oidc.revalidate(store, key, subject, now, end)
                if ended:
                    return None, ended
        elif method != "local":
            reason = "revoked"
        if reason:
            end(reason)
            return None, reason
        if now - last_seen >= TOUCH_EVERY:
            with store.transaction() as c:
                c.execute("UPDATE sessions SET last_seen = ? WHERE id_hash = ?", (now, key))
        return Session(username, method, user_id, token), None

    def sign_out(self, session, client):
        def work(store):
            with store.transaction() as c:
                gone = c.execute("DELETE FROM sessions WHERE id_hash = ?", (digest(session.token),)).rowcount
                if gone:  # a parallel sign-out or end has already been recorded
                    c.execute("INSERT INTO login_events (at, method, account, outcome, client) "
                              "VALUES (?, ?, ?, ?, ?)", (acc.now(), session.method, session.name, "signed_out",
                                                         client))
        self._run(work)
