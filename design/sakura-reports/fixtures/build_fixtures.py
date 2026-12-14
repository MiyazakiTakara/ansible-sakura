#!/usr/bin/env python3
"""Build synthetic Sakura report fixtures for the Sakura Reports UI prototype.

Every fixture is assembled from the same envelope the runner writes
(sakura_console.Store.run / sakura_report_profiles.execute /
sakura_playbooks maintenance), every operation event is checked with the real
producer contract (sakura_report_registry.validate_operation) and every
assessment is computed by the real rules (sakura_report_rules.assessment).
Nothing here is copied from a real controller: host names, endpoints, paths and
values are invented and use reserved example domains.

Output:
  fixtures/reports/<report_id>.json   stored-report shape (source of truth)
  prototype/data/fixtures.js          the same reports plus a list index,
                                      bundled for a static prototype
"""
import copy
import datetime as dt
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO))

from sakura_console import run_status  # noqa: E402
from sakura_report_model import stamp  # noqa: E402
from sakura_report_profiles import PROFILES, TASK_NAMES  # noqa: E402
from sakura_report_registry import CHECKS, VERSION as CONTRACT, validate_operation  # noqa: E402
from sakura_report_rules import LEVELS, assessment  # noqa: E402

UTC = dt.timezone.utc
HOSTS = ["db-01", "mail-01", "mon-01", "ol-app-01", "web-01", "web-02"]
UBUNTU = ["db-01", "mail-01", "mon-01", "web-01", "web-02"]


def iso(t):
    return t.astimezone(UTC).isoformat(timespec="seconds")


def stats(hosts, **override):
    rows = {}
    for host in hosts:
        row = {"ok": 9, "changed": 0, "failures": 0, "unreachable": 0,
               "skipped": 2, "rescued": 0, "ignored": 0}
        row.update(override.get(host, {}))
        rows[host] = row
    return {"type": "stats", "hosts": rows}


class Clock:
    def __init__(self, start):
        self.t = start

    def step(self, seconds):
        begin = self.t
        self.t = self.t + dt.timedelta(seconds=seconds)
        return iso(begin), iso(self.t)


def op_run(clock, check, measurements, *, target, expected=None, seconds=40,
           rc=0, note="", failed_hosts=(), unreachable=()):
    """measurements: host -> (status, metrics). Validated before storage."""
    expected = sorted(expected or measurements.keys() | set(failed_hosts) | set(unreachable))
    events = []
    for host in sorted(measurements):
        status, metrics = measurements[host]
        event = {"type": "operations", "host": host, "status": status, "metrics": metrics}
        if not validate_operation(check, event):
            raise SystemExit(f"Fixture violates {check} contract for {host}: {metrics}")
        events.append(event)
    for host in failed_hosts:
        events.append({"type": "failure", "host": host, "ignored": False})
    for host in unreachable:
        events.append({"type": "unreachable", "host": host})
    override = {h: {"ok": 3, "failures": 1} for h in failed_hosts}
    override.update({h: {"ok": 0, "unreachable": 1, "skipped": 0} for h in unreachable})
    events.append(stats(expected, **override))
    started, finished = clock.step(seconds)
    run = {"task": TASK_NAMES.get(check, check), "playbook": check, "started": started,
           "finished": finished, "metric_contract_version": CONTRACT, "rc": rc,
           "events": events, "note": note, "target": target, "expected_hosts": expected}
    if rc or failed_hosts or unreachable:
        run["rc"] = rc or 2
    return run


def health_run(clock, roots, *, target, services=None):
    events = []
    for host, root in sorted(roots.items()):
        events.append({"type": "health", "host": host, "root": root, "warning": root >= 85})
        names = ("sshd", "crond", "systemd-journald") if host.startswith("ol-") else (
            "ssh", "cron", "systemd-journald")
        for name in names:
            state = (services or {}).get((host, name), "active")
            events.append({"type": "service", "host": host, "status": f"{name}: {state}"})
    events.append(stats(sorted(roots)))
    started, finished = clock.step(35)
    return {"task": "health", "playbook": "diagnostyka.yml", "started": started, "finished": finished,
            "metric_contract_version": CONTRACT, "rc": 0, "events": events, "note": "",
            "target": target, "expected_hosts": sorted(roots)}


def audit_run(clock, rows, *, target):
    events = []
    for host, (cand, sec, sim, held, reboot) in sorted(rows.items()):
        events.append({"type": "audit", "host": host, "kandydaci": cand, "ubuntu_security": sec,
                       "symulacja_upgrade": sim, "symulacja_nieaktualizowane": cand - sim,
                       "hold": held, "held_candidates": held, "restart": reboot})
    events.append(stats(sorted(rows), **{h: {"changed": 1} for h in rows}))
    started, finished = clock.step(95)
    return {"task": "audit", "playbook": "aktualizacje-audyt-szczegolowy.yml",
            "started": started, "finished": finished, "metric_contract_version": CONTRACT,
            "rc": 0, "events": events, "note": "", "target": target, "expected_hosts": sorted(rows)}


def not_run(check, target, hosts, note):
    return {"task": TASK_NAMES.get(check, check), "playbook": check, "target": target,
            "expected_hosts": sorted(hosts), "rc": 1, "events": [], "note": note, "not_run": True}


