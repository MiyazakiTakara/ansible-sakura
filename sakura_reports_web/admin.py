"""``sakura-reports``: install and operate Sakura Reports beside Sakura Ansible (issue #41, stage 11).

Three kinds of command, each run by the account that owns what it changes:

    as root (sudo):
        sakura-reports install --controller-user USER --controller-root DIR --domain HOST [options]
        sakura-reports status | check
        sakura-reports start | stop | restart | logs [--lines N] [--since TIME]
        sakura-reports update [--revision REV] | rollback [--with-backup ID]
        sakura-reports backup [create | list | verify [ID]] | restore ID --confirm RESTORE
        sakura-reports disable | uninstall --confirm UNINSTALL [--purge] [--no-backup]
        sakura-reports email-link status|on|off
    as the service account (root is switched to it):
        sakura-reports user add|list|passwd|disable|enable|delete|audit ...
    as the controller account (root is switched to it):
        sakura-reports publication status | retry | rebuild [--apply --confirm REBUILD] ...

Layout:

    /etc/sakura-reports/             root:sakura-reports 0750
        config.toml                  root:sakura-reports 0640  (the viewer's configuration)
        install.json                 root 0644                 (what install was told)
        oidc-client-secret           sakura-reports 0400       (optional)
        backup.key                   root 0600                 (encrypts accounts and secrets in backups)
        nginx-sakura-reports.conf.example
    /opt/sakura-reports/             root 0755
        releases/<revision>-<time>/  a copy of the viewer and its six reporting modules, nothing else
        venvs/<lock hash>/           the virtual environment built from requirements.lock
        current, previous            links to releases, switched atomically
    /var/lib/sakura-reports/         sakura-reports 0700       (accounts database)
    /var/backups/sakura-reports/     root 0700                 (viewer backups, newest 10 kept)
    <publication dir>                controller:sakura-reports 2750 (written by the controller only)
    /etc/systemd/system/sakura-reports.service
    /usr/local/bin/sakura-reports

The service account can read the release, its configuration, its database and the
publication directory, and nothing of the controller: the unit hides /home, /root and the
controller's directories, and ``check`` proves the account cannot read them either.

This module uses the standard library only, so the first install can run before the
virtual environment exists. Backups need ``cryptography`` and run from that environment.
"""
import argparse
import base64
from contextlib import closing, contextmanager
import datetime as dt
import fcntl
import grp
import hashlib
import io
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.error
import urllib.request

PROG = "sakura-reports"
ACCOUNT = "sakura-reports"  # the service account and the group that reads publications
UNIT = "sakura-reports.service"
DEFAULT_PORT = 8470
DEFAULT_PUBLICATION = "/var/lib/sakura-reports-publication"
MODULES = ("sakura_report_format", "sakura_report_model", "sakura_report_publish", "sakura_report_registry",
           "sakura_report_rules", "sakura_reports_view")
KEEP_RELEASES = 3
KEEP_BACKUPS = 10
MARKER = "# Managed by sakura-reports (issue #41, stage 11). Changes are replaced by install and update."
DOMAIN = re.compile(r"(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")
USER_NAME = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
BACKUP_ID = re.compile(r"[0-9]{8}T[0-9]{6}-[a-f0-9]{8}")
RELEASE = re.compile(r"[a-f0-9]{12}-[0-9]{8}T[0-9]{6}")
# Rows that hold a live session or a token are never part of a backup.
TRANSIENT_TABLES = ("sessions", "oidc_sessions", "oidc_requests", "login_attempts", "login_throttle")
SAFE_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
SAFE_NAME = re.compile(r"/[A-Za-z0-9._/+-]{1,240}")


class Failure(Exception):
    """Exit 1 with this message."""


class DamagedDatabase(Failure):
    """The live accounts database cannot be copied: it is damaged or not a database."""


class Layout:
    """Every path the installation uses. Tests build one under a temporary prefix."""

    def __init__(self, prefix="/"):
        p = Path(prefix)
        self.etc = p / "etc/sakura-reports"
        self.opt = p / "opt/sakura-reports"
        self.data = p / "var/lib/sakura-reports"
        self.backups = p / "var/backups/sakura-reports"
        self.unit = p / "etc/systemd/system" / UNIT
        self.command = p / "usr/local/bin/sakura-reports"
        self.config = self.etc / "config.toml"
        self.install = self.etc / "install.json"
        self.secret = self.etc / "oidc-client-secret"
        self.key = self.etc / "backup.key"
        self.nginx = self.etc / "nginx-sakura-reports.conf.example"
        self.releases = self.opt / "releases"
        self.venvs = self.opt / "venvs"
        self.current = self.opt / "current"
        self.previous = self.opt / "previous"
        self.lock = p / "run/sakura-reports-admin.lock"


L = Layout()


# Small helpers ----------------------------------------------------------------------------------

def say(text=""):
    print(text, flush=True)


def require(ok, message):
    if not ok:
        raise Failure(message)


def run(cmd, *, user=None, check=True, capture=True, cwd="/", input=None, env=None, timeout=900):
    """Run a command with a minimal environment, optionally as another account (never through a shell)."""
    base = {"PATH": SAFE_PATH, "LANG": "C.UTF-8"}
    if user is not None:
        entry = pwd.getpwnam(user)
        base["HOME"] = entry.pw_dir
        cmd = ["runuser", "-u", user, "--", *cmd]
    base.update(env or {})
    result = subprocess.run(cmd, cwd=cwd, env=base, input=input, timeout=timeout,
                            stdout=subprocess.PIPE if capture else None,
                            stderr=subprocess.PIPE if capture else None)
    if check and result.returncode:
        detail = ((result.stderr or b"") + (result.stdout or b"")).decode("utf-8", "replace").strip().splitlines()[-3:] \
            if capture else []
        raise Failure(f"{Path(cmd[4] if cmd[0] == 'runuser' else cmd[0]).name} failed"
                      + (": " + " | ".join(detail) if detail else ""))
    return result


def systemctl(*args, check=True):
    return run(["systemctl", *args], check=check)


def write_file(path, data, mode, owner=0, group=0):
    """Atomically replace ``path`` with ``data`` (bytes or str), then set owner and mode."""
    path = Path(path)
    data = data.encode() if isinstance(data, str) else data
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chown(temp, owner, group)
        os.chmod(temp, mode)
        os.replace(temp, path)
    finally:
        if os.path.lexists(temp):
            os.unlink(temp)


def ensure_dir(path, mode, owner=0, group=0):
    path = Path(path)
    if not path.exists():
        path.mkdir(parents=False, mode=mode)
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode), f"{path} is not a directory")
    os.chown(path, owner, group)
    os.chmod(path, mode)


def link(target, name):
    """Point ``name`` at ``target`` atomically."""
    temp = name.parent / ("." + name.name + "." + secrets.token_hex(4))
    os.symlink(target, temp)
    os.replace(temp, name)


@contextmanager
def admin_lock():
    """One administrative operation at a time: install, update, rollback, backup, restore, disable, uninstall."""
    L.lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(L.lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure("another sakura-reports operation is running (install, update, rollback, backup, "
                          "restore, disable or uninstall); try again when it has finished") from None
        yield
    finally:
        os.close(fd)


class Snapshot:
    """A file's bytes, mode and owner (or its absence), to put back when an operation fails."""

    def __init__(self, path):
        self.path = Path(path)
        try:
            info = self.path.lstat()
            self.data = self.path.read_bytes() if stat.S_ISREG(info.st_mode) else None
            self.meta = (stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid)
            self.exists = True
        except FileNotFoundError:
            self.data, self.meta, self.exists = None, None, False

    def put_back(self):
        if self.exists and self.data is not None:
            mode, owner, group = self.meta
            write_file(self.path, self.data, mode, owner, group)
        elif not self.exists:
            self.path.unlink(missing_ok=True)


class Undo:
    """Steps to reverse, newest first, when an operation fails part-way."""

    def __init__(self):
        self.steps = []

    def add(self, description, action):
        self.steps.append((description, action))

    def run(self):
        failed = []
        for description, action in reversed(self.steps):
            try:
                action()
            except Exception as error:  # noqa: BLE001 - undo as much as possible, then report
                failed.append(f"{description} ({type(error).__name__}: {error})")
        self.steps = []
        return failed


def db_schema(path=None):
    """The accounts database's schema version, or None without a database."""
    path = Path(path or L.data / "accounts.sqlite3")
    if not path.exists():
        return None
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)) as db:
        row = db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    return int(row[0]) if row and str(row[0]).isdigit() else None


