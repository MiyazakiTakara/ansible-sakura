"""Keycloak sign-in: OpenID Connect Authorization Code flow with PKCE (issue #41, stage 6).

Protocol
    - Authorization Code flow with PKCE ``S256`` and a confidential client
      (``client_secret_basic``). The client secret is read at start from its
      own protected file (``oidc.client_secret_file``), never from the
      configuration or the repository.
    - ``state`` (32 random bytes), ``nonce`` (32 random bytes) and the PKCE
      verifier (64 random bytes) are kept on the server, in ``oidc_requests``,
      for 10 minutes and used once. The state is stored as a digest, and the
      request is bound to the browser that started it by the
      ``__Host-sakura_oidc`` cookie, whose digest must match on the callback.
    - The ``redirect_uri`` is fixed: ``public_url`` + ``/auth/oidc/callback``.
      The post-sign-in target is kept on the server and limited like the local
      ``next`` (``/reports`` or ``/reports/<valid id>``).

Token validation (PyJWT with cryptography; no cryptography of our own)
    - The signature is checked with the provider's JWKS, fetched from the
      discovered ``jwks_uri``, so keys can be rotated. PyJWKClient keeps a fetched set for 5 minutes, and a
      token with an unknown ``kid`` refetches it, at most once every 30
      seconds. A new key is therefore picked up when the set is renewed or
      on its first use (unless the set was fetched less than 30 seconds
      before; then that one sign-in fails and the next succeeds). A key
      removed from the set is refused within 5 minutes.
    - Only asymmetric algorithms are accepted (RS256/384/512, PS256/384/512,
      ES256/384); ``none`` and HMAC never are.
    - ``iss`` must equal ``oidc.issuer``, ``aud`` must hold the client ID
      (and ``azp`` must name it when present or when ``aud`` lists others),
      ``exp`` and ``iat`` are required (30 seconds of leeway), ``nonce``
      must equal the one sent, ``sub`` is required.
    - Discovery must report the configured issuer, and every endpoint must be
      HTTPS on the issuer's origin. HTTP redirects are not followed.

Authorisation
    The ID token must carry the client role ``oidc.required_role``
    (``resource_access.<client_id>.roles``), checked here on the server.
    Every ``oidc.recheck_minutes`` (default 5) the next request refreshes the
    tokens with the stored refresh token and checks the role again. A removed
    role, a disabled account or an ended Keycloak session (``invalid_grant``)
    ends the session; so does any failure to complete the check
    (provider unreachable, bad response, invalid token): fail-closed. Local
    accounts and local sessions do not depend on the provider.

Identities
    An OIDC session has no local account (``user_id`` is NULL); its
    ``subject`` is the token's ``sub``. Local accounts and Keycloak
    identities are never linked, by name, e-mail or anything else.
"""
import base64
from dataclasses import dataclass
import hashlib
import http.client
import json
import re
import secrets
import ssl
import threading
import time
from urllib import error as urlerror, request as urlrequest
from urllib.parse import quote, urlencode, urlsplit

import jwt

from . import accounts as acc
from .sessions import UNKNOWN, SignIn, digest, new_token, valid_token

ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384")
CALLBACK_PATH = "/auth/oidc/callback"
REQUEST_LIFETIME = 600
MAX_PENDING = 1000
TIMEOUT = 5.0          # each connect and read
DEADLINE = 10.0        # a whole response, so a slow trickle cannot hold a request
MAX_RESPONSE = 1024 * 1024
DISCOVERY_TTL = 3600
LEEWAY = 30
USERNAME = re.compile(r"[A-Za-z0-9._@+-]{1,64}")
CLAIM_TEXT = re.compile(r"[\x21-\x7e]{1,255}")