def plan(name, target, applicable, skipped_reasons=None):
    """Reproduce the structure of sakura_report_profiles.plan without inventory."""
    title, checks = PROFILES[name]
    selected = set().union(*applicable.values()) | {h for (c, h) in (skipped_reasons or {})}
    entries, skipped = [], []
    for check in checks:
        hosts = applicable.get(check, set())
        for host in sorted(selected - hosts):
            reason = (skipped_reasons or {}).get((check, host), "not_configured")
            skipped.append({"check": check, "host": host, "reason": reason})
        if hosts == selected:
            entries.append({"check": check, "target": target, "expected_hosts": sorted(hosts)})
        else:
            entries.extend({"check": check, "target": h, "expected_hosts": [h]} for h in sorted(hosts))
    covered = {h for e in entries for h in e["expected_hosts"]}
    return {"id": name, "version": 1, "title": title, "target": target,
            "expected_hosts": sorted(selected), "checks": list(checks), "entries": entries,
            "skipped": skipped, "uncovered_hosts": sorted(selected - covered),
            "refreshes_apt_metadata": "aktualizacje-audyt-szczegolowy.yml" in checks}


def finish(report, finished, sent=True, attempts=1):
    report["finished"] = iso(finished)
    if sent:
        report["delivery"] = {"status": "Wysłano", "attempts": attempts}
    report_id = finished.astimezone(UTC).strftime("%Y%m%dT%H%M%S") + "-" + "%012x" % random.getrandbits(48)
    stamp(report, report_id)
    report["assessment"] = assessment(report)
    return report


# ---------------------------------------------------------------- measurements

def ext_diag(cpu, mem, disks, swap_used=96, inodes=None, uptime=2419200):
    m = {"CPU busy percent": cpu, "Memory total MiB": 7936, "Memory used percent": mem,
         "Swap total MiB": 2047, "Swap used MiB": swap_used, "Uptime seconds": uptime}
    for path, value in disks.items():
        m["Disk percent " + path] = value
    for path, value in (inodes or {"/": 9}).items():
        m["Inode percent " + path] = value
    return m


def app_http(status=200, services=None, **extra):
    m = {"HTTP status": status, "HTTP check": "Response received"}
    for unit, state in (services or {}).items():
        m["Service " + unit] = state
    m.update(extra)
    return m


def routine(clock, hosts, target, *, journal=None, failed=None, oom=None, mem=None, wazuh=None):
    journal, failed, oom, mem, wazuh = journal or {}, failed or {}, oom or {}, mem or {}, wazuh or {}
    diag = {h: ("OK", ext_diag(round(random.uniform(3, 22), 1), mem.get(h, round(random.uniform(31, 70), 1)),
                               {"/": random.randint(28, 66), "/var": random.randint(30, 72)})) for h in hosts}
    runs = [op_run(clock, "diagnostyka-rozszerzona.yml", diag, target=target, seconds=48)]
    runs.append(op_run(clock, "oom-audyt.yml", {h: ("WARNING" if h in oom else "OK", {
        "OOM kills last 24h": len(oom.get(h, [])), "Victims": oom.get(h, [])}) for h in hosts}, target=target))
    runs.append(op_run(clock, "systemd-audyt.yml", {h: ("ERROR" if h in failed else "OK", {
        "Failed services": failed.get(h, []), "Expected timers configured": 0}) for h in hosts}, target=target))
    runs.append(op_run(clock, "journal-audyt.yml", {h: ("WARNING" if journal.get(h) else "OK", {
        "Error records last 24h": journal.get(h, (0, []))[0] if h in journal else 0,
        "Units with errors": journal.get(h, (0, []))[1] if h in journal else []}) for h in hosts}, target=target))
    runs.append(op_run(clock, "wazuh-agent-audyt.yml", {h: wazuh.get(h, ("OK", {
        "Agent package": "4.9.2", "Manager package": "absent", "Role": "Agent", "Agent version": "4.9.2",
        "Manager connection": "connected", "Service wazuh-agent": "active"})) for h in hosts}, target=target))
    return runs


