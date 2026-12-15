"""Authentication boundary. There is no anonymous access to any report.

Every report route asks an ``Authenticator`` for the signed-in principal and
redirects to sign-in when there is none. Two sign-in methods, configured in
``auth.methods`` alone or together, create the same kind of server-side
session (``sessions.SessionManager``): ``local`` (stage 5, accounts managed
with the ``sakura-reports`` command) and ``oidc`` (stage 6, Keycloak, see
``sso.py``). A method that is not configured has no routes and no button.

Client addresses (for throttling and the sign-in log) come from the TCP peer.
``X-Forwarded-For`` is used only when the peer is listed in
``proxy.trusted``, and then only its right-most address that is not itself a
trusted proxy; a malformed header is ignored. Nothing else from the request
is trusted for identity or scheme: cookies are always ``Secure``.
"""
from dataclasses import dataclass
import ipaddress
import threading
from typing import Protocol
from urllib.parse import quote

from .sessions import SessionManager, Unavailable
from .store import valid_id

SESSION_COOKIE = "__Host-sakura_session"
LOGIN_COOKIE = "__Host-sakura_login"
OIDC_COOKIE = "__Host-sakura_oidc"


@dataclass(frozen=True)
class Principal:
    name: str
    method: str  # "local" or "oidc"
    form_token: str = ""  # CSRF token for this session's forms


class Authenticator(Protocol):
    def authenticate(self, request) -> Principal | None:
        """The signed-in principal for this request, or None. Raises Unavailable when it cannot tell."""


class NotAvailable(Exception):
    """A configured sign-in method is not implemented in this version."""


IMPLEMENTED = frozenset(("local", "oidc"))


def from_config(config):
    """The authenticator for the configured methods. Raises NotAvailable or Unavailable (fail-closed).

    The OIDC client secret is read here, at start; a missing or unsafe secret
    file stops the start (NotAvailable). The identity provider itself is not
    contacted until the first SSO sign-in, so an unreachable provider never
    stops the viewer or local sign-in.
    """
    missing = [m for m in config.auth_methods if m not in IMPLEMENTED]
    if missing or not config.auth_methods:
        raise NotAvailable("sign-in method not available in this version: " + ", ".join(missing or ["none"]))
    if "oidc" in config.auth_methods and config.oidc is None:
        raise NotAvailable("oidc needs the [oidc] settings")
    manager = SessionManager(config.data_dir, config.idle_minutes, config.max_hours, config.max_concurrent_hashes)
    manager.check()  # the account database must open now, or the viewer does not start
    if "oidc" in config.auth_methods:
        from . import sso
        o = config.oidc
        try:
            secret = sso.read_secret(o.client_secret_file)
        except ValueError as error:
            raise NotAvailable(str(error)) from None
        settings = sso.Settings(o.issuer, o.client_id, secret, o.required_role,
                                config.public_origin + sso.CALLBACK_PATH, o.recheck_minutes * 60,
                                str(o.ca_file) if o.ca_file else None)
        try:
            manager.oidc = sso.OidcSignIn(manager, sso.Provider(settings))
        except (OSError, ValueError) as error:  # an unreadable ca_file
            raise NotAvailable(f"oidc.ca_file cannot be used ({type(error).__name__})") from None
    return SessionAuthenticator(manager, config.trusted_proxies, tuple(config.auth_methods))


class SessionAuthenticator:
    def __init__(self, manager, trusted_proxies=(), methods=("local",)):
        self.manager = manager
        self.trusted = frozenset(trusted_proxies)
        self.methods = tuple(methods)
        if "oidc" in self.methods and manager.oidc is None:
            raise NotAvailable("oidc needs its provider settings")
        manager.methods = frozenset(self.methods)  # sessions of any other method end

    def background(self):
        """A context manager for the application's lifetime: periodic session cleanup."""
        return _Maintenance(self.manager)

    def client(self, request):
        return client_address(request, self.trusted)

    def authenticate(self, request, for_sign_out=False):
        """The principal. ``for_sign_out`` skips the Keycloak re-check: ending a session never waits for the
        provider and never needs it to answer (the CSRF check still applies)."""
        session, reason = self.manager.resume(request.cookies.get(SESSION_COOKIE), self.client(request),
                                              revalidate=not for_sign_out)
        request.state.session = session
        request.state.session_end = reason if reason in ("expired", "revoked", "no_role", "sso_failed") else None
        if session is None:
            return None
        return Principal(session.name, session.method, session.form_token())

    def begin_sso(self, request, next_path):
        return self.manager.oidc.begin(next_path, self.client(request))

    def complete_sso(self, request, state, code, error):
        return self.manager.oidc.complete(state, code, error, request.cookies.get(OIDC_COOKIE), self.client(request),
                                          request.cookies.get(SESSION_COOKIE))

    def sign_in(self, request, username, password):
        # The session cookie this browser sent, if any, ends when the new one starts.
        return self.manager.sign_in(username, password, self.client(request), request.cookies.get(SESSION_COOKIE))

    def sign_out(self, request):
        session = getattr(request.state, "session", None)
        if session is not None:
            self.manager.sign_out(session, self.client(request))


class _Maintenance:
    def __init__(self, manager):
        self.manager, self.stop = manager, threading.Event()
        self.thread = threading.Thread(target=manager.maintenance_loop, args=(self.stop,),
                                       name="sakura-reports-cleanup", daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(timeout=5)


def _ip(text):
    try:
        address = ipaddress.ip_address(text.strip())
    except ValueError:
        return None
    return str(getattr(address, "ipv4_mapped", None) or address)


def client_address(request, trusted):
    """The client's address: the TCP peer, or the proxy's report of it when the peer is a trusted proxy."""
    peer = _ip(request.client.host) if request.client else None
    peer = peer or "unknown"
    if peer not in trusted:
        return peer
    values = request.headers.getlist("x-forwarded-for")
    if not values:
        return peer
    hops = [_ip(part) for value in values for part in value.split(",")]
    if not hops or None in hops or len(hops) > 32:
        return peer
    for hop in reversed(hops):
        if hop not in trusted:
            return hop
    return peer


def safe_next(path):
    """Only /reports and /reports/<valid id> survive as the post-sign-in target (DESIGN.md section 6)."""
    if path == "/reports":
        return path
    if isinstance(path, str) and path.startswith("/reports/") and valid_id(path[len("/reports/"):]):
        return path
    return "/reports"


def login_url(path, error=None):
    url = "/login?next=" + quote(safe_next(path), safe="/")
    return url + "&error=" + error if error else url


__all__ = ["Principal", "Authenticator", "NotAvailable", "Unavailable", "from_config", "safe_next", "login_url",
           "client_address", "SessionAuthenticator", "SESSION_COOKIE", "LOGIN_COOKIE", "OIDC_COOKIE"]