def release_schema(release):
    """The newest accounts schema a release supports (SCHEMA_VERSION in its accounts.py)."""
    text = (Path(release) / "sakura_reports_web" / "accounts.py").read_text()
    match = re.search(r"^SCHEMA_VERSION = ([0-9]+)$", text, re.M)
    require(match is not None, f"cannot tell which database schema {Path(release).name} supports")
    return int(match.group(1))


def gid(name):
    return grp.getgrnam(name).gr_gid


def uid(name):
    return pwd.getpwnam(name).pw_uid


def need_root():
    require(os.geteuid() == 0, "run this command as root, for example with sudo")


def now_stamp():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S")


# Settings ------------------------------------------------------------------------------------------

def valid_domain(value):
    value = (value or "").strip().lower()
    require(DOMAIN.fullmatch(value) is not None and not value.replace(".", "").isdigit(),
            "--domain must be the viewer's DNS name, for example reports.example.org (no scheme, path or port)")
    return value


def settings_from(args):
    controller = args.controller_user
    require(controller and USER_NAME.fullmatch(controller), "--controller-user must name the Sakura Ansible account")
    try:
        entry = pwd.getpwnam(controller)
    except KeyError:
        raise Failure("--controller-user names an account that does not exist") from None
    require(entry.pw_uid != 0 and controller != ACCOUNT, "--controller-user must be the regular Sakura Ansible account")
    root = Path(args.controller_root or "")
    require(root.is_absolute() and os.path.normpath(root) == str(root), "--controller-root must be an absolute path")
    require((root / "inventory.ini").is_file() and (root / "sakura-inventory.py").exists(),
            "--controller-root must be the Sakura Ansible working directory (install.sh's directory)")
    require(root.stat().st_uid == entry.pw_uid, "--controller-root must belong to --controller-user")
    source = Path(os.path.realpath(root / "sakura-inventory.py")).parent
    require((source / "sakura_reports_web").is_dir() and (source / ".git").exists(),
            "the controller's repository was not found next to sakura-inventory.py")
    publication = Path(args.publication_dir or DEFAULT_PUBLICATION)
    require(publication.is_absolute() and os.path.normpath(publication) == str(publication)
            and len(publication.parts) >= 3, "--publication-dir must be a normalised absolute path")
    home = Path(entry.pw_dir)
    for path in (home, root, source, publication):
        # systemd's InaccessiblePaths= is a space-separated list: plain paths only.
        require(SAFE_NAME.fullmatch(str(path)) is not None, f"unsupported characters in path {path}")
    for private in (home, root, source):
        require(publication != private and private not in publication.parents and publication not in private.parents,
                "--publication-dir must be outside the controller's home, working directory and repository")
    port = int(args.port)
    require(1024 <= port <= 65535, "--port must be 1024 to 65535")
    methods = sorted(set(m.strip() for m in args.auth.split(",") if m.strip()))
    require(methods and set(methods) <= {"local", "oidc"}, "--auth is local, oidc or local,oidc")
    oidc = None
    if "oidc" in methods:
        require(args.oidc_issuer and args.oidc_issuer.startswith("https://"), "--oidc-issuer (https://...) is required")
        oidc = {"issuer": args.oidc_issuer, "client_id": args.oidc_client_id, "required_role": args.oidc_role}
    return {"version": 1, "controller_user": controller, "controller_root": str(root), "source": str(source),
            "publication_dir": str(publication), "domain": valid_domain(args.domain), "port": port,
            "auth": methods, "oidc": oidc, "email_link": bool(args.email_link)}


def load_settings():
    try:
        value = json.loads(L.install.read_text())
    except FileNotFoundError:
        raise Failure("Sakura Reports is not installed. Run 'sakura-reports install' first.") from None
    except (OSError, ValueError):
        raise Failure(f"{L.install} is unreadable") from None
    require(isinstance(value, dict) and value.get("version") == 1, f"{L.install} has an unknown format")
    return value


# Rendering -------------------------------------------------------------------------------------------

def toml_string(value):
    return json.dumps(str(value))  # a JSON string of printable text is a valid TOML basic string


def render_config(s):
    lines = [MARKER.replace("Changes are replaced by install and update.", "Install writes this file once; edit it freely."),
             f"publication_dir = {toml_string(s['publication_dir'])}",
             f"publication_owner = {toml_string(s['controller_user'])}",
             f"publication_group = {toml_string(ACCOUNT)}",
             f"data_dir = {toml_string(L.data)}",
             f"allowed_hosts = [{toml_string(s['domain'])}]",
             f"public_url = {toml_string('https://' + s['domain'])}",
             "", "[listen]", 'host = "127.0.0.1"', f"port = {int(s['port'])}",
             "", "[auth]", "methods = [" + ", ".join(toml_string(m) for m in s["auth"]) + "]",
             "max_concurrent_hashes = 2",
             "", "[sessions]", "idle_minutes = 30", "max_hours = 12",
             "", "[proxy]", 'trusted = ["127.0.0.1"]',
             "", "[security]", "hsts = true"]
    if s.get("oidc"):
        o = s["oidc"]
        lines += ["", "[oidc]", f"issuer = {toml_string(o['issuer'])}", f"client_id = {toml_string(o['client_id'])}",
                  f"client_secret_file = {toml_string(L.secret)}", f"required_role = {toml_string(o['required_role'])}",
                  "recheck_minutes = 5"]
    return "\n".join(lines) + "\n"


def render_unit(s):
    """The service, sandboxed. Nothing in it starts, stops or waits for a Sakura Ansible unit."""
    controller_home = pwd.getpwnam(s["controller_user"]).pw_dir
    hidden = []
    for path in (controller_home, s["controller_root"], s["source"], str(L.backups), str(L.key)):
        if path not in hidden:
            hidden.append(path)
    network = ([] if "oidc" in s["auth"] else
               ["# Local sign-in only: no outbound connections at all.", "IPAddressDeny=any", "IPAddressAllow=localhost"])
    lines = [
        MARKER,
        "[Unit]",
        "Description=Sakura Reports read-only report viewer",
        "Documentation=file:///opt/sakura-reports/current/sakura_reports_web/README.md",
        "After=network.target",
        "",
        "[Service]",
        "Type=exec",
        f"User={ACCOUNT}",
        f"Group={ACCOUNT}",
        "UMask=0077",
        "WorkingDirectory=/",
        f"Environment=PYTHONPATH={L.current} PYTHONDONTWRITEBYTECODE=1 PYTHONSAFEPATH=1",
        f"ExecStart={L.current}/venv/bin/python -s -m sakura_reports_web --config {L.config}",
        "Restart=on-failure",
        "RestartSec=5s",
        "# Exit status 2 is a refusal to start (configuration, storage): no restart loop.",
        "RestartPreventExitStatus=2",
        "TimeoutStopSec=20s",
        "MemoryMax=768M",
        "TasksMax=128",
        "NoNewPrivileges=yes",
        "CapabilityBoundingSet=",
        "AmbientCapabilities=",
        "ProtectSystem=strict",
        "ProtectHome=yes",
        f"ReadWritePaths={L.data}",
        "InaccessiblePaths=" + " ".join("-" + p for p in hidden),
        "PrivateTmp=yes",
        "PrivateDevices=yes",
        "DevicePolicy=closed",
        "ProtectKernelTunables=yes",
        "ProtectKernelModules=yes",
        "ProtectKernelLogs=yes",
        "ProtectControlGroups=yes",
        "ProtectClock=yes",
        "ProtectHostname=yes",
        "ProtectProc=invisible",
        "ProcSubset=pid",
        "KeyringMode=private",
        "RestrictNamespaces=yes",
        "RestrictRealtime=yes",
        "RestrictSUIDSGID=yes",
        "LockPersonality=yes",
        "MemoryDenyWriteExecute=yes",
        "RemoveIPC=yes",
        "SystemCallArchitectures=native",
        "SystemCallFilter=@system-service",
        "SystemCallFilter=~@privileged @resources",
        "RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX",
        *network,
        "",
        "[Install]",
        "WantedBy=multi-user.target",
    ]
    return "\n".join(lines) + "\n"


def render_command():
    """/usr/local/bin/sakura-reports: the installed release's admin module, with a clean environment."""
    return f"""#!/bin/sh
{MARKER}
cd / || exit 2
exec /usr/bin/env -i PATH={SAFE_PATH} LANG=C.UTF-8 TERM="${{TERM:-dumb}}" \\
    PYTHONPATH={L.current} PYTHONDONTWRITEBYTECODE=1 PYTHONSAFEPATH=1 \\
    {L.current}/venv/bin/python -s -m sakura_reports_web.admin "$@"
"""