def build():
    random.seed(41)
    reports = []

    # 1. Comprehensive composite report: the richest case.
    start = dt.datetime(2026, 12, 14, 5, 30, tzinfo=UTC)
    c = Clock(start)
    hosts = set(HOSTS)
    app = {
        "nginx-diagnostyka.yml": {"web-01", "web-02"}, "apache-diagnostyka.yml": set(),
        "mysql-diagnostyka.yml": {"db-01"}, "postgresql-diagnostyka.yml": set(),
        "wazuh-diagnostyka.yml": {"mon-01"}, "moodle-diagnostyka.yml": {"web-01"},
        "keycloak-diagnostyka.yml": set(), "librenms-diagnostyka.yml": {"mon-01"},
        "glpi-diagnostyka.yml": set(), "stalwart-diagnostyka.yml": {"mail-01"},
        "semaphore-diagnostyka.yml": set(), "docker-diagnostyka.yml": {"ol-app-01"},
        "php-diagnostyka.yml": {"web-01", "web-02"}, "cron-audyt.yml": {"web-01"},
        "backup-weryfikacja.yml": {"db-01"},
    }
    applicable = {chk: hosts for chk in PROFILES["comprehensive"][1]}
    applicable.update(app)
    p = plan("comprehensive", "linux", applicable)
    runs = [health_run(c, {"db-01": 61, "mail-01": 44, "mon-01": 73, "ol-app-01": 58, "web-01": 69, "web-02": 52},
                       target="linux")]
    runs.append(op_run(c, "diagnostyka-rozszerzona.yml", {
        "db-01": ("OK", ext_diag(18.4, 88.6, {"/": 61, "/var/lib/mysql": 81}, swap_used=640)),
        "mail-01": ("OK", ext_diag(4.1, 41.0, {"/": 44, "/var": 37})),
        "mon-01": ("OK", ext_diag(26.3, 72.9, {"/": 73, "/var": 92}, inodes={"/": 11, "/var": 78})),
        "ol-app-01": ("OK", ext_diag(9.7, 66.2, {"/": 58, "/var/lib/docker": 64})),
        "web-01": ("OK", ext_diag(12.0, 54.5, {"/": 69, "/var/www": 47})),
        "web-02": ("OK", ext_diag(7.8, 49.3, {"/": 52, "/var/www": 45})),
    }, target="linux", seconds=52))
    runs.append(op_run(c, "oom-audyt.yml", {h: ("OK", {"OOM kills last 24h": 0, "Victims": []}) for h in hosts}
                       | {"db-01": ("WARNING", {"OOM kills last 24h": 2, "Victims": ["mysqld", "php-fpm8.3"]})},
                       target="linux"))
    runs.append(op_run(c, "systemd-audyt.yml", {h: ("OK", {"Failed services": [], "Expected timers configured": 0})
                                                 for h in hosts} | {"mon-01": ("ERROR", {
                                                     "Failed services": ["librenms-scheduler.service"],
                                                     "Expected timers configured": 2,
                                                     "Service librenms-scheduler.timer": "active"})},
                       target="linux"))
    runs.append(op_run(c, "journal-audyt.yml", {h: ("OK", {"Error records last 24h": 0, "Units with errors": []})
                                                 for h in hosts} | {
        "web-01": ("WARNING", {"Error records last 24h": 37, "Units with errors": ["php8.3-fpm.service", "nginx.service"]}),
        "mon-01": ("WARNING", {"Error records last 24h": 212, "Units with errors": ["librenms-scheduler.service"]})},
                       target="linux"))
    runs.append(op_run(c, "mount-audyt.yml", {h: ("OK", {"/": "Accessible"}) for h in hosts} | {
        "db-01": ("OK", {"/": "Accessible", "/srv/backup": "Accessible"}),
        "web-02": ("ERROR", {"/": "Accessible", "/mnt/shared": "Access failed or timed out"})}, target="linux"))
    ssh_base = {"permitrootlogin": "prohibit-password", "passwordauthentication": "no",
                "pubkeyauthentication": "yes", "kbdinteractiveauthentication": "no",
                "permitemptypasswords": "no", "x11forwarding": "no", "Scope": "Default effective settings only"}
    runs.append(op_run(c, "ssh-audyt.yml", {h: ("OK", dict(ssh_base)) for h in hosts} | {
        "ol-app-01": ("WARNING", {**ssh_base, "passwordauthentication": "yes", "x11forwarding": "yes"})},
                       target="linux"))
    sudo = {"UID zero accounts": ["root"], "Local interactive accounts with sudo rules": ["admin"],
            "Accounts explicitly denied sudo": [], "Unresolved accounts": [], "Scope": "Local accounts"}
    runs.append(op_run(c, "sudo-audyt.yml", {h: ("OK", dict(sudo)) for h in hosts}, target="linux"))
    ports = {
        "db-01": ["tcp 0.0.0.0:22 sshd", "tcp 127.0.0.1:3306 mysqld", "tcp [::]:22 sshd"],
        "mail-01": ["tcp 0.0.0.0:22 sshd", "tcp 0.0.0.0:25 stalwart", "tcp 0.0.0.0:465 stalwart",
                    "tcp 0.0.0.0:587 stalwart", "tcp 0.0.0.0:993 stalwart", "tcp 127.0.0.1:8080 stalwart"],
        "mon-01": ["tcp 0.0.0.0:22 sshd", "tcp 0.0.0.0:443 nginx", "tcp 0.0.0.0:1514 wazuh-remoted",
                   "tcp 0.0.0.0:1515 wazuh-authd", "udp 0.0.0.0:161 snmpd"],
        "ol-app-01": ["tcp 0.0.0.0:22 sshd", "tcp 0.0.0.0:8443 docker-proxy", "tcp [::]:8443 docker-proxy"],
        "web-01": ["tcp 0.0.0.0:22 sshd", "tcp 0.0.0.0:80 nginx", "tcp 0.0.0.0:443 nginx",
                   "tcp 127.0.0.1:9000 php-fpm8.3"],
        "web-02": ["tcp 0.0.0.0:22 sshd", "tcp 0.0.0.0:80 nginx", "tcp 0.0.0.0:443 nginx"],
    }
    runs.append(op_run(c, "porty-audyt.yml", {h: ("OK", {"Listening sockets": len(v), "Listeners": v})
                                              for h, v in ports.items()}, target="linux"))
    runs.append(op_run(c, "wazuh-agent-audyt.yml", {h: ("OK", {
        "Agent package": "4.9.2", "Manager package": "absent", "Role": "Agent", "Agent version": "4.9.2",
        "Manager connection": "connected", "Service wazuh-agent": "active"}) for h in hosts if h != "mon-01"} | {
        "mon-01": ("OK", {"Agent package": "absent", "Manager package": "4.9.2", "Role": "Manager",
                          "Manager version": "4.9.2", "Agent audit": "Not applicable to manager",
                          "Service wazuh-manager": "active"}),
        "ol-app-01": ("WARNING", {"Agent package": "4.7.5", "Manager package": "absent", "Role": "Agent",
                                  "Agent version": "4.7.5", "Manager connection": "disconnected",
                                  "Service wazuh-agent": "active"})}, target="linux"))
    certs = {h: ("NA", {}) for h in hosts}
    certs["web-01"] = ("WARNING", {"portal.example.edu:443": "Verified", "portal.example.edu:443 days remaining": 9,
                                   "moodle.example.edu:443": "Verified", "moodle.example.edu:443 days remaining": 62})
    certs["web-02"] = ("OK", {"www.example.edu:443": "Verified", "www.example.edu:443 days remaining": 71})
    certs["mail-01"] = ("ERROR", {"mail.example.edu:993": "TLS verification or connection failed",
                                  "mail.example.edu:465": "Verified", "mail.example.edu:465 days remaining": 24})
    certs["mon-01"] = ("OK", {"monitor.example.edu:443": "Verified", "monitor.example.edu:443 days remaining": 143})
    runs.append(op_run(c, "certyfikaty-audyt.yml", certs, target="linux"))
    integ = {h: ("NA", {}) for h in hosts}
    integ["web-01"] = ("WARNING", {"/etc/nginx/nginx.conf": "Unchanged", "/etc/php/8.3/fpm/php.ini": "Changed",
                                   "/etc/ssh/sshd_config": "Unchanged"})
    integ["db-01"] = ("OK", {"/etc/mysql/my.cnf": "Unchanged", "/etc/ssh/sshd_config": "Unchanged"})
    runs.append(op_run(c, "konfiguracja-integralnosc.yml", integ, target="linux"))
    for host in ("web-01", "web-02"):
        runs.append(op_run(c, "nginx-diagnostyka.yml", {host: ("OK", app_http(
            200, {"nginx": "active"}, **{"Configuration syntax": "OK", "Service checks": "Configured units"}))},
            target=host, seconds=12))
    runs.append(op_run(c, "mysql-diagnostyka.yml", {"db-01": ("OK", {
        "Service mysql": "active", "Service checks": "Configured units", "Local authenticated query": "OK"})},
        target="db-01", seconds=10))
    runs.append(op_run(c, "wazuh-diagnostyka.yml", {"mon-01": ("OK", app_http(
        200, {"wazuh-manager": "active", "wazuh-indexer": "active", "wazuh-dashboard": "active"},
        **{"Service checks": "Configured units"}))}, target="mon-01", seconds=14))
    runs.append(op_run(c, "moodle-diagnostyka.yml", {"web-01": ("WARNING", app_http(
        303, {"php8.3-fpm": "active"}, **{"Service checks": "Configured units",
                                         "Cron heartbeat": "Marker readable",
                                         "Cron heartbeat age seconds": 5820,
                                         "Cron heartbeat maximum age seconds": 900}))},
        target="web-01", seconds=11))
    runs.append(op_run(c, "librenms-diagnostyka.yml", {"mon-01": ("OK", app_http(
        200, {"librenms-scheduler.timer": "active"}, **{"Service checks": "Configured units",
                                                       "Poller heartbeat": "Marker readable",
                                                       "Poller heartbeat age seconds": 212,
                                                       "Poller heartbeat maximum age seconds": 600}))},
        target="mon-01", seconds=9))
    runs.append(op_run(c, "stalwart-diagnostyka.yml", {"mail-01": ("OK", {
        "Service stalwart-mail": "active", "Service checks": "Configured units",
        "Mail probes": "Configured ports", "Scope": "Local listener probes",
        "Mail port 25": "Accepting", "Mail port 465": "TLS handshake OK", "Mail port 587": "Accepting",
        "Mail port 993": "TLS handshake failed"})}, target="mail-01", seconds=13))
    runs.append(op_run(c, "docker-diagnostyka.yml", {"ol-app-01": ("ERROR", {
        "Service docker": "active", "Container count": 4, "Running count": 3,
        "Containers": "Local Docker query OK", "Expected containers": "Configured",
        "Container states": ["registry running healthy", "app-api running healthy",
                             "app-worker running unhealthy", "app-migrate exited none"],
        "Expected containers missing": [], "Expected containers not running": [],
        "Unhealthy or dead containers": ["app-worker"]})}, target="ol-app-01", seconds=8))
    for host in ("web-01", "web-02"):
        runs.append(op_run(c, "php-diagnostyka.yml", {host: ("OK", {
            "Service php8.3-fpm": "active", "Service checks": "Configured units", "Scope": "Configured FPM services",
            "Syntax php8.3-fpm": "OK", "Pools php8.3-fpm": "Readable", "Configured pools php8.3-fpm": ["www", "moodle"]})},
            target=host, seconds=7))
    runs.append(op_run(c, "cron-audyt.yml", {"web-01": ("OK", {
        "Service cron": "active", "Service checks": "Configured units", "Scope": "System crontab files",
        "Readable crontab files": 7, "Candidate scheduled entries": 12, "Unreadable or oversized files": 0})},
        target="web-01", seconds=6))
    runs.append(op_run(c, "backup-weryfikacja.yml", {"db-01": ("OK", {
        "Mode": "Verify", "Result": "Archive verified", "Archive": "config-20261213T2300.tar.gz",
        "Archive bytes": 48213775, "SHA256 verification": "OK", "Archive structure": "Readable",
        "Restore test": "Not performed"})}, target="db-01", seconds=9))
    r = {"title": p["title"], "target": "linux", "started": iso(start), "runs": runs,
         "status": run_status(runs, profile=p), "profile": p, "delivery": {"status": "Nie wysłano"}}
    reports.append(finish(r, c.t))

    # 2. Security audit profile, one host unreachable.
    start = dt.datetime(2026, 12, 13, 19, 5, tzinfo=UTC)
    c = Clock(start)
    hosts5 = set(UBUNTU)
    p = plan("security", "ubuntu", {chk: hosts5 for chk in PROFILES["security"][1]})
    runs = [op_run(c, "ssh-audyt.yml", {h: ("OK", dict(ssh_base)) for h in hosts5 - {"mail-01"}} | {
        "db-01": ("WARNING", {**ssh_base, "permitrootlogin": "yes"})}, target="ubuntu", unreachable=["mail-01"])]
    runs.append(op_run(c, "sudo-audyt.yml", {h: ("OK", dict(sudo)) for h in hosts5 - {"mail-01"}} | {
        "web-02": ("WARNING", {**sudo, "UID zero accounts": ["root", "toor"],
                               "Unresolved accounts": ["deploy"]})}, target="ubuntu", unreachable=["mail-01"]))
    runs.append(op_run(c, "porty-audyt.yml", {h: ("OK", {"Listening sockets": len(ports[h]), "Listeners": ports[h]})
                                              for h in hosts5 - {"mail-01"}}, target="ubuntu", unreachable=["mail-01"]))
    runs.append(op_run(c, "wazuh-agent-audyt.yml", {h: ("OK", {
        "Agent package": "4.9.2", "Manager package": "absent", "Role": "Agent", "Agent version": "4.9.2",
        "Manager connection": "connected", "Service wazuh-agent": "active"}) for h in hosts5 - {"mail-01", "mon-01"}} | {
        "mon-01": ("OK", {"Agent package": "absent", "Manager package": "4.9.2", "Role": "Manager",
                          "Manager version": "4.9.2", "Agent audit": "Not applicable to manager",
                          "Service wazuh-manager": "active"})}, target="ubuntu", unreachable=["mail-01"]))
    certs2 = {h: ("NA", {}) for h in hosts5 - {"mail-01"}}
    certs2["web-01"] = ("ERROR", {"portal.example.edu:443": "Verified", "portal.example.edu:443 days remaining": -2,
                                  "moodle.example.edu:443": "Verified", "moodle.example.edu:443 days remaining": 61})
    certs2["web-02"] = ("OK", {"www.example.edu:443": "Verified", "www.example.edu:443 days remaining": 70})
    runs.append(op_run(c, "certyfikaty-audyt.yml", certs2, target="ubuntu", unreachable=["mail-01"]))
    integ2 = {h: ("NA", {}) for h in hosts5 - {"mail-01"}}
    integ2["web-01"] = ("OK", {"/etc/nginx/nginx.conf": "Unchanged", "/etc/php/8.3/fpm/php.ini": "Unchanged"})
    integ2["db-01"] = ("UNKNOWN", {"/etc/mysql/my.cnf": "Read failed", "/etc/ssh/sshd_config": "Unchanged"})
    runs.append(op_run(c, "konfiguracja-integralnosc.yml", integ2, target="ubuntu", unreachable=["mail-01"]))
    r = {"title": p["title"], "target": "ubuntu", "started": iso(start), "runs": runs,
         "status": run_status(runs, profile=p), "profile": p, "delivery": {"status": "Wysłano", "attempts": 1}}
    reports.append(finish(r, c.t))

    # 3. Ubuntu update audit profile, Oracle Linux explicitly skipped.
    start = dt.datetime(2026, 12, 12, 6, 0, tzinfo=UTC)
    c = Clock(start)
    p = plan("updates", "linux", {"aktualizacje-audyt-szczegolowy.yml": set(UBUNTU)},
             {("aktualizacje-audyt-szczegolowy.yml", "ol-app-01"): "unsupported_os"})
    # The plan runs subsets as exact host aliases (plan() above already did so).
    runs = []
    for h, row in (("db-01", (14, 6, 14, 0, True)), ("mail-01", (3, 0, 3, 0, False)),
                   ("mon-01", (22, 9, 19, 3, True)), ("web-01", (0, 0, 0, 0, False)),
                   ("web-02", (5, 2, 5, 0, False))):
        run = audit_run(c, {h: row}, target=h)
        runs.append(run)
    r = {"title": p["title"], "target": "linux", "started": iso(start), "runs": runs,
         "status": run_status(runs, profile=p), "profile": p, "delivery": {"status": "Wysłano", "attempts": 1}}
    reports.append(finish(r, c.t))

    # 4. Single reviewed check: certificates, scheduled job title.
    start = dt.datetime(2026, 12, 11, 5, 45, tzinfo=UTC)
    c = Clock(start)
    certs3 = {"web-01": ("WARNING", {"portal.example.edu:443": "Verified", "portal.example.edu:443 days remaining": 12,
                                     "moodle.example.edu:443": "Verified", "moodle.example.edu:443 days remaining": 64}),
              "web-02": ("OK", {"www.example.edu:443": "Verified", "www.example.edu:443 days remaining": 73}),
              "mail-01": ("OK", {"mail.example.edu:993": "Verified", "mail.example.edu:993 days remaining": 88,
                                 "mail.example.edu:465": "Verified", "mail.example.edu:465 days remaining": 27})}
    runs = [op_run(c, "certyfikaty-audyt.yml", certs3, target="tls-endpoints")]
    r = {"title": "TLS certificate expiry", "target": "tls-endpoints", "started": iso(start), "runs": runs,
         "status": run_status(runs), "delivery": {"status": "Wysłano", "attempts": 1}}
    reports.append(finish(r, c.t))

    # 5. Controlled maintenance with Before/After application gate.
    start = dt.datetime(2026, 12, 10, 21, 0, tzinfo=UTC)
    c = Clock(start)
    started, finished_ = c.step(410)
    gate = lambda phase, status, playbook, note="", metrics=None: {
        "host": "web-02", "playbook": playbook, "phase": phase, "status": status,
        "note": note, "metrics": metrics or {}}
    before_nginx = app_http(200, {"nginx": "active"}, **{"Configuration syntax": "OK", "Service checks": "Configured units"})
    php_ok = {"Service php8.3-fpm": "active", "Service checks": "Configured units", "Scope": "Configured FPM services",
              "Syntax php8.3-fpm": "OK", "Pools php8.3-fpm": "Readable"}
    run = {"task": "aktualizacje-pakiety.yml", "playbook": "aktualizacje-pakiety.yml", "started": started,
           "finished": finished_, "metric_contract_version": CONTRACT, "rc": 0, "note": "",
           "expected_hosts": ["web-02"], "events": [
               {"type": "package_delta", "host": "web-02", "preview": False,
                "actual": [{"name": "nginx", "old": "1.24.0-2ubuntu7.4", "new": "1.24.0-2ubuntu7.5"},
                           {"name": "openssl", "old": "3.0.13-0ubuntu3.5", "new": "3.0.13-0ubuntu3.6"},
                           {"name": "libssl3t64", "old": "3.0.13-0ubuntu3.5", "new": "3.0.13-0ubuntu3.6"}],
                "planned": [{"name": "nginx", "old": "1.24.0-2ubuntu7.4", "new": "1.24.0-2ubuntu7.5"},
                            {"name": "openssl", "old": "3.0.13-0ubuntu3.5", "new": "3.0.13-0ubuntu3.6"},
                            {"name": "libssl3t64", "old": "3.0.13-0ubuntu3.5", "new": "3.0.13-0ubuntu3.6"}]},
               {"type": "maintenance", "host": "web-02", "preview": False, "reboot_required": True,
                "reboot_required_before": None, "rebooted": None, "reboot_seconds": None,
                "services_checked": ["nginx.service", "php8.3-fpm.service"], "failed_before": [],
                "failed_after": []},
               stats(["web-02"], **{"web-02": {"ok": 21, "changed": 3, "skipped": 4}})]}
    checks = [gate("Before", "OK", "nginx-diagnostyka.yml", metrics=before_nginx),
              gate("Before", "OK", "php-diagnostyka.yml", metrics=php_ok),
              gate("After", "OK", "nginx-diagnostyka.yml", metrics=before_nginx),
              gate("After", "WARNING", "php-diagnostyka.yml", metrics={**php_ok, "Service php8.3-fpm": "activating"},
                   note="Service was still starting during the check")]
    r = {"title": "aktualizacje-pakiety.yml | Apply", "target": "web-02", "started": iso(start), "runs": [run],
         "status": run_status([run]), "delivery": {"status": "Wysłano", "attempts": 1},
         "application_checks": checks, "maintenance_attempted": True}
    reports.append(finish(r, c.t))

    # 6. Failed health profile: timeout stops later checks (not_run).
    start = dt.datetime(2026, 12, 9, 5, 30, tzinfo=UTC)
    c = Clock(start)
    p = plan("health", "linux", {chk: set(HOSTS) for chk in PROFILES["health"][1]})
    runs = [health_run(c, {h: random.randint(30, 70) for h in HOSTS if h != "ol-app-01"}, target="linux")]
    runs[0]["expected_hosts"] = sorted(HOSTS)
    runs[0]["events"].append({"type": "unreachable", "host": "ol-app-01"})
    runs[0]["events"][-2]["hosts"]["ol-app-01"] = {"ok": 0, "changed": 0, "failures": 0, "unreachable": 1,
                                                   "skipped": 0, "rescued": 0, "ignored": 0}
    st = runs[0]["events"].pop(-2)
    runs[0]["events"].append(st)
    runs[0]["rc"] = 4
    runs.append(op_run(c, "diagnostyka-rozszerzona.yml", {h: ("OK", ext_diag(6.0, 48.0, {"/": 55}))
                                                         for h in HOSTS if h != "ol-app-01"},
                       target="linux", unreachable=["ol-app-01"]))
    timed = op_run(c, "oom-audyt.yml", {h: ("OK", {"OOM kills last 24h": 0, "Victims": []})
                                       for h in ("db-01", "mail-01")}, target="linux", seconds=900)
    timed["expected_hosts"] = sorted(HOSTS)
    timed["rc"] = 124
    timed["note"] = "Job timed out or was interrupted."
    runs.append(timed)
    for chk in ("systemd-audyt.yml", "journal-audyt.yml", "mount-audyt.yml"):
        runs.append(not_run(chk, "linux", HOSTS, "Profile timed out or was interrupted; further checks not run."))
    r = {"title": p["title"], "target": "linux", "started": iso(start), "runs": runs,
         "status": run_status(runs, profile=p), "profile": p, "delivery": {"status": "Wysłano", "attempts": 2}}
    reports.append(finish(r, c.t, attempts=2))

    # 7. Legacy daily report: before RF-01, no schema_version, run_id or assessment.
    legacy_start = dt.datetime(2026, 11, 2, 5, 30, tzinfo=UTC)
    c = Clock(legacy_start)
    h = health_run(c, {"db-01": 58, "mail-01": 40, "mon-01": 87, "web-01": 64, "web-02": 50}, target=None)
    a = audit_run(c, {"db-01": (9, 4, 9, 0, False), "mail-01": (2, 0, 2, 0, False),
                      "mon-01": (18, 7, 16, 2, True), "web-01": (1, 0, 1, 0, False),
                      "web-02": (4, 1, 4, 0, False)}, target=None)
    for run in (h, a):
        for key in ("target", "expected_hosts", "metric_contract_version", "playbook"):
            run.pop(key, None)
    legacy = {"title": "Daily report", "target": None, "started": iso(legacy_start), "finished": iso(c.t),
              "runs": [h, a], "status": run_status([h, a]), "delivery": {"status": "Wysłano", "attempts": 1}}
    legacy_id = c.t.strftime("%Y%m%dT%H%M%S") + "-" + "%012x" % random.getrandbits(48)
    reports.append((legacy_id, legacy))

    # 8. Backup profile with only one configured host.
    start = dt.datetime(2026, 12, 8, 23, 20, tzinfo=UTC)
    c = Clock(start)
    p = plan("backup", "linux", {"backup-weryfikacja.yml": {"db-01", "mail-01"}})
    runs = [op_run(c, "backup-weryfikacja.yml", {"db-01": ("OK", {
        "Mode": "Verify", "Result": "Archive verified", "Archive": "config-20261208T2300.tar.gz",
        "Archive bytes": 47920113, "SHA256 verification": "OK", "Archive structure": "Readable",
        "Restore test": "Not performed"})}, target="db-01", seconds=10),
            op_run(c, "backup-weryfikacja.yml", {"mail-01": ("ERROR", {
                "Mode": "Verify", "Result": "Checksum mismatch", "Archive": "config-20261208T2300.tar.gz",
                "Archive bytes": 1022, "SHA256 verification": "Mismatch", "Archive structure": "Not checked",
                "Restore test": "Not performed"})}, target="mail-01", seconds=10)]
    r = {"title": p["title"], "target": "linux", "started": iso(start), "runs": runs,
         "status": run_status(runs, profile=p), "profile": p, "delivery": {"status": "Nie wysłano"}}
    reports.append(finish(r, c.t, sent=False))

    # 9+. Routine scheduled reports filling the history (pagination, mixed outcomes).
    day = dt.datetime(2026, 12, 13, 5, 30, tzinfo=UTC)
    for i in range(30):
        start = day - dt.timedelta(days=i, minutes=random.randint(0, 3))
        if start.date() in (dt.date(2026, 12, 9), dt.date(2026, 12, 12)):
            continue
        c = Clock(start)
        p = plan("routine", "linux", {chk: set(HOSTS) for chk in PROFILES["routine"][1]})
        journal = {"web-01": (random.randint(3, 40), ["php8.3-fpm.service"])} if i % 3 == 0 else {}
        failed = {"mon-01": ["librenms-scheduler.service"]} if i in (0, 1) else {}
        mem = {"db-01": 96.2} if i == 6 else {}
        oom = {"db-01": ["mysqld"]} if i == 6 else {}
        wazuh = {"ol-app-01": ("WARNING", {"Agent package": "4.7.5", "Manager package": "absent", "Role": "Agent",
                                           "Agent version": "4.7.5", "Manager connection": "disconnected",
                                           "Service wazuh-agent": "active"})} if i in (0, 1, 2) else {}
        runs = routine(c, HOSTS, "linux", journal=journal, failed=failed, oom=oom, mem=mem, wazuh=wazuh)
        r = {"title": "Routine reviewed diagnostics", "target": "linux", "started": iso(start), "runs": runs,
             "status": run_status(runs, profile=p), "profile": p, "delivery": {"status": "Wysłano", "attempts": 1}}
        reports.append(finish(r, c.t))

    # 10. Controlled security update with numeric Before/After application measurements.
    # Appended last so the random report IDs above stay unchanged.
    start = dt.datetime(2026, 12, 11, 21, 0, tzinfo=UTC)
    c = Clock(start)
    started, finished_ = c.step(520)
    gate = lambda phase, status, playbook, note="", metrics=None: {
        "host": "web-01", "playbook": playbook, "phase": phase, "status": status,
        "note": note, "metrics": metrics or {}}
    nginx = app_http(200, {"nginx": "active"}, **{"Configuration syntax": "OK", "Service checks": "Configured units"})
    moodle = lambda age: app_http(200, {"php8.3-fpm": "active"}, **{
        "Service checks": "Configured units", "Cron heartbeat": "Marker readable",
        "Cron heartbeat age seconds": age, "Cron heartbeat maximum age seconds": 900})
    planned = [{"name": "libxml2", "old": "2.9.14+dfsg-1.3ubuntu3", "new": "2.9.14+dfsg-1.3ubuntu3.1"},
               {"name": "curl", "old": "8.5.0-2ubuntu10.5", "new": "8.5.0-2ubuntu10.6"},
               {"name": "libcurl4t64", "old": "8.5.0-2ubuntu10.5", "new": "8.5.0-2ubuntu10.6"}]
    run = {"task": "aktualizacje-security-kontrolowane.yml", "playbook": "aktualizacje-security-kontrolowane.yml",
           "started": started, "finished": finished_, "metric_contract_version": CONTRACT, "rc": 0, "note": "",
           "expected_hosts": ["web-01"], "events": [
               {"type": "package_delta", "host": "web-01", "preview": False, "planned": planned,
                "actual": planned + [{"name": "libcurl3t64-gnutls", "old": "8.5.0-2ubuntu10.5",
                                      "new": "8.5.0-2ubuntu10.6"}]},
               {"type": "maintenance", "host": "web-01", "preview": False, "reboot_required": False,
                "reboot_required_before": False, "rebooted": None, "reboot_seconds": None,
                "services_checked": ["nginx.service", "php8.3-fpm.service"], "failed_before": [],
                "failed_after": []},
               stats(["web-01"], **{"web-01": {"ok": 24, "changed": 4, "skipped": 3}})]}
    checks = [gate("Before", "OK", "nginx-diagnostyka.yml", metrics=nginx),
              gate("Before", "OK", "moodle-diagnostyka.yml", metrics=moodle(312)),
              gate("After", "OK", "nginx-diagnostyka.yml", metrics=nginx),
              gate("After", "OK", "moodle-diagnostyka.yml", metrics=moodle(48))]
    r = {"title": "aktualizacje-security-kontrolowane.yml | Apply", "target": "web-01", "started": iso(start),
         "runs": [run], "status": run_status([run]), "delivery": {"status": "Wysłano", "attempts": 1},
         "application_checks": checks, "maintenance_attempted": True}
    reports.append(finish(r, c.t))
    return reports


