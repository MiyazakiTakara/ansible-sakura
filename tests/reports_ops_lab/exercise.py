"""Stage 11 lab (issue #41), run as root by run.sh on a disposable host. Every step asserts.

Order: update the existing Sakura Ansible installation, install the viewer, prove it is
idempotent and sandboxed, sign in through the Nginx example over HTTPS, publish and link,
break the viewer and keep the controller working, retention with 410 and a rebuild that
does not bring removed reports back, update and rollback (automatic and on request),
backup and restore without sessions, disable, uninstall, purge, and a full restore into a
fresh installation.
"""
import argparse
import grp
import http.client
import json
import os
from pathlib import Path
import pty
import pwd
import re
import select
import shutil
import ssl
import subprocess
import textwrap
import sys
import time
import urllib.parse

DOMAIN = "reports.example.org"
PASSWORD = "Lab-Sakura-Viewer-73!"
SAFE = "/usr/sbin:/usr/bin:/sbin:/bin"
COMMAND = "/usr/local/bin/sakura-reports"
step_no = [0]


def check(ok, message):
    if not ok:
        raise AssertionError(message)


def step(text):
    step_no[0] += 1
    print(f"PASS {step_no[0]:02d}: {text}", flush=True)


def sh(*cmd, user=None, cwd="/", ok=True, env=None, timeout=1800):
    base = {"PATH": SAFE, "LANG": "C.UTF-8"}
    if user:
        base["HOME"] = pwd.getpwnam(user).pw_dir
        base["PATH"] = f"/opt/sakura-lab-ansible/bin:{base['HOME']}/.local/bin:" + SAFE
        # runuser's PAM session may set its own umask (pam_umask): set the server's usual one inside.
        cmd = ("runuser", "-u", user, "--", "/bin/sh", "-c", 'umask 022 && exec "$@"', "sh", *cmd)
    base.update(env or {})
    result = subprocess.run(cmd, cwd=cwd, env=base, capture_output=True, text=True, timeout=timeout)
    if ok is not None and (result.returncode == 0) != ok:
        raise AssertionError(f"{' '.join(cmd)} -> {result.returncode}\n{result.stdout[-3000:]}\n{result.stderr[-3000:]}")
    return result