def render_nginx(s):
    domain, port = s["domain"], int(s["port"])
    return f"""# Example HTTPS reverse proxy for Sakura Reports. Not enabled by install: review, set the
# certificate paths, copy to /etc/nginx/sites-available/ and enable it yourself.
# The viewer listens on 127.0.0.1:{port} only and trusts X-Forwarded-For from 127.0.0.1.
server {{
    listen 80;
    listen [::]:80;
    server_name {domain};
    return 301 https://{domain}$request_uri;
}}

server {{
    listen 443 ssl;
    listen [::]:443 ssl;
    # HTTP/2 is optional: "http2 on;" from nginx 1.25.1, "listen 443 ssl http2;" before.
    server_name {domain};

    ssl_certificate     /etc/ssl/certs/{domain}.crt;      # set to your certificate
    ssl_certificate_key /etc/ssl/private/{domain}.key;    # and its key
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_tickets off;
    server_tokens off;
    client_max_body_size 16k;     # sign-in forms only

    location / {{
        proxy_pass http://127.0.0.1:{port};
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        # Replace, never append: the viewer takes the last untrusted hop.
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header Connection "";
        proxy_read_timeout 60s;
        proxy_buffering on;
    }}

    # Pages nginx itself produces (502 while the viewer restarts) get the same strict headers.
    error_page 502 503 504 /sakura-unavailable.html;
    location = /sakura-unavailable.html {{
        internal;
        default_type text/plain;
        add_header Content-Security-Policy "default-src 'none'; frame-ancestors 'none'" always;
        add_header X-Content-Type-Options nosniff always;
        add_header X-Frame-Options DENY always;
        add_header Referrer-Policy no-referrer always;
        add_header Cache-Control no-store always;
        return 503 "Sakura Reports is not available. Try again in a minute.";
    }}
}}
"""


# Releases ---------------------------------------------------------------------------------------------

def source_owner(source):
    owner = pwd.getpwuid(Path(source).stat().st_uid).pw_name
    require(owner != "root" or os.geteuid() == 0, "unexpected repository owner")
    return owner


def resolve_revision(source, revision="HEAD"):
    owner = source_owner(source)
    require(re.fullmatch(r"[A-Za-z0-9._/^~-]{1,100}", revision) is not None, "invalid --revision")
    status = run(["git", "-C", str(source), "status", "--porcelain", "--untracked-files=no"], user=owner).stdout
    require(not status.strip(), "the repository has uncommitted changes; commit or discard them first")
    value = run(["git", "-C", str(source), "rev-parse", "--verify", revision + "^{commit}"], user=owner).stdout
    value = value.decode().strip()
    require(re.fullmatch(r"[a-f0-9]{40}", value) is not None, "unknown revision")
    return value


def release_revision(path):
    try:
        return (Path(path) / "REVISION").read_text().strip()
    except OSError:
        return None


def export_release(source, revision):
    """Copy the viewer package and its six modules at ``revision`` into a new release. Nothing else."""
    owner = source_owner(source)
    paths = ["sakura_reports_web"] + [m + ".py" for m in MODULES]
    archive = run(["git", "-C", str(source), "archive", "--format=tar", revision, "--", *paths], user=owner,
                  timeout=300).stdout
    name = revision[:12] + "-" + now_stamp()
    target = L.releases / name
    require(not target.exists(), "a release with this name exists; try again in a second")
    staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=L.releases))
    try:
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            members = tar.getmembers()
            for member in members:
                top = member.name.split("/")[0]
                require(top in paths and (member.isfile() or member.isdir()), "unexpected file in the export")
            tar.extractall(staging, filter="data")
        for module in MODULES:
            require((staging / (module + ".py")).is_file(), "the export is incomplete")
        (staging / "REVISION").write_text(revision + "\n")
        for path in [staging, *staging.rglob("*")]:
            os.chown(path, 0, 0, follow_symlinks=False)
            os.chmod(path, 0o755 if path.is_dir() else 0o644)
        os.rename(staging, target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return target


def build_venv(release):
    """The environment for this release's lock, shared by releases with the same lock."""
    lock = release / "sakura_reports_web" / "requirements.lock"
    digest = _lock_digest(release)
    venv = L.venvs / digest
    if not (venv / ".complete").is_file():
        shutil.rmtree(venv, ignore_errors=True)
        staging = L.venvs / (".building-" + digest)
        shutil.rmtree(staging, ignore_errors=True)
        python = shutil.which("python3", path=SAFE_PATH)
        require(python is not None, "python3 is missing")
        version = run([python, "-c", "import sys; print(sys.version_info >= (3, 12))"]).stdout.decode().strip()
        require(version == "True", "Sakura Reports needs Python 3.12 or newer")
        say("Building the virtual environment from the hash-pinned lock (needs access to PyPI)...")
        run([python, "-m", "venv", str(staging)])
        run([str(staging / "bin/python"), "-m", "pip", "install", "--quiet", "--no-cache-dir", "--require-hashes",
             "--no-deps", "-r", str(lock)], timeout=1800)
        run([str(staging / "bin/python"), "-m", "pip", "check"])
        # The environment is built in place, so its scripts name the staging path; only the
        # interpreter (``bin/python``) is used, and it does not depend on that path.
        (staging / ".complete").write_text("built from requirements.lock " + digest + "\n")
        os.rename(staging, venv)
    link(Path("..") / ".." / "venvs" / digest, release / "venv")
    run([str(release / "venv/bin/python"), "-m", "compileall", "-q", str(release)], env={"PYTHONPATH": str(release)})
    for path in [release, *release.rglob("*")]:
        if not path.is_symlink():
            os.chown(path, 0, 0)
            os.chmod(path, 0o755 if path.is_dir() else 0o644)
    return venv


def check_release(release, config=None):
    """The release, as the service account, with the live (or the given) configuration: ``--check``."""
    result = run([str(release / "venv/bin/python"), "-s", "-m", "sakura_reports_web", "--config", str(config or L.config),
                  "--check"], user=ACCOUNT, check=False,
                 env={"PYTHONPATH": str(release), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONSAFEPATH": "1"})
    out = (result.stdout + result.stderr).decode("utf-8", "replace").strip().splitlines()
    return result.returncode == 0, (out[-1] if out else "no output")


def prune_releases():
    keep = {Path(os.readlink(x)).name for x in (L.current, L.previous) if x.is_symlink()}
    releases = sorted((p for p in L.releases.iterdir() if RELEASE.fullmatch(p.name)), key=lambda p: p.name[13:])
    for path in releases[:-KEEP_RELEASES]:
        if path.name not in keep:
            shutil.rmtree(path)
    used = set()
    for path in L.releases.iterdir():
        if (path / "venv").is_symlink():
            used.add(Path(os.readlink(path / "venv")).name)
    for path in L.venvs.iterdir():
        if path.name not in used and not path.name.startswith("."):
            shutil.rmtree(path)


# Health -----------------------------------------------------------------------------------------------

def configured_endpoint():
    """(host header, port) from the live configuration."""
    with open(L.config, "rb") as stream:
        config = tomllib.load(stream)
    return config["allowed_hosts"][0], int(config.get("listen", {}).get("port", DEFAULT_PORT))


def healthy(timeout=30):
    """The service is active and /healthz answers ``ok`` on loopback, within ``timeout`` seconds."""
    host, port = configured_endpoint()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = systemctl("show", UNIT, "-p", "ActiveState", "--value", check=False).stdout.decode().strip()
        if state in ("failed",):
            return False
        try:
            request = urllib.request.Request(f"http://127.0.0.1:{port}/healthz", headers={"Host": host})
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(request, timeout=3) as response:
                if response.status == 200 and response.read(16) == b"ok" and state == "active":
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.5)
    return False


def listening_addresses(port):
    out = run(["ss", "-Htln", f"sport = :{port}"], check=False).stdout.decode()
    return sorted({line.split()[3].rsplit(":", 1)[0].strip("[]") for line in out.splitlines() if line.split()})


# Install ----------------------------------------------------------------------------------------------

def ensure_accounts(settings, undo=None):
    try:
        group = grp.getgrnam(ACCOUNT)
    except KeyError:
        run(["groupadd", "--system", ACCOUNT])
        if undo:
            undo.add("remove the group " + ACCOUNT, lambda: run(["groupdel", ACCOUNT]))
        group = grp.getgrnam(ACCOUNT)
    try:
        user = pwd.getpwnam(ACCOUNT)
    except KeyError:
        run(["useradd", "--system", "--gid", ACCOUNT, "--home-dir", str(L.data), "--no-create-home",
             "--shell", "/usr/sbin/nologin", "--comment", "Sakura Reports viewer", ACCOUNT])
        if undo:
            undo.add("remove the account " + ACCOUNT, lambda: run(["userdel", ACCOUNT]))
        user = pwd.getpwnam(ACCOUNT)
    require(user.pw_uid != 0 and user.pw_gid == group.gr_gid, f"the account {ACCOUNT} exists with another primary group")
    require(user.pw_shell.endswith("nologin") or user.pw_shell.endswith("false"),
            f"the account {ACCOUNT} exists and can log in; refusing to use it")
    controller = settings["controller_user"]
    extra = {g.gr_name for g in grp.getgrall() if ACCOUNT in g.gr_mem}
    require(not extra - {ACCOUNT}, f"the account {ACCOUNT} belongs to other groups: " + ", ".join(sorted(extra)))
    require(pwd.getpwnam(controller).pw_gid != group.gr_gid, "the controller's primary group must not be " + ACCOUNT)


def ensure_publication_dir(settings, undo=None):
    path = Path(settings["publication_dir"])
    for parent in reversed(path.parents):
        info = parent.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
                f"{parent} must be a root-owned directory that others cannot write")
    if not path.exists():
        path.mkdir(mode=0o750)
        if undo:
            undo.add("remove " + str(path), path.rmdir)
    elif undo:
        old = path.lstat()
        undo.add("restore the owner and mode of " + str(path),
                 lambda: (os.chown(path, old.st_uid, old.st_gid), os.chmod(path, stat.S_IMODE(old.st_mode))))
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode), f"{path} is not a directory")
    os.chown(path, uid(settings["controller_user"]), gid(ACCOUNT))
    os.chmod(path, 0o2750)


