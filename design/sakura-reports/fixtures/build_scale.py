#!/usr/bin/env python3
"""Build the scale-test fixture set for the Sakura Reports UI prototype.

Two reports with many hosts, to check how the report view behaves when a
profile covers a larger inventory: a Comprehensive report on 40 hosts and a
Security audit on 40 hosts with two unreachable.

Same rules as build_fixtures.py: every operation event is validated with the
real producer contract (sakura_report_registry.validate_operation) and the
assessment is computed by the real rules (sakura_report_rules.assessment).
Host names and endpoints are invented; domains are reserved example domains.

This set is kept apart from the 37 review fixtures on purpose: it does not
change fixtures/reports/ or prototype/data/fixtures.js. The prototype loads it
only when opened with ?fixtures=scale, and shows a banner while it is in use.

Output:
  fixtures/scale/<report_id>.json     stored-report shape, used by the publication tests
  prototype/data/fixtures-scale.js
"""
import datetime as dt
import json
import random

import build_fixtures as B  # same folder; reuses the contract-checked helpers

HOSTS = ([f"web-{i:02d}" for i in range(1, 13)] + [f"app-{i:02d}" for i in range(1, 11)]
         + [f"db-{i:02d}" for i in range(1, 7)] + [f"file-{i:02d}" for i in range(1, 5)]
         + [f"ol-app-{i:02d}" for i in range(1, 5)] + ["mail-01", "mail-02", "mon-01", "mon-02"])
assert len(HOSTS) == 40
SSH = {"permitrootlogin": "prohibit-password", "passwordauthentication": "no",
       "pubkeyauthentication": "yes", "kbdinteractiveauthentication": "no",
       "permitemptypasswords": "no", "x11forwarding": "no", "Scope": "Default effective settings only"}
SUDO = {"UID zero accounts": ["root"], "Local interactive accounts with sudo rules": ["admin"],
        "Accounts explicitly denied sudo": [], "Unresolved accounts": [], "Scope": "Local accounts"}
WAZUH = {"Agent package": "4.9.2", "Manager package": "absent", "Role": "Agent", "Agent version": "4.9.2",
         "Manager connection": "connected", "Service wazuh-agent": "active"}
MANAGER = {"Agent package": "absent", "Manager package": "4.9.2", "Role": "Manager", "Manager version": "4.9.2",
           "Agent audit": "Not applicable to manager", "Service wazuh-manager": "active"}


def ports(h):
    base = ["tcp 0.0.0.0:22 sshd"]
    if h.startswith("web-"):
        base += ["tcp 0.0.0.0:80 nginx", "tcp 0.0.0.0:443 nginx"]
    elif h.startswith("db-"):
        base += ["tcp 127.0.0.1:3306 mysqld"]
    elif h.startswith("mail-"):
        base += ["tcp 0.0.0.0:25 stalwart", "tcp 0.0.0.0:993 stalwart"]
    elif h.startswith("app-") or h.startswith("ol-app-"):
        base += ["tcp 0.0.0.0:8443 docker-proxy"]
    return base


def certs(hosts, expired=()):
    out = {h: ("NA", {}) for h in hosts}
    for h in hosts:
        if h.startswith("web-") or h.startswith("mail-"):
            name = h.replace("-", "") + ".example.edu:443"
            days = random.choice([5, 12, 21, 38, 54, 71, 88, 120, 160])
            if h in expired:
                days = -3
            status = "ERROR" if days < 7 else "WARNING" if days < 30 else "OK"
            out[h] = (status, {name: "Verified", name + " days remaining": days})
    return out