class Lab:
    def __init__(self, args):
        self.ctl = args.controller
        self.home = Path(pwd.getpwnam(self.ctl).pw_dir)
        self.repo = self.home / "ansible-sakura"
        self.root = self.home / "ansible-lab"
        self.head = args.head
        self.lab = Path(args.lab)
        self.cookies = {}

    # The controller --------------------------------------------------------------------------

    def sakura(self, *args, ok=True):
        return sh("python3", "-s", str(self.root / "sakura-inventory.py"), *args, user=self.ctl, cwd=str(self.root),
                  ok=ok)

    def controller_python(self, code, *args, ok=True):
        prelude = (f"import sys, json, datetime as dt; from pathlib import Path; sys.path.insert(0, {str(self.repo)!r}); "
                   f"import sakura_console as core; store = core.Store(Path({str(self.root)!r})); ")
        return sh("python3", "-s", "-c", prelude + code, *args, user=self.ctl, cwd=str(self.root), ok=ok)

    def save_reports(self, count, age_days=0, title="Lab"):
        code = ("n, age, title = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]; ids = []\n"
                "for i in range(n):\n"
                "    when = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=age, minutes=i)).isoformat()\n"
                "    r = {'title': f'{title} {i}', 'target': 'lab-node', 'started': when, 'finished': when,\n"
                "         'status': ['OK', 'OSTRZEŻENIE', 'BŁĄD'][i % 3], 'runs': [], 'delivery': {'status': 'Nie wysłano'}}\n"
                "    ids.append(store.save_report(r, store.config())['report_id'])\n"
                "print(json.dumps(ids))")
        return json.loads(self.controller_python(code, str(count), str(age_days), title).stdout)

    def link_for(self, report_id):
        code = ("import sakura_report_link as link; p = store.history / (sys.argv[1] + '.json'); "
                "print(link.report_url(store, store.load_report(p), p))")
        return self.controller_python(code, report_id).stdout.strip()

    # The viewer through the Nginx example over HTTPS ----------------------------------------------

    def https(self, method, path, body=None, cookies=None):
        context = ssl.create_default_context(cafile=str(self.lab / "proxy.crt"))
        conn = http.client.HTTPSConnection(DOMAIN, 443, context=context, timeout=20)
        headers = {"Origin": "https://" + DOMAIN, "Sec-Fetch-Site": "same-origin"}
        jar = self.cookies if cookies is None else cookies
        if jar:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in jar.items())
        if body is not None:
            body = urllib.parse.urlencode(body)
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        text = response.read().decode("utf-8", "replace")
        for header in response.headers.get_all("Set-Cookie") or []:
            name, value = header.split(";", 1)[0].split("=", 1)
            if "Max-Age=0" in header:
                jar.pop(name, None)
            else:
                jar[name] = value
        return response.status, {k.lower(): v for k, v in response.headers.items()}, text

    def sign_in(self, name, password=PASSWORD, next_path="/reports"):
        self.cookies = {}
        status, _, page = self.https("GET", "/login?next=" + urllib.parse.quote(next_path, safe="/"))
        check(status == 200, f"sign-in page: {status}")
        token = re.search(r'name="csrf" value="([0-9a-f]{64})"', page).group(1)
        status, headers, _ = self.https("POST", "/login", {"username": name, "password": password, "csrf": token,
                                                            "next": next_path})
        return status, headers.get("location")

    # Accounts need a terminal ---------------------------------------------------------------------

    def with_terminal(self, argv, answers):
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(argv[0], argv, {"PATH": SAFE, "LANG": "C.UTF-8", "TERM": "dumb"})
        out, seen, pending = b"", 0, list(answers)
        while True:
            ready, _, _ = select.select([fd], [], [], 60)
            check(ready, "terminal command timed out: " + out.decode("utf-8", "replace")[-500:])
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
            if pending and re.search(rb":\s*$", out[seen:]):
                os.write(fd, pending.pop(0).encode() + b"\n")
                seen = len(out)
        _, status = os.waitpid(pid, 0)
        return os.waitstatus_to_exitcode(status), out.decode("utf-8", "replace")

    def add_user(self, name):
        code, out = self.with_terminal([COMMAND, "user", "add", name], [PASSWORD, PASSWORD])
        check(code == 0, f"user add {name}: {out[-800:]}")

    # Service helpers -------------------------------------------------------------------------------

    def tamper(self, ident, config=None, database_sql=None):
        """A copy of a viewer backup with a changed config.toml or database, re-signed as root can."""
        code = textwrap.dedent("""
            import hashlib, json, secrets, shutil, sqlite3, sys, tempfile
            from pathlib import Path
            from cryptography.fernet import Fernet
            src = Path("/var/backups/sakura-reports", sys.argv[1])
            new = sys.argv[1][:-8] + secrets.token_hex(4)
            dst = src.parent / new
            shutil.copytree(src, dst)
            m = json.loads((dst / "manifest.json").read_text())
            m["id"] = new
            if sys.argv[2]:
                (dst / "config.toml").write_text(sys.argv[2])
            if sys.argv[3]:
                f = Fernet(Path("/etc/sakura-reports/backup.key").read_bytes().strip())
                with tempfile.TemporaryDirectory() as tmp:
                    db = Path(tmp) / "a.sqlite3"
                    db.write_bytes(f.decrypt((dst / "accounts.sqlite3.enc").read_bytes()))
                    with sqlite3.connect(db) as c:
                        c.executescript(sys.argv[3])
                    (dst / "accounts.sqlite3.enc").write_bytes(f.encrypt(db.read_bytes()))
            for name in m["files"]:
                data = (dst / name).read_bytes()
                m["files"][name] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
            (dst / "manifest.json").write_text(json.dumps(m))
            print(new)
        """)
        return sh("/opt/sakura-reports/current/venv/bin/python", "-s", "-c", code, ident, config or "",
                  database_sql or "").stdout.strip()

    def db_schema(self):
        code = ("import sqlite3; c = sqlite3.connect('file:/var/lib/sakura-reports/accounts.sqlite3?mode=ro', uri=True);"
                "print(c.execute(\"SELECT value FROM meta WHERE key = 'schema_version'\").fetchone()[0])")
        return sh("python3", "-c", code).stdout.strip()

    def controller_settings(self):
        base = self.root / ".sakura-automation"
        return tuple((base / name).exists() for name in ("publish.json", "report-link.json"))

    def write_as_controller(self, path, text):
        sh("python3", "-c", "import sys, pathlib; pathlib.Path(sys.argv[1]).write_text(sys.argv[2])", str(path), text,
           user=self.ctl)

    def reports(self, *args, ok=True):
        return sh(COMMAND, *args, ok=ok)

    def main_pid(self):
        return sh("systemctl", "show", "sakura-reports.service", "-p", "MainPID", "--value").stdout.strip()

    def commit(self, message):
        sh("git", "-C", str(self.repo), "commit", "-qam", message, user=self.ctl)
        return sh("git", "-C", str(self.repo), "rev-parse", "HEAD", user=self.ctl).stdout.strip()