def controller_command(settings, *args, check=True, capture=True):
    """Run 'sakura <args>' as the controller account in its working directory."""
    root = settings["controller_root"]
    return run(["python3", "-s", str(Path(root) / "sakura-inventory.py"), *args], user=settings["controller_user"],
               cwd=root, check=check, capture=capture)


def publication_state(settings):
    """(publication directory or None, e-mail link origin or None) as the controller has them."""
    base = Path(settings["controller_root"]) / ".sakura-automation"
    values = []
    for name, key in (("publish.json", "directory"), ("report-link.json", "base_url")):
        try:
            values.append(json.loads((base / name).read_text()).get(key))
        except FileNotFoundError:
            values.append(None)
        except (OSError, ValueError, AttributeError):
            raise Failure(f"{base / name} is unreadable; fix it as the controller account first") from None
    return tuple(values)


def enable_publication(settings, undo=None):
    """Turn on publication (and the e-mail link with --email-link), as the controller account."""
    directory, origin = publication_state(settings)
    require(directory in (None, settings["publication_dir"]),
            f"publication is already configured for {directory}; use --publication-dir {directory}")
    if directory is None:
        controller_command(settings, "publication", "enable", settings["publication_dir"])
        if undo:
            undo.add("turn publication off again", lambda: controller_command(settings, "publication", "disable"))
        say(f"Publication enabled for the controller: {settings['publication_dir']}")
    wanted = "https://" + settings["domain"]
    if settings["email_link"] and origin != wanted:
        controller_command(settings, "publication", "link", "on", wanted)
        if undo:
            undo.add("put the e-mail link back", lambda: controller_command(
                settings, "publication", "link", *(("on", origin) if origin else ("off",))))
        say("E-mail link enabled: " + wanted + "/reports/<report ID>")


def disable_publication(settings):
    """Stop publication and the e-mail link, as the controller account. Reports and other settings stay."""
    directory, origin = publication_state(settings)
    if origin is not None:
        controller_command(settings, "publication", "link", "off")
    if directory is not None:
        controller_command(settings, "publication", "disable")
    say("Publication and the e-mail link are off for the controller; reports are still saved and e-mail is "
        "sent without the link. Published files and every other controller setting were kept.")


def init_accounts_db(release):
    code = ("import sys; from sakura_reports_web import accounts; "
            "accounts.AccountStore.open(sys.argv[1], create=True).close()")
    run([str(release / "venv/bin/python"), "-s", "-c", code, str(L.data)], user=ACCOUNT,
        env={"PYTHONPATH": str(release), "PYTHONDONTWRITEBYTECODE": "1"})


def install(args):
    """Install or repair. A failure undoes every change this run made; publication and the e-mail
    link are turned on only after the service answered its health check."""
    need_root()
    require(shutil.which("systemctl", path=SAFE_PATH) and Path("/run/systemd/system").is_dir(),
            "systemd is required")
    settings = settings_from(args)
    existing = None
    if L.install.exists():
        existing = load_settings()
        same = {k: existing.get(k) for k in settings if k != "email_link"} == \
               {k: settings[k] for k in settings if k != "email_link"}
        require(same, "Sakura Reports is installed with other settings; see 'sakura-reports status'. "
                      "Change config.toml, or uninstall first.")
    undo = Undo()
    was_active = systemctl("is-active", UNIT, check=False).returncode == 0
    try:
        _install(args, settings, existing, undo, was_active)
    except BaseException as error:
        say("Install failed; undoing its changes.")
        failed = undo.run()
        if failed:
            say("Could not undo: " + "; ".join(failed))
        if isinstance(error, Failure):
            raise Failure(f"install failed and was undone: {error}") from None
        raise
    return 0


def _install(args, settings, existing, undo, was_active):
    ensure_accounts(settings, undo)
    for path, mode, owner, group in ((L.etc, 0o750, 0, gid(ACCOUNT)), (L.opt, 0o755, 0, 0), (L.releases, 0o755, 0, 0),
                                     (L.venvs, 0o755, 0, 0), (L.backups, 0o700, 0, 0),
                                     (L.data, 0o700, uid(ACCOUNT), gid(ACCOUNT))):
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            undo.add("remove " + str(path), lambda path=path: shutil.rmtree(path, ignore_errors=True))
        ensure_dir(path, mode, owner, group)
    ensure_publication_dir(settings, undo)
    # Undone in reverse: the files below are put back first, then the service runs as before.
    undo.add("restore the service state", lambda: _service_back(was_active))
    files = [Snapshot(x) for x in (L.key, L.secret, L.config, L.nginx, L.command, L.unit, L.install)]
    for snapshot in files:
        undo.add("put back " + str(snapshot.path), snapshot.put_back)
    if not L.key.exists():
        write_file(L.key, base64.urlsafe_b64encode(os.urandom(32)) + b"\n", 0o600)
    if "oidc" in settings["auth"]:
        if args.oidc_secret_file:
            secret = Path(args.oidc_secret_file).read_bytes().strip()
            require(secret and len(secret) < 4096 and b"\n" not in secret, "the OIDC secret file must hold one line")
            write_file(L.secret, secret + b"\n", 0o400, uid(ACCOUNT), gid(ACCOUNT))
        require(L.secret.exists(), "--oidc-secret-file is required for the first install with oidc")
    if not L.config.exists():
        write_file(L.config, render_config(settings), 0o640, 0, gid(ACCOUNT))
        say(f"Configuration written: {L.config}")
    else:
        say(f"Configuration kept: {L.config}")
    write_file(L.nginx, render_nginx(settings), 0o644)
    if L.current.is_symlink():
        release = L.current.resolve()
        say("Release kept: " + release.name + " (use 'sakura-reports update' for new code)")
    else:
        revision = resolve_revision(settings["source"])
        release = export_release(settings["source"], revision)
        undo.add("remove the release " + release.name, lambda: shutil.rmtree(release, ignore_errors=True))
        venv_existed = (L.venvs / _lock_digest(release)).exists()
        venv = build_venv(release)
        if not venv_existed:
            undo.add("remove the new virtual environment", lambda: shutil.rmtree(venv, ignore_errors=True))
        link(Path("releases") / release.name, L.current)
        undo.add("remove the current link", lambda: L.current.unlink(missing_ok=True))
        say("Release installed: " + release.name)
    init_accounts_db(release)
    ok, detail = check_release(release)
    require(ok, "the viewer cannot start with this configuration: " + detail)
    write_file(L.command, render_command(), 0o755)
    unit_changed = not L.unit.exists() or L.unit.read_text() != render_unit(settings)
    write_file(L.unit, render_unit(settings), 0o644)
    record = dict(settings)
    record["installed"] = (existing or {}).get("installed") or dt.datetime.now(dt.timezone.utc).isoformat(
        timespec="seconds")
    if existing is not None:
        record["email_link"] = bool(existing.get("email_link")) or settings["email_link"]
    systemctl("daemon-reload")
    systemctl("enable", UNIT)
    if unit_changed or not was_active:
        systemctl("restart", UNIT)
    require(healthy(), "the service did not become healthy; see 'sakura-reports logs'")
    # Only a verified installation turns publication and the e-mail link on.
    enable_publication(record, undo)
    write_file(L.install, json.dumps(record, indent=1, sort_keys=True) + "\n", 0o644)
    undo.steps = []
    say(f"Sakura Reports is running on 127.0.0.1:{settings['port']} for https://{settings['domain']}.")
    say(f"Next: add a sign-in account (sudo {PROG} user add NAME) and put an HTTPS proxy in front "
        f"(example: {L.nginx}).")


