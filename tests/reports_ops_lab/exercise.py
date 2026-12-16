"""Stage 11 lab (issue #41), run as root by run.sh on a disposable host. Every step asserts.

Order: update the existing Sakura Ansible installation, install the viewer, prove it is
idempotent and sandboxed, sign in through the Nginx example over HTTPS, publish and link,
break the viewer and keep the controller working, retention with 410 and a rebuild that
does not bring removed reports back, update and rollback (automatic and on request),
backup and restore without sessions, disable, uninstall, purge, and a full restore into a
fresh installation.
"""
import argparse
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

    # 2. Install from the controller's repository, then again: nothing changes the second time.
    install = [str(lab.repo / "sakura_reports_web/sakura-reports"), "install", "--controller-user", lab.ctl,
               "--controller-root", str(lab.root), "--domain", DOMAIN, "--email-link"]
    sh(*install)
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
    sh("systemctl", "stop", "sakura-reports.service")
    more = lab.save_reports(1, title="Viewer down")
    check((Path("/var/lib/sakura-reports-publication") / (more[0] + ".json")).is_file(), "published while down")
    check(lab.link_for(more[0]).endswith(more[0]), "link while down")
    lab.sakura("history")
    deps = sh("systemctl", "show", "sakura-reports.service", "-p", "Requires", "-p", "RequiredBy", "-p", "WantedBy",
              "-p", "Before", "-p", "BindsTo", "-p", "PartOf").stdout
    check("sakura-ansible" not in deps, deps)
    lab.reports("start")
    step("viewer stopped: reports saved, published and linked; no unit dependency on Sakura Ansible")

    # 7. Retention: removed reports answer 410, rebuild never brings them back, markers stay bounded.
    old_reports = lab.save_reports(25, age_days=120, title="Old")
    lab.sakura("housekeeping", "configure", "--retention-days", "30", "--keep-latest", "20")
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

    # 10. Disable: the controller keeps working, nothing is lost.
    lab.reports("disable")
    check(sh("systemctl", "is-enabled", "sakura-reports.service", ok=None).stdout.strip() == "disabled", "disabled")
    later = lab.save_reports(1, title="Disabled")
    check((Path("/var/lib/sakura-reports-publication") / (later[0] + ".json")).is_file(), "publishing while disabled")
    lab.reports("start")
    check(lab.sign_in("alice")[0] == 303, "after start")
    step("disable: viewer off at boot, controller still saves and publishes, start brings it back")

    # 11. Uninstall keeps data; reinstall picks it up. Purge, reinstall and full restore.
    controller_files = {p: p.read_bytes() for p in (lab.root / ".sakura-automation").glob("*.json")}
    history = sorted(p.name for p in (lab.root / ".sakura-automation/reports").iterdir())
    lab.reports("uninstall", "--confirm", "UNINSTALL")
    check(not Path("/opt/sakura-reports").exists() and not Path(COMMAND).exists(), "uninstalled")
    check(Path("/var/lib/sakura-reports/accounts.sqlite3").exists() and Path("/etc/sakura-reports/config.toml").exists(),
          "kept data")
    check({p: p.read_bytes() for p in (lab.root / ".sakura-automation").glob("*.json")} == controller_files, "controller")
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
    step("uninstall keeps data and controller files; purge, fresh install and full restore from backup")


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
    print("All stage 11 lab steps passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