def run(lab):
    # 1. The existing Sakura Ansible installation is updated to this revision with its own guarded update.
    old = lab.save_reports(3, title="Before update")
    before = sh("git", "-C", str(lab.repo), "rev-parse", "HEAD", user=lab.ctl).stdout.strip()
    sh("git", "-C", str(lab.home / "origin.git"), "update-ref", "refs/heads/main", lab.head, user=lab.ctl)
    out = lab.sakura("update").stdout
    check("Verified pre-update backup" in out, out)
    check(sh("git", "-C", str(lab.repo), "rev-parse", "HEAD", user=lab.ctl).stdout.strip() == lab.head, "update")
    check(sorted(p.stem for p in (lab.root / ".sakura-automation/reports").glob("*.json")) == sorted(old), "history")
    step(f"guarded update of the existing Sakura Ansible {before[:12]} -> {lab.head[:12]}, history kept")

    # 2. Install from the controller's repository. First it fails (the port is taken) and undoes
    #    everything; then it works, and a second install changes nothing.
    install = [str(lab.repo / "sakura_reports_web/sakura-reports"), "install", "--controller-user", lab.ctl,
               "--controller-root", str(lab.root), "--domain", DOMAIN, "--email-link"]
    blocker = subprocess.Popen(["python3", "-m", "http.server", "--bind", "127.0.0.1", "8470"], cwd="/",
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1)
    try:
        result = sh(*install, ok=False)
    finally:
        blocker.terminate()
        blocker.wait()
    check("install failed and was undone" in result.stderr, result.stdout + result.stderr)
    leftovers = [p for p in ("/etc/sakura-reports", "/opt/sakura-reports", "/var/lib/sakura-reports",
                             "/var/backups/sakura-reports", "/var/lib/sakura-reports-publication", COMMAND,
                             "/etc/systemd/system/sakura-reports.service") if os.path.lexists(p)]
    check(not leftovers, f"left after a failed install: {leftovers}")
    check(sh("id", "sakura-reports", ok=None).returncode != 0, "account left after a failed install")
    check(lab.controller_settings() == (False, False), "publication turned on by a failed install")
    step("a failed install (port taken) undoes every change and never turns publication on")
    sh(*install)
    check(lab.controller_settings() == (True, True), "publication and link after install")
    unit = Path("/etc/systemd/system/sakura-reports.service").read_text()
    config = Path("/etc/sakura-reports/config.toml").read_text()
    release = os.readlink("/opt/sakura-reports/current")
    pid = lab.main_pid()
    out = sh(*install).stdout
    check("Configuration kept" in out and "Release kept" in out, out)
    check((Path("/etc/systemd/system/sakura-reports.service").read_text(), Path("/etc/sakura-reports/config.toml").read_text(),
           os.readlink("/opt/sakura-reports/current"), lab.main_pid()) == (unit, config, release, pid),
          "second install changed something")
    check(DOMAIN in config and "127.0.0.1" in config, "configuration")
    step("install, and a second install that changes nothing (same unit, configuration, release, process)")

    # 3. Sandbox and isolation.
    out = lab.reports("check").stdout
    check("All checks passed." in out, out)
    exposure = sh("systemd-analyze", "security", "sakura-reports.service", "--no-pager").stdout
    score = float(re.search(r"Overall exposure level for sakura-reports\.service: ([0-9.]+)", exposure).group(1))
    check(score <= 2.0, f"exposure {score}")
    pid = lab.main_pid()
    for private in (lab.home, lab.root, lab.repo, lab.root / ".sakura-automation", lab.home / ".ssh",
                    lab.home / ".config/sakura-inventory", Path("/etc/sakura-reports/backup.key"),
                    Path("/var/backups/sakura-reports")):
        # Inside the running service's own mount namespace, as its account.
        readable = sh("nsenter", "-t", pid, "-m", "--", "runuser", "-u", "sakura-reports", "--", "test", "-r",
                      str(private), ok=None).returncode == 0
        check(not readable, f"the service can read {private}")
    for public in (Path("/var/lib/sakura-reports-publication"), Path("/etc/sakura-reports/config.toml")):
        readable = sh("nsenter", "-t", pid, "-m", "--", "runuser", "-u", "sakura-reports", "--", "test", "-r",
                      str(public), ok=None).returncode == 0
        check(readable, f"the service cannot read {public}")
    listening = sh("ss", "-Htln", "sport = :8470").stdout
    local = {line.split()[3] for line in listening.splitlines() if line.split()}
    check(local == {"127.0.0.1:8470"}, listening)
    step(f"sandbox: exposure {score} (systemd-analyze), controller files invisible in the service, loopback only")

    # 4. The Nginx example over HTTPS (self-signed certificate for the lab).
    sh("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=" + DOMAIN,
       "-addext", "subjectAltName=DNS:" + DOMAIN, "-keyout", str(lab.lab / "proxy.key"), "-out", str(lab.lab / "proxy.crt"))
    site = Path("/etc/sakura-reports/nginx-sakura-reports.conf.example").read_text()
    site = site.replace(f"/etc/ssl/certs/{DOMAIN}.crt", str(lab.lab / "proxy.crt"))
    site = site.replace(f"/etc/ssl/private/{DOMAIN}.key", str(lab.lab / "proxy.key"))
    Path("/etc/nginx/sites-enabled").mkdir(parents=True, exist_ok=True)
    for old_site in Path("/etc/nginx/sites-enabled").iterdir():
        old_site.unlink()
    Path("/etc/nginx/sites-enabled/sakura-reports.conf").write_text(site)
    hosts = Path("/etc/hosts").read_text()
    if DOMAIN not in hosts:
        Path("/etc/hosts").write_text(hosts + f"\n127.0.0.1 {DOMAIN}\n")
    sh("nginx", "-t")
    sh("systemctl", "restart", "nginx")
    status, headers, _ = lab.https("GET", "/reports")
    check(status == 303 and headers["location"].startswith("/login"), f"{status} {headers}")
    check("default-src 'none'" in headers.get("content-security-policy", ""), "headers through the proxy")
    check("strict-transport-security" in headers, "HSTS")
    step("Nginx example: nginx -t, HTTPS, redirect to sign-in, strict headers and HSTS through the proxy")

    # 5. Accounts are managed as the service account; a report from e-mail opens after sign-in.
    lab.add_user("alice")
    out = lab.reports("user", "list").stdout
    check("alice" in out, out)
    published = lab.save_reports(2, title="Published")
    link = lab.link_for(published[0])
    check(link == f"https://{DOMAIN}/reports/{published[0]}", link)
    target = urllib.parse.urlsplit(link).path
    status, headers, _ = lab.https("GET", target, cookies={})
    check(status == 303 and headers["location"] == "/login?next=" + target, headers)
    status, location = lab.sign_in("alice", next_path=target)
    check((status, location) == (303, target), f"{status} {location}")
    status, _, page = lab.https("GET", target)
    check(status == 200 and published[0] in page, f"report page {status}")
    step("user add as the service account, publication on save, e-mail link, sign-in returns to the report")

    # 6. The viewer failing never stops the controller.
    sh("systemctl", "kill", "--signal=SIGKILL", "sakura-reports.service")
    lab.reports("stop")
    check(lab.controller_settings() == (True, True), "stop must only stop the service")
    more = lab.save_reports(1, title="Viewer down")
    check((Path("/var/lib/sakura-reports-publication") / (more[0] + ".json")).is_file(), "published while down")
    check(lab.link_for(more[0]).endswith(more[0]), "link while down")
    lab.sakura("history")
    deps = sh("systemctl", "show", "sakura-reports.service", "-p", "Requires", "-p", "RequiredBy", "-p", "WantedBy",
              "-p", "Before", "-p", "BindsTo", "-p", "PartOf").stdout
    check("sakura-ansible" not in deps, deps)
    lab.reports("start")
    step("viewer killed and stopped: reports saved, published and linked; no unit dependency on Sakura Ansible")

    # 7. Retention: removed reports answer 410, rebuild never brings them back, markers stay bounded.
    old_reports = lab.save_reports(25, age_days=120, title="Old")
    lab.sakura("housekeeping", "configure", "--retention-days", "30", "--keep-latest", "20")
    older_backup = lab.sakura("backup").stdout.split("Verified backup: ", 1)[1].split()[0]
    out = lab.sakura("housekeeping", "prune", "--apply", "--confirm", "PRUNE").stdout
    removed = int(re.search(r"Removed: (\d+)", out).group(1))
    check(removed >= 5, out)
    ledger = json.loads((lab.root / ".sakura-automation/publication-removed.json").read_text())["removed"]
    check(len(ledger) == removed, "ledger")
    gone = sorted(ledger)[0]
    status, _, _ = lab.https("GET", "/reports/" + gone)
    check(status == 410, f"removed report: {status}")
    for name in os.listdir("/var/lib/sakura-reports-publication"):
        sh("rm", "-f", "/var/lib/sakura-reports-publication/" + name, user=lab.ctl)
    status, _, _ = lab.https("GET", "/reports/" + published[0])
    check(status == 404, f"after wiping: {status}")
    out = lab.sakura("publication", "rebuild", "--apply", "--confirm", "REBUILD").stdout
    check("published" in out, out)
    check(lab.https("GET", "/reports/" + published[0])[0] == 200, "rebuilt")
    check(lab.https("GET", "/reports/" + gone)[0] == 410, "removed report came back")
    out = lab.reports("publication", "status").stdout
    check("Not published: 0" in out, out)
    step(f"retention removed {removed} reports: 410, ledger, rebuild restores the rest and never the removed")

    # 7a. A controller backup from before the retention run: recovering it keeps the later removals.
    recovered = lab.home / "recovered-before-retention"
    out = lab.sakura("restore", older_backup, "--destination", str(recovered), "--confirm", "RESTORE").stdout
    check(f"{removed} report IDs removed since this backup were carried over" in out, out)
    kept = json.loads((recovered / ".sakura-automation/publication-removed.json").read_text())["removed"]
    check(set(ledger) <= set(kept), "recovered register lost removals")
    check(all((recovered / ".sakura-automation/reports" / (x + ".json")).exists() for x in ledger),
          "the older backup holds the removed sources")
    step("an older controller backup, recovered, carries the later removals: its rebuild cannot republish them")

    # 7b. A damaged removal register is never taken as empty: rebuild and retry refuse, reporting goes on.
    register = lab.root / ".sakura-automation/publication-removed.json"
    lab.write_as_controller(register, "{damaged")
    for argv in (("publication", "rebuild", "--apply", "--confirm", "REBUILD"), ("publication", "retry")):
        result = lab.sakura(*argv, ok=False)
        check("refused: a damaged removal register" in result.stdout + result.stderr, result.stdout + result.stderr)
    result = lab.sakura("publication", "status", ok=False)
    check("Removal register: DAMAGED" in result.stdout, result.stdout)
    fresh = lab.save_reports(1, title="Damaged register")
    check((Path("/var/lib/sakura-reports-publication") / (fresh[0] + ".json")).is_file(), "publishing with damage")
    check(lab.link_for(fresh[0]).endswith(fresh[0]), "e-mail link with a damaged register")
    check(lab.https("GET", "/reports/" + gone)[0] == 410, "410 with a damaged register")
    lab.sakura("publication", "repair-register", "--confirm", "REPAIR")
    check(set(ledger) <= set(json.loads(register.read_text())["removed"]), "repaired register")
    lab.sakura("publication", "rebuild", "--apply", "--confirm", "REBUILD")
    check(lab.https("GET", "/reports/" + gone)[0] == 410, "removed report after repair")
    step("damaged register: rebuild and retry refuse, saving, publishing and links go on; repair from markers")

    # 8. Update, idempotent update, failed update with automatic rollback, rollback on request.
    sh("bash", "-c", f"echo lab >> {lab.repo}/sakura_reports_web/README.md", user=lab.ctl)
    good = lab.commit("lab: viewer documentation")
    first = os.readlink("/opt/sakura-reports/current")
    out = lab.reports("update").stdout
    check("Verified pre-update backup" in out and good[:12] in out, out)
    check(lab.reports("update").stdout.startswith("Already at"), "update twice")
    main = (lab.repo / "sakura_reports_web/__main__.py").read_text()
    broken = main.replace("    import uvicorn", "    raise SystemExit(3)  # lab: fails only when serving\n    import uvicorn", 1)
    check(broken != main, "broken release")
    sh("python3", "-c", "import sys, pathlib; pathlib.Path(sys.argv[1]).write_text(sys.argv[2])",
       str(lab.repo / "sakura_reports_web/__main__.py"), broken, user=lab.ctl)
    lab.commit("lab: broken viewer")
    result = lab.reports("update", ok=False)
    check("rolled back" in result.stderr + result.stdout, result.stdout + result.stderr)
    current = os.readlink("/opt/sakura-reports/current")
    check(good[:12] in current and first in os.readlink("/opt/sakura-reports/previous"), current)
    check(lab.https("GET", "/reports/" + published[0])[0] == 200, "healthy after automatic rollback")
    sh("git", "-C", str(lab.repo), "revert", "--no-edit", "HEAD", user=lab.ctl)
    out = lab.reports("rollback").stdout
    check(os.readlink("/opt/sakura-reports/current") == first, out)
    lab.reports("rollback")
    check(os.readlink("/opt/sakura-reports/current") == current, "rollback twice returns")
    check(lab.https("GET", "/reports/" + published[0])[0] == 200, "healthy after rollbacks")
    step("update, update again (nothing), failed update rolled back automatically, rollback and back on request")

    # 8a. A release that upgrades the database schema and then fails: the database goes back too.
    accounts_py = (lab.repo / "sakura_reports_web/accounts.py").read_text()
    migrating = accounts_py.replace("SCHEMA_VERSION = 3", "SCHEMA_VERSION = 4", 1).replace(
        "MIGRATIONS = {1: SCHEMA_V2, 2: SCHEMA_V3}",
        "MIGRATIONS = {1: SCHEMA_V2, 2: SCHEMA_V3, 3: ('CREATE TABLE lab_extra (id INTEGER PRIMARY KEY)',)}", 1)
    check(migrating.count("lab_extra") == 1 and "SCHEMA_VERSION = 4" in migrating, "migrating release")
    lab.write_as_controller(lab.repo / "sakura_reports_web/accounts.py", migrating)
    lab.write_as_controller(lab.repo / "sakura_reports_web/__main__.py", broken)
    lab.commit("lab: schema 4, then fails to serve")
    check(lab.db_schema() == "3", "schema before")
    result = lab.reports("update", ok=False)
    text = result.stdout + result.stderr
    check("changed schema (3 to 4)" in text and "rolled back" in text, text)
    check(lab.db_schema() == "3", "schema after the automatic rollback: " + lab.db_schema())
    check(os.readlink("/opt/sakura-reports/current") == current, "release after the schema rollback")
    check(lab.sign_in("alice")[0] == 303, "sign-in after the schema rollback")
    sh("git", "-C", str(lab.repo), "revert", "--no-edit", "HEAD", user=lab.ctl)
    step("a release that migrates the database and fails: rolled back with the database of the pre-update backup")

    # 8b. One administrative operation at a time.
    # -o: the lock stays with flock itself, so terminating it releases the lock.
    holder = subprocess.Popen(["flock", "-o", "/run/sakura-reports-admin.lock", "sleep", "60"])
    time.sleep(1)
    try:
        for argv in (("update",), ("backup",), ("rollback",), ("disable",)):
            result = lab.reports(*argv, ok=False)
            check("another sakura-reports operation is running" in result.stderr, f"{argv}: {result.stderr}")
    finally:
        holder.terminate()
        holder.wait()
    check(lab.reports("status").returncode == 0, "status is never locked")
    step("the administrative lock refuses update, backup, rollback and disable while another operation runs")

    # 9. Backup and restore: accounts come back, sessions and tokens never.
    cookie = dict(lab.cookies)
    out = lab.reports("backup").stdout
    ident = re.search(r"Verified backup: (\S+)", out).group(1)
    raw = b"".join(p.read_bytes() for p in Path("/var/backups/sakura-reports", ident).iterdir())
    check(b"$argon2" not in raw and b"refresh_token" not in raw and b"alice" not in raw, "backup in clear text")
    lab.add_user("bob")
    lab.reports("restore", ident, "--confirm", "RESTORE")
    out = lab.reports("user", "list").stdout
    check("alice" in out and "bob" not in out, out)
    status, _, _ = lab.https("GET", "/reports/" + published[0], cookies=dict(cookie))
    check(status == 303, f"old session after restore: {status}")
    check(lab.sign_in("alice")[0] == 303, "sign-in after restore")
    lab.reports("backup", "verify", ident)
    step("backup encrypted (no hashes, names or tokens in clear), restore: accounts back, every session ended")

    # 9a. A backup that does not fit is refused before anything changes; one that fails is undone.
    lab.add_user("carol")
    users = lab.reports("user", "list").stdout
    config_now = Path("/etc/sakura-reports/config.toml").read_text()
    other_port = lab.tamper(ident, config=config_now.replace("port = 8470", "port = 8471"))
    result = lab.reports("restore", other_port, "--confirm", "RESTORE", ok=False)
    check("does not fit the installation, nothing was changed" in result.stderr and "listen port" in result.stderr,
          result.stderr)
    other_domain = lab.tamper(ident, config=config_now.replace(DOMAIN, "elsewhere.example.org"))
    result = lab.reports("restore", other_domain, "--confirm", "RESTORE", ok=False)
    check("allowed_hosts and public_url" in result.stderr, result.stderr)
    check(lab.reports("user", "list").stdout == users, "a refused restore changed the accounts")
    unusable = lab.tamper(ident, database_sql="CREATE TABLE lab_unexpected (x);")
    result = lab.reports("restore", unusable, "--confirm", "RESTORE", ok=False)
    check("the viewer refuses the backup, nothing was changed" in result.stderr, result.stdout + result.stderr)
    check(lab.reports("user", "list").stdout == users, "a failed restore changed the accounts")
    check(Path("/etc/sakura-reports/config.toml").read_text() == config_now, "a failed restore changed the config")
    check(lab.sign_in("alice")[0] == 303, "sign-in after the failed restore")
    step("restore: a mismatched backup, and one whose database the viewer rejects, are refused untouched")

    # 10. Disable: the controller keeps working, nothing is lost.
    settings_before = {p.name: p.read_bytes() for p in (lab.root / ".sakura-automation").glob("*.json")
                       if p.name not in ("publish.json", "report-link.json", "publish-status.json")}
    lab.reports("disable")
    check(sh("systemctl", "is-enabled", "sakura-reports.service", ok=None).stdout.strip() == "disabled", "disabled")
    check(lab.controller_settings() == (False, False), "disable must turn publication and the link off")
    later = lab.save_reports(1, title="Disabled")
    check((lab.root / ".sakura-automation/reports" / (later[0] + ".json")).is_file(), "saving while disabled")
    check(not (Path("/var/lib/sakura-reports-publication") / (later[0] + ".json")).exists(), "published while off")
    check(lab.link_for(later[0]) == "None", "an e-mail link while disabled")
    check({p.name: p.read_bytes() for p in (lab.root / ".sakura-automation").glob("*.json")
           if p.name in settings_before} == settings_before, "disable changed other controller settings")
    lab.reports("start")
    check(lab.controller_settings() == (True, True), "start turns publication and the link back on")
    check(lab.sign_in("alice")[0] == 303, "after start")
    again = lab.save_reports(1, title="Started again")
    check(lab.link_for(again[0]).endswith(again[0]), "link after start")
    step("disable: viewer off, publication and e-mail link off, reports still saved; start turns all back on")

    # 11. Uninstall keeps data; reinstall picks it up. Purge, reinstall and full restore.
    switches = ("publish.json", "report-link.json", "publish-status.json")
    controller_files = {p: p.read_bytes() for p in (lab.root / ".sakura-automation").glob("*.json")
                        if p.name not in switches}
    history = sorted(p.name for p in (lab.root / ".sakura-automation/reports").iterdir())
    lab.reports("uninstall", "--confirm", "UNINSTALL")
    check(not Path("/opt/sakura-reports").exists() and not Path(COMMAND).exists(), "uninstalled")
    check(Path("/var/lib/sakura-reports/accounts.sqlite3").exists() and Path("/etc/sakura-reports/config.toml").exists(),
          "kept data")
    check(lab.controller_settings() == (False, False), "uninstall must turn publication and the link off")
    check({p: p.read_bytes() for p in (lab.root / ".sakura-automation").glob("*.json") if p.name not in switches}
          == controller_files, "controller")
    check(sorted(p.name for p in (lab.root / ".sakura-automation/reports").iterdir()) == history, "history")
    sh(*install)
    check(lab.sign_in("alice")[0] == 303, "accounts kept across uninstall")
    final = re.search(r"Verified backup: (\S+)", lab.reports("backup").stdout).group(1)
    lab.reports("uninstall", "--confirm", "UNINSTALL", "--purge")
    check(not Path("/var/lib/sakura-reports").exists() and not Path("/etc/sakura-reports/config.toml").exists(), "purge")
    check(sh("id", "sakura-reports", ok=None).returncode != 0, "account removed")
    check(Path("/var/backups/sakura-reports", final).is_dir() and Path("/etc/sakura-reports/backup.key").exists(),
          "backups and key kept")
    check(sorted(p.name for p in (lab.root / ".sakura-automation/reports").iterdir()) == history, "history after purge")
    sh(*install)
    status, location = lab.sign_in("alice")
    check(status == 303 and location.startswith("/login"), f"fresh install has no accounts: {status} {location}")
    lab.reports("restore", final, "--confirm", "RESTORE")
    status, location = lab.sign_in("alice", next_path="/reports/" + published[0])
    check((status, location) == (303, "/reports/" + published[0]), f"{status} {location}")
    check(lab.https("GET", "/reports/" + published[0])[0] == 200, "report after full restore")
    check("All checks passed." in lab.reports("check").stdout, "final check")
    check(lab.controller_settings() == (True, True), "publication and link after the reinstall")
    step("uninstall turns publication off and keeps data, reports and settings; purge, fresh install, full restore")

    failure_drills(lab, published)