def _service_back(was_active):
    """After a failed install: the unit files are back; run the old service again, or nothing."""
    systemctl("daemon-reload", check=False)
    if was_active and L.unit.exists():
        systemctl("restart", UNIT, check=False)
    else:
        systemctl("disable", "--now", UNIT, check=False)
        systemctl("reset-failed", UNIT, check=False)


def _lock_digest(release):
    return hashlib.sha256((release / "sakura_reports_web" / "requirements.lock").read_bytes()).hexdigest()[:16]


# Status and check -------------------------------------------------------------------------------------

def unit_state():
    out = systemctl("show", UNIT, "-p", "ActiveState", "-p", "UnitFileState", "-p", "SubState", check=False)
    return dict(line.split("=", 1) for line in out.stdout.decode().splitlines() if "=" in line)


def status(args):
    settings = load_settings()
    current = L.current.resolve() if L.current.is_symlink() else None
    previous = L.previous.resolve() if L.previous.is_symlink() else None
    state = unit_state()
    say(f"Viewer: https://{settings['domain']} -> 127.0.0.1:{settings['port']}")
    say(f"Service: {state.get('ActiveState', 'unknown')} ({state.get('SubState', '?')}), "
        f"{state.get('UnitFileState', 'unknown')} at boot")
    say("Release: " + (f"{current.name} (revision {release_revision(current)})" if current else "none"))
    say("Previous release: " + (previous.name if previous else "none"))
    say("Controller: " + settings["controller_user"] + " in " + settings["controller_root"])
    say("Publication directory: " + settings["publication_dir"])
    say("Sign-in: " + ", ".join(settings["auth"]))
    if os.geteuid() == 0:
        backups = backup_ids()
        say(f"Backups: {len(backups)}" + (f", newest {backups[0]}" if backups else ""))
        say("Health: " + ("ok" if state.get("ActiveState") == "active" and healthy(timeout=5) else "not answering"))
    return 0


def check(args):
    need_root()
    settings = load_settings()
    failures = []

    def item(ok, text):
        say(("PASS " if ok else "FAIL ") + text)
        if not ok:
            failures.append(text)

    release = L.current.resolve() if L.current.is_symlink() else None
    item(release is not None and release.parent == L.releases, "current release is installed")
    item(L.unit.is_file() and L.unit.read_text() == render_unit(settings), "systemd unit is the managed one")
    item(L.command.is_file() and L.command.read_text() == render_command(), "command is the managed one")
    user = pwd.getpwnam(ACCOUNT)
    item(user.pw_shell.endswith(("nologin", "false")) and user.pw_uid != 0, "service account cannot log in")
    for path, mode, owner, group in ((L.etc, 0o750, 0, ACCOUNT), (L.config, 0o640, 0, ACCOUNT),
                                     (L.data, 0o700, ACCOUNT, ACCOUNT), (L.key, 0o600, 0, "root"),
                                     (L.backups, 0o700, 0, "root"),
                                     (Path(settings["publication_dir"]), 0o2750, settings["controller_user"], ACCOUNT)):
        try:
            info = path.lstat()
            ok = (stat.S_IMODE(info.st_mode) == mode and info.st_uid == (owner if isinstance(owner, int) else uid(owner))
                  and info.st_gid == gid(group))
        except (OSError, KeyError):
            ok = False
        item(ok, f"{path} has owner, group and mode {oct(mode)[2:]}")
    if release is not None:
        ok, detail = check_release(release)
        item(ok, "viewer starts with this configuration (" + detail + ")")
    controller_home = pwd.getpwnam(settings["controller_user"]).pw_dir
    private = [controller_home, settings["controller_root"], settings["source"],
               str(Path(settings["controller_root"]) / ".sakura-automation"),
               str(Path(controller_home) / ".ssh"), str(Path(controller_home) / ".config/sakura-inventory"),
               str(L.key), str(L.backups)]
    for path in private:
        if os.path.lexists(path):
            readable = run(["test", "-r", path], user=ACCOUNT, check=False).returncode == 0
            item(not readable, f"service account cannot read {path}")
    item(run(["test", "-w", settings["publication_dir"]], user=ACCOUNT, check=False).returncode != 0,
         "service account cannot write the publication directory")
    try:
        directory, origin = publication_state(settings)
        wanted = "https://" + settings["domain"]
        item(directory == settings["publication_dir"], "the controller publishes into " + settings["publication_dir"])
        item(origin == wanted if settings.get("email_link") else origin in (None, wanted),
             "the e-mail link is " + ("on for " + wanted if settings.get("email_link") else "off or " + wanted))
    except Failure as error:
        item(False, str(error))
    state = unit_state()
    item(state.get("ActiveState") == "active", "service is active")
    item(healthy(timeout=10), "health endpoint answers on loopback")
    addresses = listening_addresses(settings["port"])
    item(bool(addresses) and all(ipaddress.ip_address(a).is_loopback for a in addresses),
         "listens on loopback only (" + (", ".join(addresses) or "not listening") + ")")
    say("All checks passed." if not failures else f"{len(failures)} check(s) failed.")
    return int(bool(failures))


# Service control ---------------------------------------------------------------------------------------

def start(args):
    need_root()
    settings = load_settings()
    systemctl("enable", "--now", UNIT)
    require(healthy(), "the service did not become healthy; see 'sakura-reports logs'")
    # After 'disable', publication and the e-mail link come back as install.json has them.
    enable_publication(settings)
    say("Started; enabled at boot.")
    return 0


def email_link(args):
    """The "View full report" link in e-mail, on or off, recorded in install.json so that 'start'
    and 'install' keep the choice. Publication itself is not changed by 'off'."""
    need_root()
    settings = load_settings()
    wanted = "https://" + settings["domain"]
    directory, origin = publication_state(settings)
    if args.action == "status":
        say(f"E-mail link: {'on' if settings.get('email_link') else 'off'} in install.json; the controller "
            f"{'adds ' + origin + '/reports/<report ID>' if origin else 'adds no link'}; publication "
            f"{'on for ' + directory if directory else 'off'}.")
        return 0 if bool(settings.get("email_link")) == (origin == wanted) else 1
    record = {**settings, "email_link": args.action == "on"}
    if args.action == "on":
        require(healthy(), "the viewer is not healthy, so a link would lead nowhere; see 'sakura-reports status'")
        enable_publication(record)
    elif origin is not None:
        controller_command(settings, "publication", "link", "off")
    write_file(L.install, json.dumps(record, indent=1, sort_keys=True) + "\n", 0o644)
    say("E-mail link " + ("on: " + wanted + "/reports/<report ID>" if args.action == "on" else
                          "off. Messages are sent exactly as before, without the link; publication is unchanged.")
        + " Recorded in install.json.")
    return 0


def stop(args):
    need_root()
    systemctl("stop", UNIT)
    say("Stopped (still enabled at boot; 'sakura-reports disable' keeps it off). Sakura Ansible is unaffected.")
    return 0


def restart(args):
    need_root()
    systemctl("restart", UNIT)
    require(healthy(), "the service did not become healthy; see 'sakura-reports logs'")
    say("Restarted.")
    return 0


def disable(args):
    """Stop the viewer, keep it off at boot, and turn publication and the e-mail link off.

    'stop' only stops the service. 'start' or 'install' turns everything on again.
    """
    need_root()
    settings = load_settings()
    systemctl("disable", "--now", UNIT)
    say("Disabled and stopped. Configuration, accounts and backups are kept.")
    disable_publication(settings)
    return 0


def logs(args):
    need_root()
    cmd = ["journalctl", "-u", UNIT, "--no-pager", "-n", str(args.lines)]
    if args.since:
        require(re.fullmatch(r"[0-9A-Za-z :+-]{1,40}", args.since) is not None, "invalid --since")
        cmd += ["--since", args.since]
    return run(cmd, check=False, capture=False).returncode


# Update and rollback -------------------------------------------------------------------------------------

def switch(release, settings):
    link(Path("releases") / release.name, L.current)
    write_file(L.unit, render_unit(settings), 0o644)
    write_file(L.command, render_command(), 0o755)
    systemctl("daemon-reload")
    systemctl("restart", UNIT, check=False)
    return healthy()


