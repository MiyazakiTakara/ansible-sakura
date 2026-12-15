"""Viewer configuration. Fail-closed: anything missing, unknown or unsafe stops the start.

The file is TOML (stdlib ``tomllib``), owned by root or the viewer account and
writable by nobody else. Example (stage 11 ships the packaged one):

    publication_dir = "/var/lib/sakura/published"
    allowed_hosts = ["reports.example.edu"]

    [listen]
    host = "127.0.0.1"
    port = 8470

    [auth]
    methods = ["local"]          # "local" (stage 4/5) and/or "oidc" (stage 6)

    [security]
    hsts = true                  # only when the proxy serves HTTPS

No secret is read from this file. OIDC client secrets and session keys come
with their own stages and their own protected files.
"""
from dataclasses import dataclass
import ipaddress
import os
from pathlib import Path
import stat
import tomllib

DEFAULT_PATH = Path("/etc/sakura-reports/config.toml")
MAX_CONFIG_BYTES = 64 * 1024
AUTH_METHODS = frozenset(("local", "oidc"))
_TOP = frozenset(("publication_dir", "allowed_hosts", "listen", "auth", "security"))
_LISTEN = frozenset(("host", "port"))
_AUTH = frozenset(("methods",))
_SECURITY = frozenset(("hsts",))


class ConfigError(Exception):
    """The viewer must not start. The message names the problem, never a secret."""


@dataclass(frozen=True)
class Config:
    publication_dir: Path
    allowed_hosts: tuple
    host: str = "127.0.0.1"
    port: int = 8470
    auth_methods: tuple = ()
    hsts: bool = False


def _private_file(path):
    """Read the file without following links; owner root or us, no group or other write."""
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        raise ConfigError(f"cannot open configuration {path}: {error.strerror}") from None
    with os.fdopen(handle, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ConfigError("configuration is not a regular file")
        if info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022:
            raise ConfigError("configuration must be owned by root or the viewer and not group or world writable")
        data = stream.read(MAX_CONFIG_BYTES + 1)
    if len(data) > MAX_CONFIG_BYTES:
        raise ConfigError("configuration is too large")
    return data


def _unknown(section, values, allowed):
    extra = sorted(set(values) - allowed)
    if extra:
        raise ConfigError(f"unknown setting in {section}: {', '.join(extra)}")


def parse(data):
    """A Config from TOML text (bytes or str). Raises ConfigError."""
    try:
        raw = tomllib.loads(data.decode("utf-8") if isinstance(data, bytes) else data)
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"configuration is not valid TOML: {error}") from None
    _unknown("configuration", raw, _TOP)
    for section, allowed in (("listen", _LISTEN), ("auth", _AUTH), ("security", _SECURITY)):
        if not isinstance(raw.get(section, {}), dict):
            raise ConfigError(f"[{section}] must be a table")
        _unknown(f"[{section}]", raw.get(section, {}), allowed)

    directory = raw.get("publication_dir")
    if not isinstance(directory, str) or not directory.startswith("/") or os.path.normpath(directory) != directory:
        raise ConfigError("publication_dir must be a normalised absolute path")

    hosts = raw.get("allowed_hosts")
    if (not isinstance(hosts, list) or not hosts or len(hosts) > 16
            or not all(isinstance(h, str) and h and h != "*" and len(h) <= 253 and h.isascii() for h in hosts)):
        raise ConfigError("allowed_hosts must list the host names the proxy forwards (no wildcard)")

    listen = raw.get("listen", {})
    host = listen.get("host", "127.0.0.1")
    port = listen.get("port", 8470)
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except (TypeError, ValueError):
        loopback = False
    if not loopback:
        raise ConfigError("listen.host must be a loopback address; publish the viewer through the HTTPS proxy")
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ConfigError("listen.port must be an integer from 1024 to 65535")

    methods = raw.get("auth", {}).get("methods")
    if (not isinstance(methods, list) or not methods or len(set(methods)) != len(methods)
            or not all(m in AUTH_METHODS for m in methods)):
        raise ConfigError("auth.methods must name at least one of: local, oidc. Anonymous access is not supported")

    hsts = raw.get("security", {}).get("hsts", False)
    if type(hsts) is not bool:
        raise ConfigError("security.hsts must be true or false")
    return Config(Path(directory), tuple(hosts), host, port, tuple(methods), hsts)


def load(path=None):
    """Load and validate the configuration file. Raises ConfigError."""
    path = Path(path or os.environ.get("SAKURA_REPORTS_CONFIG") or DEFAULT_PATH)
    if not path.is_absolute():
        raise ConfigError("the configuration path must be absolute")
    return parse(_private_file(path))