def failure_drills(lab, published):
    """Stage 12: the application, its database, Keycloak and SMTP fail; Sakura Ansible goes on."""
    report = "/reports/" + published[0]

    # 18. The application crashes: systemd starts it again; reports go on meanwhile.
    before = lab.main_pid()
    sh("systemctl", "kill", "--signal=SIGKILL", "sakura-reports.service")
    saved = lab.save_reports(1, title="During a crash")
    check(lab.link_for(saved[0]).endswith(saved[0]), "a link while the viewer is down")
    for _ in range(30):
        time.sleep(1)
        pid = lab.main_pid()
        if pid not in ("0", before) and sh("python3", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8470/healthz', timeout=2)",
                                                   ok=None).returncode == 0:
            break
    check(lab.main_pid() not in ("0", before), "systemd did not start the viewer again")
    check(lab.sign_in("alice")[0] == 303 and lab.https("GET", "/reports/" + saved[0])[0] == 200, "after the restart")
    step("application crash (SIGKILL): systemd restarts it; the report saved meanwhile is published and linked")

    # 19. The accounts database is locked, then damaged: 503 and never a report; restore recovers it.
    good = re.search(r"Verified backup: (\S+)", lab.reports("backup").stdout).group(1)
    holder = subprocess.Popen(["runuser", "-u", "sakura-reports", "--", "python3", "-c",
                               "import sqlite3, time; c = sqlite3.connect('/var/lib/sakura-reports/accounts.sqlite3', "
                               "isolation_level=None); c.execute('BEGIN EXCLUSIVE'); print('locked', flush=True); "
                               "time.sleep(25)"], stdout=subprocess.PIPE, text=True)
    check(holder.stdout.readline().strip() == "locked", "exclusive lock")
    try:
        status, _, page = lab.https("GET", report)
        check(status == 503 and "Sign-in unavailable" in page, f"locked database: {status}")
    finally:
        holder.terminate()
        holder.wait()
    check(lab.sign_in("alice")[0] == 303, "sign-in once the lock is gone")
    sh("systemctl", "stop", "sakura-reports.service")
    db = Path("/var/lib/sakura-reports/accounts.sqlite3")
    for extra in ("-wal", "-shm"):
        Path(str(db) + extra).unlink(missing_ok=True)
    db.write_bytes(b"lab: not a database" * 512)
    sh("systemctl", "start", "sakura-reports.service", ok=None)
    time.sleep(8)  # longer than RestartSec: a restart loop would show here
    # The viewer refuses to start on a database it cannot verify (exit 2), and systemd does not retry it.
    state = sh("systemctl", "show", "sakura-reports.service", "-p", "ActiveState", "-p", "ExecMainStatus",
               "-p", "NRestarts").stdout
    check("ActiveState=failed" in state and "ExecMainStatus=2" in state and "NRestarts=0" in state, state)
    for path in (report, "/login"):
        status, _, page = lab.https("GET", path)
        check(status == 502 and "lab-node" not in page and "Before update" not in page, f"{path}: {status}")
    check("FAIL" in lab.reports("check", ok=False).stdout, "check must report the damaged database")
    result = lab.reports("backup", ok=False)
    check("cannot be backed up" in result.stderr and "--no-backup" in result.stderr, result.stderr)
    fresh = lab.save_reports(1, title="Damaged accounts")
    check(lab.link_for(fresh[0]).endswith(fresh[0]), "the controller with a damaged viewer database")
    out = lab.reports("restore", good, "--confirm", "RESTORE").stdout
    check("cannot be read, so it is not backed up" in out, out)
    kept = list(Path("/var/lib/sakura-reports").glob("accounts.sqlite3.damaged-*"))
    check(len(kept) == 1 and kept[0].stat().st_uid == 0 and (kept[0].stat().st_mode & 0o777) == 0o600, str(kept))
    kept[0].unlink()
    check(lab.sign_in("alice")[0] == 303 and lab.https("GET", "/reports/" + fresh[0])[0] == 200, "after the restore")
    check("All checks passed." in lab.reports("check").stdout, "check after the restore")
    step("accounts database locked (503, then normal) and damaged (the viewer refuses to start, no restart loop, "
         "backup refused with a way out, restore recovers it); the controller unaffected")

    # 20. Keycloak cannot be reached: Keycloak sign-in fails cleanly, local accounts still sign in.
    config = Path("/etc/sakura-reports/config.toml")
    original = config.read_text()
    secret = Path("/etc/sakura-reports/oidc-client-secret")
    secret.write_text("lab-client-secret-not-real\n")
    os.chown(secret, pwd.getpwnam("sakura-reports").pw_uid, grp.getgrnam("sakura-reports").gr_gid)
    os.chmod(secret, 0o400)
    config.write_text(original.replace('methods = ["local"]', 'methods = ["local", "oidc"]') + textwrap.dedent("""
        [oidc]
        issuer = "https://sso.lab.invalid/realms/lab"
        client_id = "sakura-reports"
        client_secret_file = "/etc/sakura-reports/oidc-client-secret"
        required_role = "sakura-reports-viewer"
        recheck_minutes = 5
    """))
    try:
        lab.reports("restart")
        lab.cookies = {}  # signed out
        status, _, page = lab.https("GET", "/login?next=" + report)
        check(status == 200 and "/auth/oidc/start" in page, "sign-in page offers Keycloak")
        status, headers, _ = lab.https("GET", "/auth/oidc/start?next=" + report)
        check(status == 303 and "error=sso_failed" in headers.get("location", ""), f"{status} {headers}")
        status, _, page = lab.https("GET", headers["location"])
        check(status == 200 and "sso.lab.invalid" not in page, "the failure page names no provider detail")
        status, location = lab.sign_in("alice", next_path=report)
        check((status, location) == (303, report), f"local sign-in while Keycloak is down: {status} {location}")
        check(lab.https("GET", report)[0] == 200, "the report while Keycloak is down")
    finally:
        config.write_text(original)
        secret.unlink(missing_ok=True)
        lab.reports("restart")
    check("All checks passed." in lab.reports("check").stdout, "check after the Keycloak drill")
    step("Keycloak unreachable: Keycloak sign-in returns to the sign-in page, local accounts and reports work")

    # 21. SMTP fails: the report is saved, published and keeps its ID; the message, sent later, has the link.
    code = textwrap.dedent("""
        import smtplib
        cfg = {**store.config(), "sender": "sakura@lab.invalid", "recipients": "ops@lab.invalid",
               "smtp_host": "127.0.0.1", "smtp_port": 9, "smtp_tls": "starttls", "smtp_user": "", "smtp_password": ""}
        path = store.history / (sys.argv[1] + ".json")
        status = store.deliver(path, store.load_report(path), cfg)
        sent = []
        class Sink:  # stands in for the SMTP server: the message is captured, never sent
            def __init__(self, *a, **k): pass
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def ehlo(self, *a): pass
            def starttls(self, **k): pass
            def login(self, *a): pass
            def send_message(self, message): sent.append(message); return {}
        smtplib.SMTP = Sink
        again = store.deliver(path, store.load_report(path), cfg, retry=True)
        text = sent[0].get_body(("plain",)).get_content()
        html = sent[0].get_body(("html",)).get_content()
        print(json.dumps([status, again, store.load_report(path)["report_id"], text, html]))
    """)
    target = lab.save_reports(1, title="SMTP drill")[0]
    status, again, ident, text, html = json.loads(lab.controller_python(code, target).stdout)
    check(status.startswith("Błąd wysyłki") and again == "Wysłano" and ident == target, f"{status} {again} {ident}")
    url = f"https://{DOMAIN}/reports/{target}"
    check(url in text and f'href="{url}"' in html, "the link in both parts of the message")
    check(lab.sign_in("alice", next_path="/reports/" + target)[1] == "/reports/" + target, "the e-mail link")
    step("SMTP unreachable: delivery fails and is recorded, the report stays published; the retry keeps the ID "
         "and carries the link")

    # 22. Withdrawing only the e-mail link: publication and the viewer stay; restart and start keep it off.
    out = lab.reports("email-link", "off").stdout
    check("Recorded in install.json" in out and lab.controller_settings() == (True, False), out)
    lab.reports("disable")
    lab.reports("start")
    later = lab.save_reports(1, title="Link withdrawn")
    check(lab.link_for(later[0]) == "None", "start brought the withdrawn link back")
    check((Path("/var/lib/sakura-reports-publication") / (later[0] + ".json")).is_file(), "still published")
    check(lab.reports("email-link", "status").returncode == 0, "status agrees")
    check("All checks passed." in lab.reports("check").stdout, "check with the link off")
    lab.reports("email-link", "on")
    check(lab.link_for(later[0]).endswith(later[0]), "link on again")
    step("e-mail link withdrawn on its own: publication and the viewer stay, disable and start keep it off; on again")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--controller", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--lab", required=True)
    args = parser.parse_args()
    check(os.geteuid() == 0, "run as root")
    os.umask(0o022)  # inherited by every command, as on a server
    lab = Lab(args)
    try:
        run(lab)
    except AssertionError as error:
        print("FAIL:", error, flush=True)
        print(sh("journalctl", "-u", "sakura-reports.service", "--no-pager", "-n", "40", ok=None).stdout)
        return 1
    print("All stage 11 and 12 lab steps passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