def _try_switch(release, settings):
    """switch(), with any exception (a failed write, systemctl, an interruption) as a failed switch."""
    try:
        return switch(release, settings), None
    except BaseException as error:  # noqa: BLE001 - every failure leads to a rollback
        return False, error


def _put_back(release, settings, schema_before, backup_id):
    """Return to ``release``. If the failed release changed the database schema, the database
    is restored first from ``backup_id``, made just before, so the old code can open it."""
    schema_now = db_schema()
    if schema_now != schema_before and backup_id:
        say(f"The accounts database changed schema ({schema_before} to {schema_now}); "
            f"restoring it from backup {backup_id}.")
        systemctl("stop", UNIT, check=False)
        _install_database(_staged_database(backup_id))
    ok, error = _try_switch(release, settings)
    return ok, error


def update(args):
    need_root()
    settings = load_settings()
    require(L.current.is_symlink(), "no current release")
    current = L.current.resolve()
    revision = resolve_revision(settings["source"], args.revision)
    if revision == release_revision(current) and not args.force:
        say(f"Already at {revision[:12]}. Nothing changed.")
        return 0
    schema_before = db_schema()
    backup = create_backup(reason="before update")
    say("Verified pre-update backup: " + backup)
    release = export_release(settings["source"], revision)
    try:
        build_venv(release)
        ok, detail = check_release(release)
        require(ok, "the new release cannot start with this configuration: " + detail)
    except BaseException:
        shutil.rmtree(release, ignore_errors=True)
        # The check opens the accounts database and may already have upgraded its schema.
        if db_schema() != schema_before:
            ok, _ = _put_back(current, settings, schema_before, backup)
            say(f"The accounts database was put back to schema {schema_before}"
                + ("" if ok else "; the service is not healthy, see 'sakura-reports logs'") + ".")
        raise
    old_previous = os.readlink(L.previous) if L.previous.is_symlink() else None
    link(Path("releases") / current.name, L.previous)
    ok, error = _try_switch(release, settings)
    if ok:
        prune_releases()
        say(f"Updated to {revision[:12]} ({release.name}). Previous release kept for 'sakura-reports rollback'.")
        return 0
    reason = f"{type(error).__name__}: {error}" if error else "it did not become healthy"
    say(f"The new release failed ({reason}); rolling back to {current.name}.")
    healthy_again, again = _put_back(current, settings, schema_before, backup)
    if old_previous:
        link(Path(old_previous), L.previous)
    else:
        L.previous.unlink(missing_ok=True)
    require(healthy_again, "rollback did not become healthy either"
            + (f" ({type(again).__name__}: {again})" if again else "") + f"; see 'sakura-reports logs'. "
            f"Backup {backup} holds the state before the update.")
    raise Failure(f"update failed ({reason}); rolled back to {current.name}. "
                  "The failed release is kept for inspection.")


def rollback(args):
    need_root()
    settings = load_settings()
    require(L.previous.is_symlink() and L.previous.resolve().is_dir(), "no previous release to roll back to")
    current, previous = L.current.resolve(), L.previous.resolve()
    schema_now, supported = db_schema(), release_schema(previous)
    restore_from = None
    if schema_now is not None and schema_now > supported:
        candidates = [i for i in backup_ids() if (_manifest(i).get("db_schema") or 0) <= supported]
        require(args.with_backup is not None,
                f"the accounts database has schema {schema_now}; {previous.name} supports up to {supported}. "
                "Roll back together with a backup made before the update; account changes since then are lost: "
                f"sakura-reports rollback --with-backup {candidates[0] if candidates else 'ID'}")
        manifest = verify_backup(args.with_backup)
        require((manifest.get("db_schema") or 0) <= supported,
                f"backup {args.with_backup} has schema {manifest.get('db_schema')}; {previous.name} supports {supported}")
        restore_from = manifest["id"]
    if restore_from:
        safety = create_backup(reason="before rollback")
        say("Current state saved first: " + safety)
        systemctl("stop", UNIT, check=False)
        _install_database(_staged_database(restore_from))
    ok, error = _try_switch(previous, settings)
    if ok:
        link(Path("releases") / current.name, L.previous)
        say(f"Rolled back to {previous.name}"
            + (f" with the accounts of backup {restore_from}" if restore_from else "")
            + f". 'sakura-reports rollback' again returns to {current.name}.")
        return 0
    back, _ = _put_back(current, settings, db_schema(), None) if not restore_from else \
        _put_back(current, settings, schema_now, safety)
    raise Failure(f"{previous.name} did not become healthy"
                  + (f" ({type(error).__name__}: {error})" if error else "")
                  + (f"; kept {current.name}" if back else "; the current release did not recover either"))


# Backup and restore ---------------------------------------------------------------------------------------

def _fernet():
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        raise Failure("backups run from the installed command (sakura-reports backup)") from None
    key = L.key.read_bytes().strip()
    return Fernet(key), hashlib.sha256(key).hexdigest()[:16]


def backup_ids():
    if not L.backups.is_dir():
        return []
    return sorted((p.name for p in L.backups.iterdir() if BACKUP_ID.fullmatch(p.name)), reverse=True)


def _snapshot_db(target):
    """A consistent copy of the accounts database without sessions, tokens or throttling rows."""
    source = L.data / "accounts.sqlite3"
    with closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=30)) as src, \
            closing(sqlite3.connect(target)) as dst:
        src.backup(dst)
    with closing(sqlite3.connect(target)) as db:
        db.execute("PRAGMA journal_mode = DELETE")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for table in TRANSIENT_TABLES:
            if table in tables:
                db.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed names
        db.commit()
        db.execute("VACUUM")
        require(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "the database copy failed its check")


def create_backup(reason="manual", with_database=True):
    """A verified, encrypted backup. Raises DamagedDatabase when the live database cannot be copied."""
    fernet, fingerprint = _fernet()
    ident = now_stamp() + "-" + secrets.token_hex(4)
    staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=L.backups))
    try:
        files = {}

        def add(name, data):
            (staging / name).write_bytes(data)
            os.chmod(staging / name, 0o600)
            files[name] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}

        add("config.toml", L.config.read_bytes())
        add("install.json", L.install.read_bytes())
        schema = None
        if with_database and (L.data / "accounts.sqlite3").exists():
            with tempfile.TemporaryDirectory(dir=L.backups) as tmp:
                copy = Path(tmp) / "accounts.sqlite3"
                try:
                    _snapshot_db(copy)
                    schema = db_schema(copy)
                except (sqlite3.DatabaseError, Failure) as error:
                    raise DamagedDatabase(
                        f"the accounts database cannot be backed up ({type(error).__name__}: {error}); restore a "
                        "backup with 'sakura-reports restore ID --confirm RESTORE', or uninstall with --no-backup"
                    ) from None
                add("accounts.sqlite3.enc", fernet.encrypt(copy.read_bytes()))
        if L.secret.exists():
            add("oidc-client-secret.enc", fernet.encrypt(L.secret.read_bytes()))
        current = L.current.resolve() if L.current.is_symlink() else None
        manifest = {"schema": 1, "id": ident, "created": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                    "reason": reason, "release": current.name if current else None, "key": fingerprint,
                    "db_schema": schema, "files": files}
        write_file(staging / "manifest.json", json.dumps(manifest, indent=1, sort_keys=True) + "\n", 0o600)
        os.chmod(staging, 0o700)
        os.rename(staging, L.backups / ident)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    verify_backup(ident)
    # IDs from the same second have no reliable order: the backup just made is never pruned.
    for old in [i for i in backup_ids() if i != ident][KEEP_BACKUPS - 1:]:
        shutil.rmtree(L.backups / old)
    return ident


def verify_backup(ident):
    require(BACKUP_ID.fullmatch(ident or "") is not None, "invalid backup ID")
    path = L.backups / ident
    require(path.is_dir() and not path.is_symlink(), "no such backup")
    manifest = json.loads((path / "manifest.json").read_text())
    require(isinstance(manifest, dict) and manifest.get("schema") == 1 and manifest.get("id") == ident,
            "invalid backup manifest")
    names = {p.name for p in path.iterdir()} - {"manifest.json"}
    require(names == set(manifest["files"]), "the backup has missing or unexpected files")
    for name, info in manifest["files"].items():
        data = (path / name).read_bytes()
        require(hashlib.sha256(data).hexdigest() == info["sha256"] and len(data) == info["size"],
                "checksum mismatch: " + name)
    return manifest


