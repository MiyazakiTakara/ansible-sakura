"""Authentication boundary. There is no anonymous access to any report.

Every report route asks an ``Authenticator`` for the signed-in principal and
redirects to sign-in when there is none. Stage 5 implements the ``local``
method with server-side sessions (``sessions.SessionManager``). Stage 6 adds
``oidc`` as a second sign-in method that creates the same kind of session;
until then a configuration naming ``oidc`` is refused (fail-closed).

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


IMPLEMENTED = frozenset(("local",))


def from_config(config):
    """The authenticator for the configured methods. Raises NotAvailable or Unavailable (fail-closed)."""
    missing = [m for m in config.auth_methods if m not in IMPLEMENTED]
    if missing or not config.auth_methods:
        raise NotAvailable("sign-in method not available in this version: " + ", ".join(missing or ["none"]))
    manager = SessionManager(config.data_dir, config.idle_minutes, config.max_hours, config.max_concurrent_hashes)
    manager.check()  # the account database must open now, or the viewer does not start
    return SessionAuthenticator(manager, config.trusted_proxies)


class SessionAuthenticator:
    def __init__(self, manager, trusted_proxies=()):
        self.manager = manager
        self.trusted = frozenset(trusted_proxies)

    def background(self):
        """A context manager for the application's lifetime: periodic session cleanup."""
        return _Maintenance(self.manager)

    def client(self, request):
        return client_address(request, self.trusted)

    def authenticate(self, request):
        session, reason = self.manager.resume(request.cookies.get(SESSION_COOKIE), self.client(request))
        request.state.session = session
        request.state.session_end = reason if reason in ("expired", "revoked") else None
        if session is None:
            return None
        return Principal(session.name, session.method, session.form_token())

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
           "client_address", "SessionAuthenticator", "SESSION_COOKIE", "LOGIN_COOKIE"]