class OidcError(Exception):
    """The sign-in or the check failed. ``reason``: unavailable, invalid, no_role or revoked."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Settings:
    issuer: str
    client_id: str
    client_secret: str
    required_role: str
    redirect_uri: str
    recheck_seconds: int = 300
    ca_file: str | None = None

    def __repr__(self):  # the secret never reaches a log or a traceback
        return f"Settings(issuer={self.issuer!r}, client_id={self.client_id!r})"


@dataclass(frozen=True)
class Identity:
    subject: str
    username: str
    refresh_token: str


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def pkce_challenge(verifier):
    return b64url(hashlib.sha256(verifier.encode("ascii")).digest())


class _NoRedirect(urlrequest.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _read(response, deadline):
    chunks, size = [], 0
    while True:
        if time.monotonic() > deadline:
            raise OidcError("unavailable")
        chunk = response.read1(65536)
        if not chunk:
            return b"".join(chunks)
        size += len(chunk)
        if size > MAX_RESPONSE:
            raise OidcError("unavailable")
        chunks.append(chunk)


class _KeySet(jwt.PyJWKClient):
    """PyJWKClient (key selection, caching, rotation) with its download done by ``Provider._call``.

    PyJWT's own download has no size or total-time limit, so ``fetch_data`` is
    replaced; parsing and verification stay in PyJWT.
    """

    def __init__(self, provider, uri):
        super().__init__(uri, cache_jwk_set=True, lifespan=provider.JWKS_LIFESPAN, timeout=TIMEOUT,
                         cooldown_duration=provider.JWKS_COOLDOWN)
        self.provider = provider

    def fetch_data(self):
        try:
            data = self.provider._get(self.uri)
        except OidcError:
            raise jwt.PyJWKClientConnectionError("the provider's key set could not be fetched") from None
        if self.jwk_set_cache is not None:
            self.jwk_set_cache.put(data)
        self._last_successful_fetch = time.monotonic()
        return data


def _origin(url):
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port


class Provider:
    """One Keycloak realm and client: discovery, token endpoint and token validation."""

    JWKS_LIFESPAN = 300  # seconds a fetched key set is used; a removed key is refused at the latest then
    JWKS_COOLDOWN = 30   # an unknown kid refetches the set at most this often

    def __init__(self, settings, clock=time.time):
        self.settings = settings
        self.clock = clock
        self.context = ssl.create_default_context(cafile=settings.ca_file)
        self.opener = urlrequest.build_opener(urlrequest.HTTPSHandler(context=self.context), _NoRedirect())
        self._metadata, self._fetched, self._jwks = None, None, None
        self._lock = threading.Lock()

    # HTTP --------------------------------------------------------------

    def _call(self, req):
        """(status, JSON object) from the provider. Every call, including the JWKS, comes through here.

        Only HTTPS on the issuer's origin, certificate verified (``ca_file`` or
        the system store), no redirects, at most 1 MiB, 5 seconds for each
        connect or read and 10 seconds for the whole response.
        """
        if urlsplit(req.full_url).scheme != "https" or _origin(req.full_url) != _origin(self.settings.issuer):
            raise OidcError("unavailable")
        deadline = time.monotonic() + DEADLINE
        try:
            try:
                with self.opener.open(req, timeout=TIMEOUT) as response:
                    status, body = response.status, _read(response, deadline)
            except urlerror.HTTPError as error:
                with error:
                    status, body = error.code, _read(error, deadline)
        except OidcError:
            raise
        except (urlerror.URLError, OSError, ValueError, http.client.HTTPException):
            raise OidcError("unavailable") from None
        if not 200 <= status < 500:  # also a redirect, which is never followed
            raise OidcError("unavailable")
        try:
            data = json.loads(body)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise OidcError("unavailable")
        return status, data

    def _get(self, url):
        status, data = self._call(urlrequest.Request(url, headers={"Accept": "application/json"}))
        if status != 200:
            raise OidcError("unavailable")
        return data

    def _token(self, form):
        s = self.settings
        credentials = quote(s.client_id, safe="") + ":" + quote(s.client_secret, safe="")
        req = urlrequest.Request(
            self.metadata()["token_endpoint"], data=urlencode(form).encode("ascii"), method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json",
                     "Authorization": "Basic " + base64.b64encode(credentials.encode("utf-8")).decode("ascii")})
        status, data = self._call(req)
        if status == 200:
            return data
        if status in (400, 401) and data.get("error") == "invalid_grant":
            raise OidcError("revoked")
        raise OidcError("unavailable")

    # Discovery and keys ------------------------------------------------

    def metadata(self):
        with self._lock:
            now = self.clock()
            if self._metadata is not None and now - self._fetched < DISCOVERY_TTL:
                return self._metadata
            data = self._get(self.settings.issuer + "/.well-known/openid-configuration")
            if data.get("issuer") != self.settings.issuer:
                raise OidcError("unavailable")
            origin = _origin(self.settings.issuer)
            for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
                url = data.get(name)
                if not isinstance(url, str) or _origin(url) != origin or urlsplit(url).scheme != "https":
                    raise OidcError("unavailable")
            methods = data.get("code_challenge_methods_supported")
            if methods is not None and "S256" not in methods:
                raise OidcError("unavailable")
            if self._jwks is None or self._metadata is None or self._metadata["jwks_uri"] != data["jwks_uri"]:
                self._jwks = _KeySet(self, data["jwks_uri"])
            self._metadata, self._fetched = data, now
            return data

    # Flow --------------------------------------------------------------

    def authorization_url(self, state, nonce, verifier):
        query = urlencode({"response_type": "code", "client_id": self.settings.client_id,
                           "redirect_uri": self.settings.redirect_uri, "scope": "openid",
                           "state": state, "nonce": nonce, "code_challenge": pkce_challenge(verifier),
                           "code_challenge_method": "S256"})
        endpoint = self.metadata()["authorization_endpoint"]
        return endpoint + ("&" if "?" in endpoint else "?") + query

    def exchange(self, code, verifier, nonce):
        tokens = self._token({"grant_type": "authorization_code", "code": code,
                              "redirect_uri": self.settings.redirect_uri, "code_verifier": verifier})
        return self._identity(tokens, nonce=nonce)

    def refresh(self, refresh_token, subject):
        tokens = self._token({"grant_type": "refresh_token", "refresh_token": refresh_token})
        return self._identity(tokens, subject=subject)

    def _identity(self, tokens, nonce=None, subject=None):
        id_token, refresh_token = tokens.get("id_token"), tokens.get("refresh_token")
        if not isinstance(id_token, str) or not isinstance(refresh_token, str) or not refresh_token:
            raise OidcError("invalid")
        claims = self.validate(id_token, nonce)
        if subject is not None and claims["sub"] != subject:
            raise OidcError("invalid")
        resource = claims.get("resource_access")
        client = resource.get(self.settings.client_id) if isinstance(resource, dict) else None
        roles = client.get("roles") if isinstance(client, dict) else None
        if not isinstance(roles, list) or self.settings.required_role not in roles:
            raise OidcError("no_role")
        name = claims.get("preferred_username")
        username = name if isinstance(name, str) and USERNAME.fullmatch(name) else "sso-" + claims["sub"][:12]
        return Identity(claims["sub"], username, refresh_token)

    def validate(self, token, nonce=None):
        """The verified claims of an ID token. Raises OidcError("invalid") or ("unavailable")."""
        s = self.settings
        self.metadata()
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") not in ALGORITHMS:
                raise OidcError("invalid")
            key = self._jwks.get_signing_key_from_jwt(token)
            claims = jwt.decode(token, key, algorithms=list(ALGORITHMS), audience=s.client_id, issuer=s.issuer,
                                leeway=LEEWAY, options={"require": ["exp", "iat", "iss", "aud", "sub"]})
        except jwt.PyJWKClientConnectionError:
            raise OidcError("unavailable") from None
        except (jwt.PyJWTError, ValueError, TypeError, KeyError):
            raise OidcError("invalid") from None
        audience = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
        azp = claims.get("azp")
        if (azp is not None or len(audience) > 1) and azp != s.client_id:
            raise OidcError("invalid")
        if not isinstance(claims["sub"], str) or not CLAIM_TEXT.fullmatch(claims["sub"]):
            raise OidcError("invalid")
        if claims.get("typ", "ID") != "ID":
            raise OidcError("invalid")
        if nonce is not None and not (isinstance(claims.get("nonce"), str)
                                      and secrets.compare_digest(claims["nonce"], nonce)):
            raise OidcError("invalid")
        return claims


def read_secret(path):
    """The client secret from its own file: regular, not a link, owner root or us, mode 0600 or stricter.

    Every directory above it must be owned by root or the viewer and not
    writable by others, so the file cannot be replaced after this check.
    """
    import os
    import stat
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        raise ValueError(f"cannot open the OIDC client secret file: {error.strerror}") from None
    info = os.fstat(handle)
    if not stat.S_ISREG(info.st_mode):
        os.close(handle)
        raise ValueError("the OIDC client secret file is not a regular file")
    with os.fdopen(handle, "rb") as stream:
        if info.st_uid not in (0, os.geteuid()) or info.st_mode & 0o077 or info.st_nlink != 1:
            raise ValueError("the OIDC client secret file must be owned by root or the viewer, mode 0600 or 0400, "
                             "with no other links")
        path = os.fspath(path)
        if not os.path.isabs(path) or os.path.normpath(path) != path:
            raise ValueError("the OIDC client secret file needs a normalised absolute path")
        try:
            acc._check_parents(path, os.geteuid())  # no other account can swap the file or a directory above it
        except acc.UnsafeStorage:
            raise ValueError("a directory above the OIDC client secret file can be changed by other accounts, "
                             "or is a link") from None
        data = stream.read(4097)
    try:
        text = data.decode("ascii").rstrip("\n")
    except UnicodeDecodeError:
        text = ""
    if not 16 <= len(text) <= 512 or not text.isprintable() or " " in text:
        raise ValueError("the OIDC client secret file must hold one line of 16 to 512 printable ASCII characters")
    return text


class OidcSignIn:
    """The OIDC side of the shared session mechanism (``sessions.SessionManager``)."""

    def __init__(self, manager, provider):
        self.manager = manager
        self.provider = provider
        self.recheck = provider.settings.recheck_seconds
        st = provider.settings
        # A session belongs to the settings it was granted under; changing any of them ends it.
        self.settings_hash = digest(json.dumps(["sakura-reports oidc", st.issuer, st.client_id, st.required_role]))
        self._locks = {}
        self._locks_guard = threading.Lock()

    # Start ---------------------------------------------------------------

    def begin(self, next_path, client):
        """(authorisation URL, browser binding token). Raises OidcError or sessions.Unavailable."""
        self.provider.metadata()  # the provider must be reachable before anything is stored
        state, nonce, binding = new_token(), new_token(), new_token()
        verifier = secrets.token_urlsafe(64)
        now = int(self.manager.clock())

        def work(store):
            with store.transaction() as c:
                c.execute("DELETE FROM oidc_requests WHERE expires_at <= ?", (now,))
                pending = c.execute("SELECT count(*), sum(client_hash = ?) FROM oidc_requests",
                                    (digest("client:" + client),)).fetchone()
                if pending[0] >= MAX_PENDING or (pending[1] or 0) >= 20:
                    raise OidcError("unavailable")
                c.execute("INSERT INTO oidc_requests VALUES (?, ?, ?, ?, ?, ?, ?)",
                          (digest(state), digest(binding), digest("client:" + client), nonce, verifier, next_path,
                           now + REQUEST_LIFETIME))
        self.manager._run(work)
        return self.provider.authorization_url(state, nonce, verifier), binding

    # Callback -------------------------------------------------------------

    def complete(self, state, code, error, binding, client, previous):
        """A sessions.SignIn with outcome signed_in, no_role or sso_failed, and the stored target."""
        now = int(self.manager.clock())

        def take(store):
            if not valid_token(state):
                return None
            with store.transaction() as c:
                row = c.execute("SELECT binding_hash, nonce, verifier, next, expires_at FROM oidc_requests "
                                "WHERE state_hash = ?", (digest(state),)).fetchone()
                c.execute("DELETE FROM oidc_requests WHERE state_hash = ?", (digest(state),))  # used once
            return row

        row = self.manager._run(take)
        next_path = row[3] if row else None
        if (row is None or row[4] <= now or not valid_token(binding)
                or not secrets.compare_digest(row[0], digest(binding))):
            self._event("sso_failed", None, client)
            return SignIn("sso_failed", next=next_path)
        if error is not None or not isinstance(code, str) or not CLAIM_TEXT.fullmatch(code[:255]) \
                or len(code) > 2048:
            self._event("sso_failed", None, client)
            return SignIn("sso_failed", next=next_path)
        try:
            identity = self.provider.exchange(code, row[2], row[1])
        except OidcError as failure:
            outcome = "no_role" if failure.reason == "no_role" else "sso_failed"
            self._event(outcome, None, client)
            return SignIn(outcome, next=next_path)
        token = new_token()

        def create(store):
            with store.transaction() as c:
                c.execute("INSERT INTO sessions (id_hash, method, user_id, subject, session_epoch, created_at, "
                          "last_seen, expires_at) VALUES (?, 'oidc', NULL, ?, 0, ?, ?, ?)",
                          (digest(token), identity.subject, now, now, now + self.manager.longest))
                c.execute("INSERT INTO oidc_sessions VALUES (?, ?, ?, ?, ?)",
                          (digest(token), self.settings_hash, identity.username, identity.refresh_token, now))
                if valid_token(previous):
                    c.execute("DELETE FROM sessions WHERE id_hash = ?", (digest(previous),))
                self._insert_event(c, "signed_in", identity.username, client)
        self.manager._run(create)
        return SignIn("signed_in", token, next=next_path)

    def _insert_event(self, c, outcome, username, client):
        c.execute("INSERT INTO login_events (at, method, account, outcome, client) VALUES (?, 'oidc', ?, ?, ?)",
                  (acc.now(), username or UNKNOWN, outcome, client))

    def _event(self, outcome, username, client):
        def work(store):
            with store.transaction() as c:
                self._insert_event(c, outcome, username, client)
        self.manager._run(work)

    # Every protected request ---------------------------------------------

    def _lock(self, key):
        with self._locks_guard:
            entry = self._locks.get(key)
            if entry is None:
                entry = self._locks[key] = _Check()
            entry.users += 1
        return entry

    def _unlock(self, key, entry):
        with self._locks_guard:
            entry.users -= 1
            if entry.users == 0:
                self._locks.pop(key, None)

    def _state(self, store, key):
        return store.connection.execute(
            "SELECT o.settings_hash, o.refresh_token, o.checked_at, s.last_seen, s.expires_at FROM oidc_sessions o "
            "JOIN sessions s ON s.id_hash = o.id_hash WHERE o.id_hash = ?", (key,)).fetchone()

    def revalidate(self, store, key, subject, now, end):
        """None while the session may continue, else the reason it has ended.

        ``end(reason)`` deletes the session and records the reason in one
        transaction. Whenever this returns a reason, the session is already
        gone: ended here through ``end``, or by a parallel request, a sign-out
        or cleanup.

        At most once per recheck interval the refresh token is used and the
        new ID token is checked like the first one (signature, issuer,
        audience, expiry, same subject) together with the role. The check
        holds a per-session lock: parallel requests of the session wait for it
        and get its result. A failed check ends the session before the lock is
        released, so no waiting request can use it. After a successful
        refresh the session is read again in the same transaction that stores
        the new refresh token: if it was signed out, ended or changed during
        the refresh, access is refused and nothing is written back. (The
        viewer runs as one process, so the lock covers every request; the
        compare-and-set on the refresh token also keeps a second process from
        writing over a newer token.)
        """
        row = self._state(store, key)
        if row is None:
            return "expired"
        if row[0] == self.settings_hash and now - row[2] < self.recheck:
            return None  # the usual case: no lock, no network
        entry = self._lock(key)
        try:
            with entry.lock:
                if entry.ended:
                    return entry.ended  # a parallel request's check failed and ended the session
                row = self._state(store, key)
                if row is None:
                    return "expired"  # signed out or cleaned up meanwhile
                now = int(self.manager.clock())
                if self.manager.ended(row[3], row[4], now):
                    return self._fail(entry, end, "expired")
                if row[0] != self.settings_hash:
                    return self._fail(entry, end, "revoked")
                if now - row[2] < self.recheck:
                    return None  # checked by a parallel request meanwhile
                try:
                    identity = self.provider.refresh(row[1], subject)
                except OidcError as failure:
                    return self._fail(entry, end, {"revoked": "revoked", "no_role": "no_role"}.get(
                        failure.reason, "sso_failed"))
                return self._store(store, key, row[1], identity, entry, end)
        finally:
            self._unlock(key, entry)

    def _fail(self, entry, end, reason):
        end(reason)  # still under the lock
        entry.ended = reason
        return reason

    def _store(self, store, key, old_token, identity, entry, end):
        """Write the refreshed state only if the session is still the one that was checked, and valid."""
        now = int(self.manager.clock())
        with store.transaction() as c:
            row = c.execute(
                "SELECT o.refresh_token, s.last_seen, s.expires_at FROM oidc_sessions o "
                "JOIN sessions s ON s.id_hash = o.id_hash WHERE o.id_hash = ?", (key,)).fetchone()
            if row is None or row[0] != old_token:
                entry.ended = "expired"
                return "expired"  # signed out, cleaned up or refreshed elsewhere during the refresh
            valid = not self.manager.ended(row[1], row[2], now)
            if valid:
                c.execute("UPDATE oidc_sessions SET refresh_token = ?, checked_at = ?, username = ? "
                          "WHERE id_hash = ? AND refresh_token = ?",
                          (identity.refresh_token, now, identity.username, key, old_token))
        if not valid:
            return self._fail(entry, end, "expired")  # its time ran out during the refresh
        return None


class _Check:
    """The per-session lock of a running check, and how the check ended."""

    def __init__(self):
        self.lock = threading.Lock()
        self.users = 0
        self.ended = None