def comprehensive():
    random.seed(4140)
    start = dt.datetime(2026, 12, 14, 4, 0, tzinfo=B.UTC)
    c = B.Clock(start)
    hosts = set(HOSTS)
    linux = B.PROFILES["comprehensive"][1][:12]
    app = {"nginx-diagnostyka.yml": {h for h in HOSTS if h.startswith("web-")},
           "mysql-diagnostyka.yml": {h for h in HOSTS if h.startswith("db-")},
           "docker-diagnostyka.yml": {h for h in HOSTS if h.startswith("ol-app-")},
           "backup-weryfikacja.yml": {"file-01"}}
    applicable = {chk: hosts for chk in linux}
    applicable.update({chk: app.get(chk, set()) for chk in B.PROFILES["comprehensive"][1][12:]})
    p = B.plan("comprehensive", "linux", applicable)
    hot = random.sample(HOSTS, 6)
    runs = [B.health_run(c, {h: random.randint(30, 88) for h in HOSTS}, target="linux")]
    runs.append(B.op_run(c, "diagnostyka-rozszerzona.yml", {h: ("OK", B.ext_diag(
        round(random.uniform(2, 45), 1), round(random.uniform(30, 93 if h in hot else 80), 1),
        {"/": random.randint(25, 92 if h in hot else 78), "/var": random.randint(20, 85)}))
        for h in HOSTS}, target="linux", seconds=180))
    runs.append(B.op_run(c, "oom-audyt.yml", {h: ("WARNING", {"OOM kills last 24h": 1, "Victims": ["php-fpm8.3"]})
                                                if h == hot[0] else ("OK", {"OOM kills last 24h": 0, "Victims": []})
                                                for h in HOSTS}, target="linux", seconds=90))
    runs.append(B.op_run(c, "systemd-audyt.yml", {h: ("ERROR", {"Failed services": ["backup-sync.service"],
                                                                  "Expected timers configured": 0})
                                                    if h in hot[1:3] else ("OK", {"Failed services": [],
                                                                                  "Expected timers configured": 0})
                                                    for h in HOSTS}, target="linux", seconds=90))
    runs.append(B.op_run(c, "journal-audyt.yml", {h: ("WARNING", {"Error records last 24h": random.randint(20, 300),
                                                                    "Units with errors": ["nginx.service"]})
                                                    if h in hot[2:5] else ("OK", {"Error records last 24h": 0,
                                                                                  "Units with errors": []})
                                                    for h in HOSTS}, target="linux", seconds=90))
    runs.append(B.op_run(c, "mount-audyt.yml", {h: ("OK", {"/": "Accessible"}) for h in HOSTS},
                         target="linux", seconds=60))
    runs.append(B.op_run(c, "ssh-audyt.yml", {h: ("OK", dict(SSH)) for h in HOSTS} | {
        hot[3]: ("WARNING", {**SSH, "passwordauthentication": "yes"})}, target="linux", seconds=60))
    runs.append(B.op_run(c, "sudo-audyt.yml", {h: ("OK", dict(SUDO)) for h in HOSTS}, target="linux", seconds=60))
    runs.append(B.op_run(c, "porty-audyt.yml", {h: ("OK", {"Listening sockets": len(ports(h)), "Listeners": ports(h)})
                                                 for h in HOSTS}, target="linux", seconds=60))
    runs.append(B.op_run(c, "wazuh-agent-audyt.yml", {h: ("OK", dict(MANAGER if h.startswith("mon-") else WAZUH))
                                                       for h in HOSTS}, target="linux", seconds=60))
    runs.append(B.op_run(c, "certyfikaty-audyt.yml", certs(HOSTS), target="linux", seconds=60))
    runs.append(B.op_run(c, "konfiguracja-integralnosc.yml", {h: ("OK", {"/etc/ssh/sshd_config": "Unchanged"})
                                                               for h in HOSTS}, target="linux", seconds=60))
    for h in sorted(app["nginx-diagnostyka.yml"]):
        runs.append(B.op_run(c, "nginx-diagnostyka.yml", {h: ("OK", B.app_http(
            200, {"nginx": "active"}, **{"Configuration syntax": "OK", "Service checks": "Configured units"}))},
            target=h, seconds=8))
    for h in sorted(app["mysql-diagnostyka.yml"]):
        runs.append(B.op_run(c, "mysql-diagnostyka.yml", {h: ("OK", {
            "Service mysql": "active", "Service checks": "Configured units", "Local authenticated query": "OK"})},
            target=h, seconds=8))
    for h in sorted(app["docker-diagnostyka.yml"]):
        runs.append(B.op_run(c, "docker-diagnostyka.yml", {h: ("OK", {
            "Service docker": "active", "Container count": 3, "Running count": 3,
            "Containers": "Local Docker query OK", "Expected containers": "Configured",
            "Container states": ["api running healthy", "worker running healthy", "proxy running healthy"],
            "Expected containers missing": [], "Expected containers not running": [],
            "Unhealthy or dead containers": []})}, target=h, seconds=8))
    runs.append(B.op_run(c, "backup-weryfikacja.yml", {"file-01": ("OK", {
        "Mode": "Verify", "Result": "Archive verified", "Archive": "config-20261213T2300.tar.gz",
        "Archive bytes": 912334112, "SHA256 verification": "OK", "Archive structure": "Readable",
        "Restore test": "Not performed"})}, target="file-01", seconds=30))
    r = {"title": p["title"], "target": "linux", "started": B.iso(start), "runs": runs,
         "status": B.run_status(runs, profile=p), "profile": p, "delivery": {"status": "Wysłano", "attempts": 1}}
    return B.finish(r, c.t)