def backup(args):
    need_root()
    load_settings()
    action = args.backup_action or "create"
    if action == "create":
        ident = create_backup()
        say("Verified backup: " + ident + " in " + str(L.backups / ident))
        say("Accounts and the OIDC secret are encrypted with " + str(L.key) +
            "; keep a copy of that key elsewhere. Sessions and tokens are never backed up.")
    elif action == "list":
        for ident in backup_ids():
            try:
                m = verify_backup(ident)
                say(f"{ident} | {m['reason']} | release {m['release']} | {len(m['files'])} files")
            except (Failure, OSError, ValueError, KeyError, TypeError):
                say(ident + " | invalid")
    else:
        ident = args.backup_id or (backup_ids() or [None])[0]
        require(ident, "no backups")
        m = verify_backup(ident)
        fernet, fingerprint = _fernet()
        require(m["key"] == fingerprint, "this backup was made with another backup key")
        for name in m["files"]:
            if name.endswith(".enc"):
                fernet.decrypt((L.backups / ident / name).read_bytes())
        say("PASS: " + ident)
    return 0


def _manifest(ident):
    try:
        return verify_backup(ident)
    except (Failure, OSError, ValueError, KeyError, TypeError):
        return {}


def _check_restored(config_text, staged):
    """The current release started as a check with the backup's configuration and, when the backup has
    one, its database: never with the live database, which may be the damaged thing being replaced."""
    scratch = Path(tempfile.mkdtemp(prefix=".sakura-reports-restore-check-", dir=L.data.parent))
    try:
        os.chown(scratch, uid(ACCOUNT), gid(ACCOUNT))
        os.chmod(scratch, 0o700)
        data_line = f"data_dir = {toml_string(L.data)}"
        require(config_text.count(data_line) == 1, "the backup's configuration names another data directory")
        if staged is not None:
            copy = scratch / "accounts.sqlite3"
            shutil.copyfile(staged, copy)
            os.chown(copy, uid(ACCOUNT), gid(ACCOUNT))
            os.chmod(copy, 0o600)
            config_text = config_text.replace(data_line, f"data_dir = {toml_string(scratch)}")
        candidate = scratch / "config.toml"
        write_file(candidate, config_text, 0o640, 0, gid(ACCOUNT))
        return check_release(L.current.resolve(), candidate)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _staged_database(ident):
    """The backup's accounts database, decrypted into the data directory and checked, sessions removed."""
    m = verify_backup(ident)
    fernet, fingerprint = _fernet()
    require(m["key"] == fingerprint, "this backup was made with another backup key")
    require("accounts.sqlite3.enc" in m["files"], f"backup {ident} holds no account database")
    data = fernet.decrypt((L.backups / m["id"] / "accounts.sqlite3.enc").read_bytes())
    staged = L.data / (".restore-" + secrets.token_hex(4))
    staged.write_bytes(data)
    try:
        with closing(sqlite3.connect(staged)) as db:
            require(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "the backed-up database is damaged")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            require({"users", "meta"} <= tables, "the backup holds no account database")
            for table in TRANSIENT_TABLES:  # never bring back a session, even from an older backup format
                if table in tables:
                    db.execute(f"DELETE FROM {table}")  # noqa: S608
            db.commit()
        os.chown(staged, uid(ACCOUNT), gid(ACCOUNT))
        os.chmod(staged, 0o600)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return staged


def _install_database(staged):
    """Replace the live accounts database by ``staged`` (the service must be stopped)."""
    live = L.data / "accounts.sqlite3"
    for suffix in ("-wal", "-shm"):
        Path(str(live) + suffix).unlink(missing_ok=True)
    os.replace(staged, live)


def restored_settings_problems(settings, backup_install, config_text, has_secret):
    """Why a backup's configuration does not fit this installation: [] when it does.

    The backup's install.json must describe this installation, its config.toml must be one
    the viewer accepts and must agree with install.json (listen address, domain, data and
    publication directories, sign-in methods, Keycloak settings), and the live unit must be
    the one install.json renders.
    """
    from sakura_reports_web import config as viewer_config
    problems = []
    ignored = {"installed", "email_link"}
    keys = (set(settings) | set(backup_install)) - ignored
    differ = sorted(k for k in keys if settings.get(k) != backup_install.get(k))
    if differ:
        problems.append("install.json differs from this installation: " + ", ".join(differ))
    try:
        cfg = viewer_config.parse(config_text)
    except viewer_config.ConfigError as error:
        return problems + [f"config.toml is refused by the viewer: {error}"]
    checks = [
        (str(cfg.data_dir) == str(L.data), "data_dir"),
        (str(cfg.publication_dir) == settings["publication_dir"], "publication_dir"),
        (cfg.port == settings["port"], "listen port"),
        (settings["domain"] in cfg.allowed_hosts and cfg.public_origin == "https://" + settings["domain"],
         "allowed_hosts and public_url"),
        (sorted(cfg.auth_methods) == sorted(settings["auth"]), "sign-in methods"),
    ]
    oidc = settings.get("oidc")
    if oidc:
        live = getattr(cfg, "oidc", None)
        checks.append((live is not None and live.issuer == oidc["issuer"] and live.client_id == oidc["client_id"]
                       and live.required_role == oidc["required_role"]
                       and str(live.client_secret_file) == str(L.secret), "Keycloak settings"))
        checks.append((has_secret, "the Keycloak client secret (neither in the backup nor installed)"))
    problems += [f"config.toml does not match install.json: {name}" for ok, name in checks if not ok]
    if not L.unit.is_file() or L.unit.read_text() != render_unit(settings):
        problems.append("the systemd unit is not the one install.json describes; run 'sakura-reports install' "
                        "with the same options to repair it first")
    return problems


def restore(args):
    """Restore a viewer backup. Checked completely before anything changes; a failure afterwards
    puts the previous database, configuration and secret back and starts the service again."""
    need_root()
    settings = load_settings()
    require(args.confirm == "RESTORE", "restoring replaces the live accounts: add --confirm RESTORE")
    require(L.current.is_symlink(), "no current release")
    m = verify_backup(args.backup_id)
    fernet, fingerprint = _fernet()
    require(m["key"] == fingerprint, "this backup was made with another backup key")
    path = L.backups / m["id"]
    secret = fernet.decrypt((path / "oidc-client-secret.enc").read_bytes()) \
        if "oidc-client-secret.enc" in m["files"] else None
    config = (path / "config.toml").read_bytes()
    try:
        backup_install = json.loads((path / "install.json").read_text())
    except ValueError:
        raise Failure("the backup's install.json is unreadable") from None
    problems = restored_settings_problems(settings, backup_install, config.decode("utf-8", "replace"),
                                          secret is not None or L.secret.exists())
    require(not problems, "this backup does not fit the installation, nothing was changed:\n  " + "\n  ".join(problems))
    from sakura_reports_web import accounts
    if m.get("db_schema") is not None:
        require(m["db_schema"] <= accounts.SCHEMA_VERSION,
                f"the backup's database has schema {m['db_schema']}; this release supports up to "
                f"{accounts.SCHEMA_VERSION}. Update first, then restore.")
    staged = _staged_database(m["id"]) if "accounts.sqlite3.enc" in m["files"] else None
    candidate = L.etc / (".config.restore-" + secrets.token_hex(4))
    try:
        write_file(candidate, config, 0o640, 0, gid(ACCOUNT))
        ok, detail = _check_restored(config.decode("utf-8", "replace"), staged)
        require(ok, "the viewer refuses the backup, nothing was changed: " + detail)
        damaged = None
        try:
            before = create_backup(reason="before restore") if (L.data / "accounts.sqlite3").exists() else None
        except DamagedDatabase as error:
            # Recovery from a damaged database: it cannot be backed up, so it is kept as it is instead.
            require(staged is not None, str(error))
            damaged = L.data / ("accounts.sqlite3.damaged-" + now_stamp())
            say("The current accounts database cannot be read, so it is not backed up; it is kept as "
                f"{damaged} (root only).")
            before = create_backup(reason="before restore", with_database=False)
        if before:
            say("Current state saved first: " + before)
        aside = {}
        systemctl("stop", UNIT)
        try:
            live_db = L.data / "accounts.sqlite3"
            for name in ("accounts.sqlite3", "accounts.sqlite3-wal", "accounts.sqlite3-shm") if staged else ():
                if (L.data / name).exists():
                    aside[L.data / name] = L.data / (".pre-restore-" + name)
                    os.replace(L.data / name, aside[L.data / name])
            # The secret is replaced only when the backup has one; otherwise the installed one stays.
            for live in (L.config,) + ((L.secret,) if secret is not None else ()):
                if live.exists():
                    aside[live] = live.with_name("." + live.name + ".pre-restore")
                    os.replace(live, aside[live])
            if staged is not None:
                os.replace(staged, live_db)
            if secret is not None:
                write_file(L.secret, secret, 0o400, uid(ACCOUNT), gid(ACCOUNT))
            os.replace(candidate, L.config)
            systemctl("start", UNIT, check=False)
            require(healthy(), "the service did not become healthy with the restored state")
        except BaseException as error:
            say(f"Restore failed ({type(error).__name__}: {error}); putting the previous state back.")
            systemctl("stop", UNIT, check=False)
            # Remove what the restore created where nothing was before, then put the old files back.
            created = [L.data / n for n in ("accounts.sqlite3", "accounts.sqlite3-wal", "accounts.sqlite3-shm")]
            created += [L.config] + ([L.secret] if secret is not None else [])
            for path_now in created:
                if path_now not in aside and (path_now != L.data / "accounts.sqlite3" or staged is not None):
                    path_now.unlink(missing_ok=True)
            for live, kept in aside.items():
                os.replace(kept, live)
            systemctl("start", UNIT, check=False)
            back = healthy()
            raise Failure("restore failed and was undone; " + ("the service runs as before" if back else
                          "the service is not healthy, see 'sakura-reports logs'")
                          + (f". Backup {before} holds the state before the restore." if before else "")) from None
        for live, kept in aside.items():
            if damaged is not None and live == L.data / "accounts.sqlite3":
                os.chown(kept, 0, 0)
                os.chmod(kept, 0o600)
                os.replace(kept, damaged)
            else:
                kept.unlink(missing_ok=True)
    finally:
        candidate.unlink(missing_ok=True)
        if staged is not None:
            staged.unlink(missing_ok=True)
    say(f"Restored {m['id']}: accounts, configuration and OIDC secret. Every session was ended; "
        "users sign in again.")
    return 0