def summary(report_id, report):
    """List row: only fields derivable from the stored report, no invention."""
    a = report.get("assessment")
    profile = report.get("profile")
    hosts = set()
    for run in report["runs"]:
        hosts.update(run.get("expected_hosts", []))
        for e in run["events"]:
            if e["type"] == "stats":
                hosts.update(e["hosts"])
    checks = profile["checks"] if profile else sorted({r.get("playbook") or r["task"] for r in report["runs"]})
    highest = None
    if a:
        highest = next((lvl for lvl in LEVELS if a["severity_counts"][lvl]), "none")
    kind = (profile["id"] if profile else
            "maintenance" if any(CHECKS.get(r.get("playbook") or "", None) and
                                 CHECKS[r["playbook"]].controlled for r in report["runs"]) else
            "legacy" if "schema_version" not in report else "check")
    return {"report_id": report_id, "title": report["title"], "kind": kind, "finished": report["finished"],
            "started": report["started"], "target": report.get("target"), "hosts": sorted(hosts),
            "checks": checks, "status": report["status"],
            "highest_severity": highest,
            "severity_counts": a["severity_counts"] if a else None,
            "rules_version": a["rules_version"] if a else None,
            "schema_version": report.get("schema_version")}


def main():
    out = HERE / "reports"
    out.mkdir(exist_ok=True)
    for old in out.glob("*.json"):
        old.unlink()
    bundle, index = {}, []
    for item in build():
        report_id, report = item if isinstance(item, tuple) else (item["report_id"], item)
        (out / (report_id + ".json")).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        bundle[report_id] = report
        index.append(summary(report_id, report))
    index.sort(key=lambda r: r["finished"], reverse=True)
    target = HERE.parent / "prototype" / "data" / "fixtures.js"
    target.parent.mkdir(parents=True, exist_ok=True)
    rules = {name: {"category": chk.category, "adapter": chk.adapter, "controlled": chk.controlled,
                    "fields": dict(chk.fields), "patterns": [list(x) for x in chk.patterns]}
             for name, chk in CHECKS.items()}
    target.write_text("/* Generated by fixtures/build_fixtures.py. Synthetic data only. */\n"
                      "window.SAKURA_FIXTURES = " + json.dumps(
                          {"index": index, "reports": bundle, "registry": rules}, ensure_ascii=False) + ";\n")
    print(f"{len(index)} reports written to {out} and {target}")
    for row in index[:9]:
        print(row["report_id"], row["kind"], row["status"], row["highest_severity"])


if __name__ == "__main__":
    main()
