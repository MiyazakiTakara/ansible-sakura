"""Viewer configuration. Fail-closed: anything missing, unknown or unsafe stops the start.

The file is TOML (stdlib ``tomllib``), owned by root or the viewer account and
writable by nobody else. Example (stage 11 ships the packaged one):

    publication_dir = "/var/lib/sakura/published"
    publication_owner = "sakura"         # the account that publishes (controller)
    publication_group = "sakura-reports" # the group the viewer reads through
    data_dir = "/var/lib/sakura-reports" # the viewer's own data (accounts), mode 0700
    allowed_hosts = ["reports.example.edu"]
    public_url = "https://reports.example.edu"  # the exact origin browsers use (scheme, host, port)

    [listen]
    host = "127.0.0.1"
    port = 8470

    [auth]
    methods = ["local", "oidc"]  # "local", "oidc" (Keycloak) or both
    max_concurrent_hashes = 2    # Argon2id verifications at once (64 MiB each)

    [sessions]
    idle_minutes = 30            # sign out after this long without a request (5 to 240)
    max_hours = 12               # and at the latest this long after sign-in (1 to 24)

    [proxy]
    trusted = ["127.0.0.1"]      # peers whose X-Forwarded-For is believed (default: none)

    [oidc]                       # required when auth.methods holds "oidc"
    issuer = "https://sso.example.edu/realms/example"
    client_id = "sakura-reports"
    client_secret_file = "/etc/sakura-reports/oidc-client-secret"   # 0600, one line
    required_role = "sakura-reports-viewer"
    recheck_minutes = 5          # 1 to 60
    ca_file = "/etc/ssl/certs/ca-certificates.crt"                  # optional

    [security]
    hsts = true                  # only when the proxy serves HTTPS

Every value is checked for its type as well as its meaning; a value of the
wrong type is a refusal to start, never a crash or a default. Host names are
lower-case DNS names or IPv4 addresses, without wildcards.

No secret is read from this file. Sessions need no signing key: their IDs are
random and stored only as digests. The OIDC client secret lives in its own
protected file, read at start (``sso.read_secret``).
"""
from dataclasses import dataclass
import grp
import ipaddress
import os
from pathlib import Path
import pwd
import re
import stat
import tomllib

DEFAULT_PATH = Path("/etc/sakura-reports/config.toml")
MAX_CONFIG_BYTES = 64 * 1024
AUTH_METHODS = frozenset(("local", "oidc"))
_TOP = frozenset(("publication_dir", "publication_owner", "publication_group", "data_dir", "allowed_hosts",
                  "public_url", "listen", "auth", "security", "sessions", "proxy", "oidc"))
ACCOUNT = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
MAX_HOSTS = 16
_LISTEN = frozenset(("host", "port"))
_AUTH = frozenset(("methods", "max_concurrent_hashes"))
_SESSIONS = frozenset(("idle_minutes", "max_hours"))
_PROXY = frozenset(("trusted",))
_OIDC = frozenset(("issuer", "client_id", "client_secret_file", "required_role", "recheck_minutes", "ca_file"))
ISSUER = re.compile(r"https://([a-z0-9.-]+)(?::([1-9][0-9]{0,4}))?(/[A-Za-z0-9._~%-]+)*")
CLIENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_SECURITY = frozenset(("hsts",))


class ConfigError(Exception):
    """The viewer must not start. The message names the problem, never a secret."""


@dataclass(frozen=True)
class Config:
    publication_dir: Path
    allowed_hosts: tuple
    publication_owner: str = ""
    publication_group: str = ""
    data_dir: Path = Path("/var/lib/sakura-reports")
    host: str = "127.0.0.1"
    port: int = 8470
    auth_methods: tuple = ()
    hsts: bool = False
    idle_minutes: int = 30
    max_hours: int = 12
    max_concurrent_hashes: int = 2
    trusted_proxies: tuple = ()
    public_origin: str = ""  # "https://host" or "https://host:port", from public_url
    oidc: "OidcConfig | None" = None


@dataclass(frozen=True)
class OidcConfig:
    issuer: str
    client_id: str = "sakura-reports"
    client_secret_file: Path = Path("/etc/sakura-reports/oidc-client-secret")
    required_role: str = "sakura-reports-viewer"
    recheck_minutes: int = 5
    ca_file: Path | None = None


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