# Uninstall ------------------------------------------------------------------------------------------------

def uninstall(args):
    need_root()
    settings = load_settings()
    require(args.confirm == "UNINSTALL", "add --confirm UNINSTALL")
    if not args.no_backup and (L.data / "accounts.sqlite3").exists() and L.current.is_symlink():
        say("Final backup: " + create_backup(reason="before uninstall"))
    # First the controller stops publishing and linking, so no e-mail points at a viewer being removed.
    disable_publication(settings)
    systemctl("disable", "--now", UNIT, check=False)
    L.unit.unlink(missing_ok=True)
    systemctl("daemon-reload", check=False)
    systemctl("reset-failed", UNIT, check=False)
    if L.command.is_file() and MARKER in L.command.read_text():
        L.command.unlink()
    shutil.rmtree(L.opt, ignore_errors=True)
    kept = [str(L.backups), str(L.key)]
    if args.purge:
        for path in (L.config, L.install, L.secret, L.nginx):
            path.unlink(missing_ok=True)
        shutil.rmtree(L.data, ignore_errors=True)
        try:
            pwd.getpwnam(ACCOUNT)
            run(["userdel", ACCOUNT])
        except KeyError:
            pass
        if Path(settings["publication_dir"]).exists():
            kept.append(f"group {ACCOUNT} (the publication directory still uses it)")
        else:
            run(["groupdel", ACCOUNT], check=False)
    else:
        kept = [str(L.etc), str(L.data), f"account {ACCOUNT}"] + kept
    say("Sakura Reports removed. Kept: " + ", ".join(kept) + ".")
    say("Not touched: Sakura Ansible's stored reports, schedules, e-mail and other settings, and the published "
        f"files in {settings['publication_dir']}. Install again to turn publication back on.")
    return 0


# Delegated commands ---------------------------------------------------------------------------------------

def delegate_user(argv):
    """Account management runs as the service account; root is switched to it."""
    python = str(L.current / "venv/bin/python")
    env = {"PATH": SAFE_PATH, "LANG": "C.UTF-8", "TERM": os.environ.get("TERM", "dumb"),
           "PYTHONPATH": str(L.current), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONSAFEPATH": "1"}
    cmd = [python, "-s", "-m", "sakura_reports_web.cli", *argv]
    if os.geteuid() == 0:
        env["HOME"] = str(L.data)
        cmd = ["runuser", "-u", ACCOUNT, "--", *cmd]
    else:
        require(os.geteuid() == uid(ACCOUNT), f"run account commands as root or as {ACCOUNT}")
    os.execve(shutil.which(cmd[0], path=SAFE_PATH) or cmd[0], cmd, env)


def delegate_publication(argv):
    """Publication commands run as the controller account, in its working directory."""
    settings = load_settings()
    controller = settings["controller_user"]
    require(os.geteuid() in (0, uid(controller)), f"run publication commands as root or as {controller}")
    entry = pwd.getpwnam(controller)
    env = {"PATH": SAFE_PATH, "LANG": "C.UTF-8", "HOME": entry.pw_dir}
    cmd = ["python3", "-s", str(Path(settings["controller_root"]) / "sakura-inventory.py"), "publication", *argv]
    if os.geteuid() == 0:
        cmd = ["runuser", "-u", controller, "--", *cmd]
    os.chdir(settings["controller_root"])
    os.execve(shutil.which(cmd[0], path=SAFE_PATH), cmd, env)


# Command line ---------------------------------------------------------------------------------------------

def parser():
    p = argparse.ArgumentParser(prog=PROG, description="Install and operate Sakura Reports beside Sakura Ansible.")
    sub = p.add_subparsers(dest="command", required=True)
    i = sub.add_parser("install", help="install or repair (idempotent); needs root")
    i.add_argument("--controller-user", required=True)
    i.add_argument("--controller-root", required=True, help="Sakura Ansible's working directory")
    i.add_argument("--domain", required=True, help="the viewer's HTTPS host name")
    i.add_argument("--port", default=DEFAULT_PORT, type=int)
    i.add_argument("--publication-dir", default=DEFAULT_PUBLICATION)
    i.add_argument("--auth", default="local", help="local, oidc or local,oidc")
    i.add_argument("--oidc-issuer")
    i.add_argument("--oidc-client-id", default="sakura-reports")
    i.add_argument("--oidc-role", default="sakura-reports-viewer")
    i.add_argument("--oidc-secret-file", help="file holding the client secret; copied, never echoed")
    i.add_argument("--email-link", action="store_true", help="also add the View full report link to e-mail")
    sub.add_parser("status", help="installation and service state")
    sub.add_parser("check", help="verify files, isolation, configuration and health; needs root")
    for name in ("start", "stop", "restart", "disable"):
        sub.add_parser(name)
    el = sub.add_parser("email-link", help="the e-mail link on or off, kept by start and install")
    el.add_argument("action", choices=("status", "on", "off"))
    rb = sub.add_parser("rollback", help="switch to the previous release")
    rb.add_argument("--with-backup", help="also restore this backup's accounts, when the database schema requires it")
    lg = sub.add_parser("logs")
    lg.add_argument("--lines", type=int, default=100)
    lg.add_argument("--since")
    u = sub.add_parser("update", help="guarded update from the controller's repository")
    u.add_argument("--revision", default="HEAD")
    u.add_argument("--force", action="store_true", help="rebuild even when the revision is unchanged")
    b = sub.add_parser("backup")
    bs = b.add_subparsers(dest="backup_action")
    bs.add_parser("create")
    bs.add_parser("list")
    v = bs.add_parser("verify")
    v.add_argument("backup_id", nargs="?")
    r = sub.add_parser("restore")
    r.add_argument("backup_id")
    r.add_argument("--confirm")
    un = sub.add_parser("uninstall")
    un.add_argument("--confirm")
    un.add_argument("--purge", action="store_true", help="also remove configuration, accounts and the service account")
    un.add_argument("--no-backup", action="store_true")
    sub.add_parser("user", help="local accounts (runs as the service account)", add_help=False)
    sub.add_parser("publication", help="publication (runs as the controller account)", add_help=False)
    return p


LOCKED = frozenset(("install", "update", "rollback", "restore", "disable", "uninstall", "start", "email-link"))
COMMANDS = {"install": install, "status": status, "check": check, "start": start, "stop": stop,
            "restart": restart, "disable": disable, "logs": logs, "update": update, "rollback": rollback,
            "backup": backup, "restore": restore, "uninstall": uninstall, "email-link": email_link}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if argv and argv[0] == "user":
            delegate_user(argv)
        if argv and argv[0] == "publication":
            delegate_publication(argv[1:])
        args = parser().parse_args(argv)
        if args.command in LOCKED or (args.command == "backup" and args.backup_action in (None, "create")):
            need_root()
            with admin_lock():
                return COMMANDS[args.command](args)
        return COMMANDS[args.command](args)
    except Failure as error:
        print(f"{PROG}: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, KeyError, sqlite3.Error, subprocess.SubprocessError) as error:
        print(f"{PROG}: {type(error).__name__}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
