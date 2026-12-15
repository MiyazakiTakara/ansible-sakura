"""Authentication boundary. There is no anonymous access to any report.

Stage 3 defines the boundary only: every report route asks an
``Authenticator`` for the signed-in principal and redirects to sign-in when
there is none. Local accounts (stages 4 and 5) and Keycloak OIDC (stage 6)
plug in here. Until they exist, ``from_config`` refuses every configured
method, so the viewer cannot be started at all (fail-closed).
"""
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import quote

from .store import valid_id


@dataclass(frozen=True)
class Principal:
    name: str
    method: str  # "local" or "oidc"


class Authenticator(Protocol):
    def authenticate(self, request) -> Principal | None:
        """The signed-in principal for this request, or None. Must never raise for bad input."""


class NotAvailable(Exception):
    """A configured sign-in method is not implemented in this version."""


def from_config(config):
    """The authenticator for the configured methods. Raises NotAvailable in stage 3."""
    missing = [m for m in config.auth_methods if m not in IMPLEMENTED]
    if missing or not config.auth_methods:
        raise NotAvailable("sign-in method not available in this version: " + ", ".join(missing or ["none"]))
    raise NotAvailable("sign-in methods arrive in stages 4 to 6")  # pragma: no cover


IMPLEMENTED = frozenset()


def safe_next(path):
    """Only /reports and /reports/<valid id> survive as the post-sign-in target (DESIGN.md section 6)."""
    if path == "/reports":
        return path
    if isinstance(path, str) and path.startswith("/reports/") and valid_id(path[len("/reports/"):]):
        return path
    return "/reports"


def login_url(path):
    return "/login?next=" + quote(safe_next(path), safe="/")