def valid_host_name(value):
    """A lower-case DNS name or a dotted IPv4 address; no wildcard, port, IPv6 or trailing dot."""
    if not isinstance(value, str) or not 0 < len(value) <= 253 or not value.isascii():
        return False
    labels = value.split(".")
    if all(label.isdigit() for label in labels):
        try:
            return isinstance(ipaddress.ip_address(value), ipaddress.IPv4Address)
        except ValueError:
            return False
    return all(LABEL.fullmatch(label) for label in labels) and not labels[-1].isdigit()


def account_ids(config):
    """(uid, gid) of the publishing account and the publication group. Raises ConfigError."""
    try:
        uid = pwd.getpwnam(config.publication_owner).pw_uid
    except KeyError:
        raise ConfigError("publication_owner names an account that does not exist") from None
    try:
        gid = grp.getgrnam(config.publication_group).gr_gid
    except KeyError:
        raise ConfigError("publication_group names a group that does not exist") from None
    return uid, gid


def _unknown(section, values, allowed):
    extra = sorted(set(values) - allowed)
    if extra:
        # Names are echoed only when they look like setting names, never a pasted value.
        shown = [name for name in extra if re.fullmatch(r"[a-z_]{1,40}", name)]
        detail = ", ".join(shown) if len(shown) == len(extra) else f"{len(extra)} name(s)"
        raise ConfigError(f"unknown setting in {section}: {detail}")


def parse(data):
    """A Config from TOML text (bytes or str). Raises ConfigError."""
    try:
        raw = tomllib.loads(data.decode("utf-8") if isinstance(data, bytes) else data)
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        # The decoder's message can quote the file; only its position is reported.
        where = f" (line {error.lineno})" if getattr(error, "lineno", None) else ""
        raise ConfigError(f"configuration is not valid TOML{where}") from None
    except Exception:
        raise ConfigError("configuration cannot be read") from None
    _unknown("configuration", raw, _TOP)
    for section, allowed in (("listen", _LISTEN), ("auth", _AUTH), ("security", _SECURITY),
                             ("sessions", _SESSIONS), ("proxy", _PROXY), ("oidc", _OIDC)):
        if not isinstance(raw.get(section, {}), dict):
            raise ConfigError(f"[{section}] must be a table")
        _unknown(f"[{section}]", raw.get(section, {}), allowed)

    for key in ("publication_owner", "publication_group"):
        value = raw.get(key)
        if not isinstance(value, str) or not ACCOUNT.fullmatch(value) or value == "root":
            raise ConfigError(f"{key} must name a non-root account or group")

    directory = raw.get("publication_dir")
    if not isinstance(directory, str) or not directory.startswith("/") or os.path.normpath(directory) != directory:
        raise ConfigError("publication_dir must be a normalised absolute path")

    data_dir = raw.get("data_dir")
    if not isinstance(data_dir, str) or not data_dir.startswith("/") or os.path.normpath(data_dir) != data_dir \
            or data_dir == "/":
        raise ConfigError("data_dir must be a normalised absolute path")
    if _inside(data_dir, directory) or _inside(directory, data_dir):
        raise ConfigError("data_dir and publication_dir must be separate directories, neither inside the other")

    hosts = raw.get("allowed_hosts")
    if not isinstance(hosts, list) or not hosts or len(hosts) > MAX_HOSTS:
        raise ConfigError(f"allowed_hosts must list 1 to {MAX_HOSTS} host names the proxy forwards")
    if any(isinstance(h, str) and "*" in h for h in hosts):
        raise ConfigError("allowed_hosts must not contain wildcards")
    if not all(valid_host_name(h) for h in hosts):
        raise ConfigError("allowed_hosts must hold lower-case DNS names or IPv4 addresses without ports")
    if len(set(hosts)) != len(hosts):
        raise ConfigError("allowed_hosts lists a name twice")

    public_origin = _public_origin(raw.get("public_url"), hosts)

    listen = raw.get("listen", {})
    host = listen.get("host", "127.0.0.1")
    port = listen.get("port", 8470)
    try:
        loopback = isinstance(host, str) and ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        raise ConfigError("listen.host must be a loopback address; publish the viewer through the HTTPS proxy")
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ConfigError("listen.port must be an integer from 1024 to 65535")

    methods = raw.get("auth", {}).get("methods")
    if (not isinstance(methods, list) or not methods or not all(isinstance(m, str) for m in methods)
            or len(set(methods)) != len(methods) or not set(methods) <= AUTH_METHODS):
        raise ConfigError("auth.methods must name at least one of: local, oidc. Anonymous access is not supported")

    hashes = raw.get("auth", {}).get("max_concurrent_hashes", 2)
    if type(hashes) is not int or not 1 <= hashes <= 8:
        raise ConfigError("auth.max_concurrent_hashes must be an integer from 1 to 8")

    hsts = raw.get("security", {}).get("hsts", False)
    if type(hsts) is not bool:
        raise ConfigError("security.hsts must be true or false")

    sessions = raw.get("sessions", {})
    idle = sessions.get("idle_minutes", 30)
    longest = sessions.get("max_hours", 12)
    if type(idle) is not int or not 5 <= idle <= 240:
        raise ConfigError("sessions.idle_minutes must be an integer from 5 to 240")
    if type(longest) is not int or not 1 <= longest <= 24:
        raise ConfigError("sessions.max_hours must be an integer from 1 to 24")
    if idle > longest * 60:
        raise ConfigError("sessions.idle_minutes must not exceed sessions.max_hours")

    trusted = raw.get("proxy", {}).get("trusted", [])
    if not isinstance(trusted, list) or len(trusted) > 16 or not all(_address(a) for a in trusted):
        raise ConfigError("proxy.trusted must list up to 16 IP addresses (no networks or names)")
    if len(set(trusted)) != len(trusted):
        raise ConfigError("proxy.trusted lists an address twice")
    return Config(Path(directory), tuple(hosts), raw["publication_owner"], raw["publication_group"],
                  Path(data_dir), host, port, tuple(methods), hsts, idle, longest, hashes,
                  tuple(str(ipaddress.ip_address(a)) for a in trusted), public_origin,
                  _oidc(raw.get("oidc"), "oidc" in methods))