def security():
    random.seed(4141)
    start = dt.datetime(2026, 12, 13, 21, 0, tzinfo=B.UTC)
    c = B.Clock(start)
    hosts = set(HOSTS)
    down = ["app-07", "file-03"]
    up = sorted(hosts - set(down))
    p = B.plan("security", "linux", {chk: hosts for chk in B.PROFILES["security"][1]})
    weak = random.sample(up, 4)
    runs = [B.op_run(c, "ssh-audyt.yml", {h: ("OK", dict(SSH)) for h in up} | {
        weak[0]: ("WARNING", {**SSH, "permitrootlogin": "yes"}),
        weak[1]: ("WARNING", {**SSH, "x11forwarding": "yes"})}, target="linux", unreachable=down, seconds=90)]
    runs.append(B.op_run(c, "sudo-audyt.yml", {h: ("OK", dict(SUDO)) for h in up} | {
        weak[2]: ("WARNING", {**SUDO, "Unresolved accounts": ["deploy"]})}, target="linux", unreachable=down))
    runs.append(B.op_run(c, "porty-audyt.yml", {h: ("OK", {"Listening sockets": len(ports(h)), "Listeners": ports(h)})
                                                 for h in up}, target="linux", unreachable=down))
    runs.append(B.op_run(c, "wazuh-agent-audyt.yml", {h: ("OK", dict(MANAGER if h.startswith("mon-") else WAZUH))
                                                       for h in up} | {
        weak[3]: ("WARNING", {**WAZUH, "Agent version": "4.7.5", "Agent package": "4.7.5",
                              "Manager connection": "disconnected"})}, target="linux", unreachable=down))
    runs.append(B.op_run(c, "certyfikaty-audyt.yml", certs(up, expired=("web-04",)), target="linux",
                         unreachable=down))
    runs.append(B.op_run(c, "konfiguracja-integralnosc.yml", {h: ("OK", {"/etc/ssh/sshd_config": "Unchanged"})
                                                               for h in up}, target="linux", unreachable=down))
    r = {"title": p["title"], "target": "linux", "started": B.iso(start), "runs": runs,
         "status": B.run_status(runs, profile=p), "profile": p, "delivery": {"status": "Wysłano", "attempts": 1}}
    return B.finish(r, c.t)


def main():
    reports = [comprehensive(), security()]
    bundle = {r["report_id"]: r for r in reports}
    index = sorted((B.summary(r["report_id"], r) for r in reports), key=lambda x: x["finished"], reverse=True)
    rules = {name: {"category": chk.category, "adapter": chk.adapter, "controlled": chk.controlled,
                    "fields": dict(chk.fields), "patterns": [list(x) for x in chk.patterns]}
             for name, chk in B.CHECKS.items()}
    out = B.HERE / "scale"
    out.mkdir(exist_ok=True)
    for report_id, report in bundle.items():
        (out / (report_id + ".json")).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    target = B.HERE.parent / "prototype" / "data" / "fixtures-scale.js"
    target.write_text("/* Generated by fixtures/build_scale.py. Synthetic scale-test data only. */\n"
                      "window.SAKURA_FIXTURES = " + json.dumps(
                          {"index": index, "reports": bundle, "registry": rules, "scale": True},
                          ensure_ascii=False) + ";\n")
    for row in index:
        print(row["report_id"], row["kind"], len(row["hosts"]), "hosts", row["status"], row["highest_severity"])


if __name__ == "__main__":
    main()