def _absolute(value, name):
    if not isinstance(value, str) or not value.startswith("/") or os.path.normpath(value) != value:
        raise ConfigError(f"oidc.{name} must be a normalised absolute path")
    return Path(value)


def _oidc(section, enabled):
    """The [oidc] section: required when "oidc" is a sign-in method, refused otherwise."""
    if section is None:
        if enabled:
            raise ConfigError("auth.methods holds \"oidc\", so the [oidc] section is required")
        return None
    if not enabled:
        raise ConfigError("[oidc] is set but auth.methods does not hold \"oidc\"")
    issuer = section.get("issuer")
    match = ISSUER.fullmatch(issuer) if isinstance(issuer, str) else None
    if not match or not valid_host_name(match.group(1)) or len(issuer) > 512:
        raise ConfigError("oidc.issuer must be the realm's https URL, e.g. https://sso.example.edu/realms/name, "
                          "without a trailing slash, query or fragment")
    values = {"issuer": issuer}
    for key in ("client_id", "required_role"):
        if key in section:
            if not isinstance(section[key], str) or not CLIENT_NAME.fullmatch(section[key]):
                raise ConfigError(f"oidc.{key} must be 1 to 64 letters, digits, dots, dashes or underscores")
            values[key] = section[key]
    if "client_secret_file" in section:
        values["client_secret_file"] = _absolute(section["client_secret_file"], "client_secret_file")
    if "ca_file" in section:
        values["ca_file"] = _absolute(section["ca_file"], "ca_file")
    if "recheck_minutes" in section:
        minutes = section["recheck_minutes"]
        if type(minutes) is not int or not 1 <= minutes <= 60:
            raise ConfigError("oidc.recheck_minutes must be an integer from 1 to 60")
        values["recheck_minutes"] = minutes
    return OidcConfig(**values)


PUBLIC_URL = re.compile(r"https://([a-z0-9.-]+)(?::([0-9]{1,5}))?/?")


def _public_origin(value, hosts):
    """The exact origin of the viewer as browsers see it: https, an allowed host, an optional port."""
    match = PUBLIC_URL.fullmatch(value) if isinstance(value, str) else None
    if not match or match.group(1) not in hosts:
        raise ConfigError("public_url must be https://<a host from allowed_hosts>[:port], without a path")
    port = match.group(2)
    if port is not None and (port.startswith("0") or not 1 <= int(port) <= 65535):
        raise ConfigError("public_url has an invalid port")
    if port == "443":
        port = None
    return "https://" + match.group(1) + (":" + port if port else "")


def _address(value):
    if not isinstance(value, str) or "/" in value:
        return False
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _inside(path, other):
    return path == other or path.startswith(other.rstrip("/") + "/")


def load(path=None):
    """Load and validate the configuration file. Raises ConfigError."""
    path = Path(path or os.environ.get("SAKURA_REPORTS_CONFIG") or DEFAULT_PATH)
    if not path.is_absolute():
        raise ConfigError("the configuration path must be absolute")
    return parse(_private_file(path))
