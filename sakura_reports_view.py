"""Sakura Reports view model (issue #41, stage 2). Pure Python, no web code.

Turns one published report (the allow-listed projection written by
sakura_report_publish) into everything the report page shows: verdict,
finding groups, results by check, the host and check matrix, coverage,
execution, Before/After and the visual summary with its chart data.

It is a port of the accepted prototype's view model
(design/sakura-reports/prototype/js), with one change of source: per-check
labels, units, statistics and charts come from the registry's display
declarations, with neutral kind-based defaults, instead of code per playbook.

Rules kept everywhere:
- values come only from registered fields that publication let through;
- a missing measurement is a state of its own, never zero or OK;
- measurement state, execution state and finding severity stay separate;
- threshold levels come only from what the saved assessment recorded
  (rules v4) or the frozen history table (rules v1 to v3), never from
  current rules, and a report without an assessment has no levels;
- saved assessments are never recalculated.
"""
from collections import Counter
import datetime as dt
import json
import math
import re

import sakura_report_format as fmt
import sakura_report_registry as registry
import sakura_report_rules as rules

LEVELS = rules.LEVELS
LEVEL_LABEL = {"critical": "Critical", "high": "High", "medium": "Medium", "low": "Low", "info": "Info",
               "none": "No findings", "unassessed": "Not assessed"}
CAP = 20
QUIET_MIN_HOSTS = 12

STATUS = {
    "OK": "OK", "WARNING": "Warning", "ERROR": "Error", "UNKNOWN": "Unknown", "NA": "Not applicable",
    "NOT_CONFIGURED": "Not configured", "NOT_RECORDED": "Not recorded", "NOT_RUN": "Not run",
    "NO_DATA": "No data", "NOT_ASSESSED": "Not assessed",
}
# Order and wording of measurement states in charts and legends.
STATE_ORDER = (("OK", "OK"), ("WARNING", "Warning"), ("ERROR", "Error"), ("FAILED", "Host failed or unreachable"),
               ("UNKNOWN", "Unknown"), ("NOT_RECORDED", "Not recorded"), ("NA", "Not applicable"),
               ("NOT_RUN", "Not run"), ("NOT_ASSESSED", "Not assessed"))
MEASURED = frozenset(("OK", "WARNING", "ERROR", "NOT_RECORDED"))
REPORT_STATUS = {"OK": "OK", "OSTRZEŻENIE": "WARNING", "WARNING": "WARNING", "BŁĄD": "ERROR", "ERROR": "ERROR"}
EXECUTION = {"complete": "Complete", "partial": "Partial", "failed": "Failed", "not_run": "Not run",
             "skipped": "Skipped", "not_recorded": "Not recorded"}
SKIP_REASON = {"not_configured": "Not configured for this host", "unsupported_os": "Unsupported operating system",
               "not_applicable": "Not applicable"}

# Check names: the reviewed English names, keyed by registered playbook. A
# registry display title, when declared, is the name (a test keeps them equal).
NAMES = {
    "diagnostyka.yml": "Base diagnostics", "diagnostyka-rozszerzona.yml": "Extended diagnostics",
    "oom-audyt.yml": "OOM kills", "systemd-audyt.yml": "Systemd units", "journal-audyt.yml": "Journal errors",
    "mount-audyt.yml": "Mounts", "ssh-audyt.yml": "SSH configuration", "sudo-audyt.yml": "Sudo policy",
    "porty-audyt.yml": "Listening ports", "wazuh-agent-audyt.yml": "Wazuh agent",
    "certyfikaty-audyt.yml": "TLS certificates", "konfiguracja-integralnosc.yml": "Configuration integrity",
    "certyfikaty-discover.yml": "TLS certificate discovery",
    "lynis-audyt.yml": "Lynis audit", "nginx-diagnostyka.yml": "Nginx", "apache-diagnostyka.yml": "Apache",
    "mysql-diagnostyka.yml": "MySQL", "postgresql-diagnostyka.yml": "PostgreSQL",
    "wazuh-diagnostyka.yml": "Wazuh server", "moodle-diagnostyka.yml": "Moodle",
    "keycloak-diagnostyka.yml": "Keycloak", "librenms-diagnostyka.yml": "LibreNMS", "glpi-diagnostyka.yml": "GLPI",
    "stalwart-diagnostyka.yml": "Stalwart Mail", "semaphore-diagnostyka.yml": "Semaphore",
    "docker-diagnostyka.yml": "Docker", "php-diagnostyka.yml": "PHP-FPM", "cron-audyt.yml": "Cron",
    "backup-weryfikacja.yml": "Backup verification", "infrastruktura-discover.yml": "Infrastructure discovery",
    "aktualizacje-audyt-szczegolowy.yml": "Ubuntu update audit", "aktualizacje-audyt.yml": "Update audit (legacy)",
    "aktualizacje-security.yml": "Security update audit (legacy)", "aktualizacje-pakiety.yml": "Package update",
    "aktualizacje-instalacja.yml": "Update installation",
    "aktualizacje-security-kontrolowane.yml": "Controlled security update", "aktualizacje-dnf.yml": "DNF update",
    "restart-kontrolowany.yml": "Controlled restart", "backup-konfiguracji.yml": "Configuration backup",
    "logi-czyszczenie.yml": "Log cleanup", "apt-czyszczenie.yml": "APT cache cleanup",
    "kernel-czyszczenie.yml": "Kernel cleanup", "usluga-restart.yml": "Service restart",
    "usluga-reload.yml": "Service reload",
}
CATEGORY = {"health": "System health", "logs": "Logs", "security": "Security", "network": "Network",
            "application": "Applications", "backup": "Backup", "updates": "Updates", "maintenance": "Maintenance",
            "discovery": "Discovery", "other": "Other checks"}
CATEGORY_ORDER = ("maintenance", "health", "logs", "security", "network", "application", "backup", "updates",
                  "discovery", "other")
PROFILE_KIND = {"health": "Health profile", "security": "Security profile", "applications": "Applications profile",
                "backup": "Backup profile", "comprehensive": "Comprehensive profile", "updates": "Updates profile",
                "routine": "Routine profile", "check": "Single check", "maintenance": "Maintenance",
                "legacy": "Legacy report"}
# Finding titles: rule_id is the stable contract; titles are presentation.
RULE_TITLES = {
    "disk.capacity": "Filesystem nearly full", "disk.inodes": "Inode usage high",
    "disk.producer_warning": "Disk warning below rule threshold", "memory.pressure": "Memory pressure",
    "memory.oom": "Processes killed by the OOM killer", "tls.expiry": "Certificate expiring",
    "tls.probe_failed": "TLS probe failed", "logs.errors": "Errors in the system journal",
    "service.failed_units": "Failed systemd units", "service.expected_inactive": "Expected service not active",
    "service.base_unhealthy": "Base service not active", "ssh.permitrootlogin": "SSH allows root login",
    "ssh.passwordauthentication": "SSH allows password authentication",
    "ssh.permitemptypasswords": "SSH permits empty passwords", "sudo.uid_zero": "Unexpected UID 0 accounts",
    "sudo.unresolved": "Unresolved sudo policy checks", "wazuh.agent_connection": "Wazuh agent not connected",
    "integrity.changed": "Configuration file changed", "application.stale_heartbeat": "Application heartbeat is stale",
    "application.clock_skew": "Heartbeat timestamp is in the future",
    "docker.container_unhealthy": "Container missing, stopped or unhealthy",
    "backup.restore_unverified": "Restore has not been tested", "updates.security": "Security updates available",
    "updates.available": "Package updates available", "updates.unplanned": "Updates outside the simulated upgrade",
    "updates.held": "Held packages", "system.reboot_required": "Reboot required",
    "maintenance.preview_changed": "Preview changed installed packages",
    "measurement.incomplete": "Measurement incomplete", "measurement.invalid": "Measurement rejected by contract",
    "measurement.missing_or_ambiguous": "Measurement missing or duplicated",
    "measurement.services_incomplete": "Base service measurements incomplete",
    "check.error": "Check reported an error", "check.warning": "Check reported a warning",
    "execution.not_run": "Check was not run", "execution.incomplete": "Execution incomplete",
    "execution.host_failed": "Host failed or was unreachable",
    "profile.no_applicable_checks": "No applicable checks for host", "report.error": "Report did not complete",
}
MODE = {"Apply": "applied", "Preview": "preview only", "Run report": "", "Run as written": ""}
LEGACY_TASKS = {"health": "diagnostyka.yml", "audit": "aktualizacje-audyt-szczegolowy.yml"}

# Chart groups of the visual summary, in their fixed order.
GROUPS = (("findings", "Findings"), ("results", "Measurement results"), ("resources", "System resources"),
          ("security", "Security and exposure"), ("updates", "Updates"), ("maintenance", "Maintenance"),
          ("backup", "Backup"), ("other", "Other recorded values"))
PRIMARY = {"comprehensive": "results", "security": "security", "health": "resources", "routine": "resources",
           "updates": "updates", "backup": "backup", "applications": "results", "custom": "results"}
CAT_GROUP = {"health": "resources", "logs": "results", "security": "security", "network": "security",
             "application": "results", "backup": "backup", "updates": "updates", "maintenance": "maintenance"}
# Units whose Before/After change is a measured quantity, not an identifier or a code.
MEASURE_DIMENSIONS = frozenset(("percentage", "capacity", "duration", "temperature", "throughput", "rate",
                                "load average", "IOPS", "frequency", "days remaining"))
NUMERIC = frozenset(("count", "integer", "decimal", "percent"))


# ------------------------------------------------------------ small helpers

def plural(n, one, many=None):
    return f"{n} {one if n == 1 else many or one + 's'}"


def check_name(file):
    d = presentation(file) if file in registry.CHECKS else None
    return d.title if d else NAMES.get(file, file)


def check_category(file):
    check = registry.CHECKS.get(file)
    return check.category if check and check.category in CATEGORY else "other"


def anchor(file, host):
    return "m-" + re.sub(r"[^a-z0-9-]", "-", re.sub(r"\.yml$", "", file), flags=re.I) + "--" + str(host)


def check_anchor(file):
    return "check-" + re.sub(r"\W", "-", file)


def ba_anchor(host, playbook):
    return "ba-" + str(host) + "-" + re.sub(r"\W", "-", playbook)


def _moment(iso):
    try:
        moment = dt.datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else None


def when(iso):
    """Europe/Warsaw date and time, as the list and the e-mail show them."""
    moment = _moment(iso)
    if moment is None:
        return {"date": "Unknown", "time": "", "full": "Unknown time"} if not iso else {"date": iso, "time": "",
                                                                                         "full": iso}
    local = moment.astimezone(fmt.ZONE)
    date = f"{local.day} {local:%b %Y}"
    return {"date": date, "time": f"{local:%H:%M}", "weekday": f"{local:%a}", "full": f"{date}, {local:%H:%M}"}


def duration_between(start, end):
    a, b = _moment(start), _moment(end)
    if a is None or b is None:
        return "Unknown"
    s = round((b - a).total_seconds())
    if s < 60:
        return f"{s} s"
    m, r = divmod(s, 60)
    if m < 60:
        return f"{m} min {str(r) + ' s' if r else ''}".strip()
    return f"{m // 60} h {m % 60} min"


def report_title(title):
    """Maintenance runs are stored as "<playbook> | <mode>"; shown with the check name."""
    match = re.fullmatch(r"([\w.-]+\.yml) \| (.+)", title or "")
    if not match:
        return title
    mode = MODE.get(match.group(2))
    return check_name(match.group(1)) + (", " + match.group(2) if mode is None else ", " + mode if mode else "")


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _levels(policy):
    """Threshold levels of a stored policy, warning first."""
    if not policy:
        return []
    return [policy[k] for k in ("warning", "high", "critical") if policy.get(k) is not None]


def severity(policy, value):
    """Severity of a value under a stored policy (dict), or None. Mirrors rules.evaluate."""
    if not policy or not _number(value):
        return None
    direction = policy.get("direction")
    for level, key in (("critical", "critical"), ("high", "high"), ("medium", "warning")):
        bound = policy.get(key)
        if bound is None:
            continue
        if direction == "outside_range":
            if not bound[0] <= value <= bound[1]:
                return level
        elif (value >= bound) if direction == "higher_is_worse" else (value <= bound):
            return level
    return None


# ------------------------------------------------------------ core model

def _runs(report):
    runs = []
    for i, run in enumerate(report.get("runs", []), 1):
        file = run.get("playbook") or LEGACY_TASKS.get(run.get("task"), run.get("task"))
        stats = [e for e in run.get("events", []) if e.get("type") == "stats"]
        runs.append({**run, "run_id": run.get("run_id") or "run-" + str(i).zfill(4), "file": file,
                     "stats": stats[0]["hosts"] if len(stats) == 1 else None})
    return runs


def model(report):
    """The prototype's S.model: checks, rows per host, findings and hosts."""
    a = report.get("assessment")
    profile = report.get("profile")
    runs = _runs(report)
    checks = {}

    def ensure(file):
        return checks.setdefault(file, {"file": file, "rows": [], "runs": [], "skipped": []})

    executions = {}
    for item in (a or {}).get("checks", []):
        if item.get("phase") == "run":
            executions.setdefault((item.get("run_id"), item.get("host")), item)
    for run in runs:
        c = ensure(run["file"])
        c["runs"].append(run)
        hosts = set(run.get("expected_hosts") or []) | set(run["stats"] or {})
        hosts |= {e["host"] for e in run["events"] if e.get("host")}
        for host in sorted(hosts):
            events = [(i, e) for i, e in enumerate(run["events"]) if e.get("host") == host and e.get("type") != "stats"]
            ex = executions.get((run["run_id"], host)) if a else None
            measurement = ex["measurement_status"] if ex else "NOT_RUN" if run.get("not_run") else "NOT_ASSESSED"
            ops = [e for _, e in events if e.get("type") == "operations"]
            health = [e for _, e in events if e.get("type") == "health"]
            c["rows"].append({"host": host, "run": run, "events": events, "exec": ex, "measurement": measurement,
                              "ambiguous": len(ops) > 1 or len(health) > 1, "anchor": anchor(run["file"], host),
                              "repeated": False})
    if profile:
        for skipped in profile.get("skipped", []):
            ensure(skipped["check"])["skipped"].append(skipped)
        for file in profile.get("checks", []):
            ensure(file)
    for c in checks.values():
        c["by_host"] = {}
        for r in c["rows"]:
            c["by_host"].setdefault(r["host"], []).append(r)
        c["skip_by_host"] = {}
        for skipped in c["skipped"]:
            c["skip_by_host"].setdefault(skipped["host"], skipped)
        # The same playbook run more than once for a host: every run keeps its own
        # identity and anchor; none is picked silently.
        for rows in c["by_host"].values():
            if len(rows) > 1:
                for r in rows:
                    r["repeated"] = True
                    r["anchor"] = anchor(c["file"], r["host"]) + "--" + re.sub(r"[^A-Za-z0-9-]", "-", r["run"]["run_id"])
    app_checks = [{**c, "index": i} for i, c in enumerate(report.get("application_checks", []))]
    findings = [{**f, "index": i, "value": finding_value(report, runs, f)}
                for i, f in enumerate((a or {}).get("findings", []))]
    hosts = set(profile.get("expected_hosts", [])) if profile else set()
    for c in checks.values():
        hosts |= {r["host"] for r in c["rows"]} | {s["host"] for s in c["skipped"]}
    hosts |= {c["host"] for c in app_checks}
    return {"report": report, "a": a, "profile": profile, "runs": runs, "checks": checks,
            "app_checks": app_checks, "findings": findings, "hosts": sorted(hosts),
            "rules_version": a.get("rules_version") if a else None,
            "legacy": not report.get("schema_version"), "assessed": bool(a)}


def finding_value(report, runs, f):
    """The recorded value a finding refers to, or None when it is not published."""
    metric = f.get("metric")
    if not metric:
        return None
    if f.get("application_index") is not None:
        items = report.get("application_checks", [])
        index = f["application_index"]
        return (items[index].get("metrics") or {}).get(metric) if 0 <= index < len(items) else None
    run = next((r for r in runs if r["run_id"] == f.get("run_id")), None)
    index = f.get("event_index")
    if run is None or index is None or not 0 <= index < len(run["events"]):
        return None
    event = run["events"][index]
    if event.get("type") == "operations":
        return (event.get("metrics") or {}).get(metric)
    return event.get(metric)


def event_of(row, kind):
    """The one event of a kind for a host in a run. Duplicates are ambiguous: none is chosen."""
    found = [e for _, e in row["events"] if e.get("type") == kind]
    return found[0] if len(found) == 1 else None


def operation_event(row):
    return event_of(row, "operations")


def row_label(row):
    """Host name, with the run when the playbook ran more than once for the host."""
    return row["host"] + (" (" + row["run"]["run_id"] + ")" if row["repeated"] else "")


# Worst first: the state a host and check pair shows when several runs disagree.
WORST = ("ERROR", "FAILED", "UNKNOWN", "WARNING", "NOT_RUN", "NOT_RECORDED", "NOT_ASSESSED", "OK", "NA")


def pair_state(m, file, host):
    """One state per planned host and check pair; None when the pair is not in scope."""
    c = m["checks"].get(file)
    if c is None:
        return None
    skip = c["skip_by_host"].get(host)
    if skip:
        return {"key": "SKIPPED", "label": SKIP_REASON.get(skip["reason"], skip["reason"])}
    rows = c["by_host"].get(host)
    if not rows:
        return None
    if len(rows) > 1:
        states = [row_state(r) for r in rows]
        key = min((s["key"] for s in states), key=WORST.index)
        return {"key": key, "label": STATUS.get(key, "Host failed or unreachable") +
                f" (worst of {len(rows)} runs)", "row": None,
                "runs": [{"run_id": r["run"]["run_id"], "state": st["key"], "anchor": r["anchor"]}
                         for r, st in zip(rows, states)]}
    return row_state(rows[0])


def row_state(row):
    """The state of one run for one host."""
    if row["run"].get("not_run"):
        return {"key": "NOT_RUN", "label": "Not run"}
    if row["exec"] and row["exec"].get("execution") == "failed":
        return {"key": "FAILED", "label": "Host failed or unreachable", "row": row}
    key = row["measurement"] if row["measurement"] in STATUS else "UNKNOWN"
    return {"key": key, "label": STATUS[key], "row": row}


def coverage(m):
    """Execution state of every planned host and check pair (from the assessment)."""
    if not m["a"]:
        return None
    counts = dict.fromkeys(("OK", "WARNING", "ERROR", "NOT_RECORDED", "NA", "UNKNOWN", "FAILED", "NOT_RUN",
                            "SKIPPED"), 0)
    for c in m["a"].get("checks", []):
        if c.get("phase") not in ("run", "profile"):
            continue
        if c.get("execution") == "not_run":
            counts["NOT_RUN"] += 1
        elif c.get("execution") == "skipped":
            counts["SKIPPED"] += 1
        elif c.get("execution") == "failed":
            counts["FAILED"] += 1
        elif c.get("measurement_status") == "NOT_RECORDED":
            counts["NOT_RECORDED"] += 1
        else:
            key = c.get("measurement_status")
            counts[key if key in counts else "UNKNOWN"] += 1
    planned = sum(counts.values()) - counts["SKIPPED"]
    return {"counts": counts, "planned": planned,
            "measured": sum(counts[k] for k in ("OK", "WARNING", "ERROR", "NA", "NOT_RECORDED"))}


def highest(a):
    if not a:
        return "unassessed"
    return next((level for level in LEVELS if a["severity_counts"].get(level)), "none")


# ------------------------------------------------------------ field resolution

def run_version(m, run_id):
    run = next((r for r in m["runs"] if r["run_id"] == run_id), None)
    return run.get("metric_contract_version") if run else None


# Per-build memo of registry and policy lookups. build() clears it, so a change
# to the registry or the rules between two builds is always seen.
_MEMO = {}


def _memo(kind, *key):
    return _MEMO.setdefault(kind, {}), (kind,) + key


def presentation(file):
    cache, k = _memo("display", file)
    if k not in cache:
        cache[k] = registry.presentation(file, rules.POLICY_UNITS)
    return cache[k]


def spec_for(file, key, version=None):
    """Registry presentation for one key, or a neutral spec for legacy adapter fields."""
    cache, k = _memo("spec", file, key, version)
    if k not in cache:
        cache[k] = _spec_for(file, key, version)
    return cache[k]


def _spec_for(file, key, version):
    spec = registry.field_spec(file, key, rules.POLICY_UNITS, version)
    if spec:
        return spec
    if (file, key) == rules.HEALTH_ROOT:
        return {"label": "Root filesystem", "unit": "percent", "format": "auto", "policy": "disk", "kind": "percent",
                "declaration": key}
    return None


def value_text(unit, value, levels=()):
    if value is None:
        return ""
    if isinstance(value, list):
        return ", ".join(str(v) for v in value) if value else "None"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if not _number(value) or unit not in registry.UNITS:
        return str(value)
    flat = [x for level in levels for x in (level if isinstance(level, list) else [level])]
    return fmt.value(unit, value, thresholds=flat)


def finding_value_view(m, f):
    """What Requires attention shows for a finding's recorded value, with the report's own levels."""
    value = f["value"]
    if value is None:
        return None
    version = (m["app_checks"][f["application_index"]].get("metric_contract_version")
               if f.get("application_index") is not None and f["application_index"] < len(m["app_checks"])
               else run_version(m, f.get("run_id")))
    spec = spec_for(f.get("check"), f.get("metric"), version) if f.get("check") else None
    unit = spec["unit"] if spec else None
    policy = rules.policy_for(m["a"], f.get("check"), f.get("metric"), version) if m["a"] and f.get("check") else None
    levels = _levels(policy)
    text = value_text(unit, value, levels)
    if levels:
        text += " (thresholds " + " / ".join(value_text(unit, x) if not isinstance(x, list) else
                                             "–".join(value_text(unit, y) for y in x) for x in levels) + ")"
    return {"metric": f["metric"], "value": value, "unit": unit, "text": text, "levels": levels}


# ------------------------------------------------------------ findings

def _tier(rule):
    if re.match(r"(execution|report|profile)\.", rule):
        return 0
    return 2 if re.match(r"(check|measurement)\.", rule) else 1


def _unique(items):
    return list(dict.fromkeys(x for x in items if x))


def finding_anchor(m, f):
    """The measurement a finding points at: its own run when the playbook ran more than once."""
    c = m["checks"].get(f["check"])
    rows = (c or {}).get("by_host", {}).get(f["host"], [])
    own = [r for r in rows if r["run"]["run_id"] == f.get("run_id")]
    if len(own) == 1:
        return own[0]["anchor"]
    return rows[0]["anchor"] if len(rows) == 1 else anchor(f["check"], f["host"])


def finding_groups(m):
    """Findings grouped by rule and severity, most severe first (Requires attention)."""
    groups = {}
    for f in m["findings"]:
        key = (f["severity"], f["rule_id"])
        groups.setdefault(key, {"severity": f["severity"], "rule_id": f["rule_id"],
                                "recommendation": f["recommendation"], "items": []})["items"].append(f)
    ordered = sorted(groups.values(), key=lambda g: (LEVELS.index(g["severity"]), _tier(g["rule_id"]),
                                                     -len(g["items"])))
    # A rule declared by a registered policy carries its own title in the saved assessment.
    declared = {p.get("rule_id"): p.get("title") for p in (rules.policies_for(m["a"]) or {}).values()
                if isinstance(p.get("rule_id"), str) and isinstance(p.get("title"), str) and p.get("title")}
    out = []
    for g in ordered:
        hosts = _unique(f.get("host") for f in g["items"])
        files = _unique(f.get("check") for f in g["items"])
        h = ("Whole run" if files else "Whole report") if not hosts else ", ".join(hosts) if len(hosts) <= 3 \
            else f"{len(hosts)} hosts"
        c = "" if not files else ", ".join(map(check_name, files)) if len(files) <= 2 else f"{len(files)} checks"
        title = "Certificate expired" if g["rule_id"] == "tls.expiry" and g["severity"] == "critical" \
            else RULE_TITLES.get(g["rule_id"]) or declared.get(g["rule_id"]) or g["rule_id"]
        rows = []
        for f in g["items"]:
            phase = f.get("phase")
            goto = (ba_anchor(f.get("host"), f.get("check") or "") if f.get("application_index") is not None
                    else finding_anchor(m, f) if f.get("check") and f.get("host") else None)
            rows.append({"host": f.get("host"), "check": f.get("check"),
                         "check_name": check_name(f["check"]) if f.get("check") else "Report",
                         "phase": phase if phase not in ("run", "report") else None,
                         "value": finding_value_view(m, f), "goto": goto,
                         "source": None if goto else f.get("run_id") or "Profile plan"})
        out.append({"severity": g["severity"], "rule_id": g["rule_id"], "title": title,
                    "where": f"{h} in {c}" if c else h, "recommendation": g["recommendation"],
                    "hosts": hosts, "checks": files, "items": rows,
                    "quiet": g["severity"] not in ("critical", "high", "medium")})
    return out


# ------------------------------------------------------------ results by check

TALLY_ORDER = ("ERROR", "FAILED", "WARNING", "UNKNOWN", "NOT_RUN", "OK", "NOT_RECORDED", "NA", "SKIPPED", "NOT_ASSESSED")


def tally(c):
    counts = Counter("FAILED" if r["exec"] and r["exec"].get("execution") == "failed" else r["measurement"]
                     for r in c["rows"])
    if c["skipped"]:
        counts["SKIPPED"] = len(c["skipped"])
    out = []
    for key in TALLY_ORDER:
        if counts[key]:
            state, word = {"FAILED": ("ERROR", "failed"), "SKIPPED": ("NOT_CONFIGURED", "skipped")}.get(
                key, (key, STATUS.get(key, key)))
            out.append({"state": state, "count": counts[key], "text": f"{counts[key]} {word}"})
    return out


def _withheld(c):
    """Measurements publication withheld for this check (no keys or values are kept)."""
    reasons = Counter(e.get("withheld") for r in c["rows"] for _, e in r["events"]
                      if e.get("type") == "operations" and e.get("withheld"))
    return dict(reasons)


def table_fields(file, rows):
    """Columns of the generic table: registered keys present in the rows, with labels and units."""
    keys = {}
    for r in rows:
        e = operation_event(r)
        for key in sorted((e or {}).get("metrics") or {}):
            spec = spec_for(file, key, r["run"].get("metric_contract_version"))
            if spec and key not in keys:
                keys[key] = spec
    return keys


# Allow-listed adapter events (publication keeps only these fields), passed on
# for the report view's dedicated renderers. Duplicates are ambiguous: none is kept.
RECORD_KEYS = {
    "health": ("root", "warning"),
    "audit": ("kandydaci", "ubuntu_security", "symulacja_upgrade", "symulacja_nieaktualizowane", "hold",
              "held_candidates", "restart"),
    "package_delta": ("preview", "actual", "planned"),
    "maintenance": ("reboot_required", "preview", "reboot_required_before", "rebooted", "reboot_seconds",
                    "services_checked", "failed_before", "failed_after"),
}


def records(m, file, row):
    out = {}
    for kind, keys in RECORD_KEYS.items():
        event = event_of(row, kind)
        if event is not None:
            out[kind] = {k: event.get(k) for k in keys}
    if "health" in out:
        policy = _policy_of(m, file, "root", row["run"].get("metric_contract_version"))
        out["health"]["levels"] = _levels(policy)
        out["health"]["severity"] = severity(policy, out["health"]["root"])
    services = [x["status"] for _, x in row["events"] if x.get("type") == "service" and isinstance(x.get("status"), str)]
    if services:
        out["services"] = services
    return out


def check_block(m, c, long):
    file = c["file"]
    fs = [f for f in m["findings"] if f.get("check") == file and f.get("application_index") is None]
    worst = next((level for level in LEVELS if any(f["severity"] == level for f in fs)), None)
    problem = (any(r["measurement"] not in ("OK", "NA", "NOT_RECORDED", "NOT_ASSESSED") for r in c["rows"])
               or bool(fs) or (not m["assessed"] and len(m["checks"]) <= 3))

    def own(f):
        return not f["rule_id"].startswith("execution.") and f["rule_id"] != "measurement.missing_or_ambiguous"

    urgent = (any(f["severity"] in ("critical", "high") and own(f) for f in fs) or
              any(r["measurement"] in ("ERROR", "UNKNOWN") and not (r["exec"] and r["exec"].get("execution") == "failed")
                  for r in c["rows"]))
    rows = []
    for r in c["rows"]:
        e = operation_event(r)
        state = row_state(r)
        version = r["run"].get("metric_contract_version")
        values = {}
        for key, value in sorted(((e or {}).get("metrics") or {}).items()):
            spec = spec_for(file, key, version)
            if spec:
                policy = _policy_of(m, file, key, version)
                values[key] = {"label": spec["label"], "unit": spec["unit"], "kind": spec.get("kind"),
                               "value": value, "levels": _levels(policy),
                               "direction": (policy or {}).get("direction"), "severity": severity(policy, value),
                               "text": value_text(spec["unit"], value) if value is not None else fmt.NO_DATA}
        kinds = [x.get("type") for _, x in r["events"]]
        rows.append({"host": r["host"], "label": row_label(r), "anchor": r["anchor"], "run_id": r["run"]["run_id"],
                     "repeated": r["repeated"], "ambiguous": r["ambiguous"],
                     "state": state["key"] if state else None, "measurement": r["measurement"],
                     "execution": r["exec"].get("execution") if r["exec"] else None,
                     "status": (e or {}).get("status"), "values": values,
                     "withheld": (e or {}).get("withheld"), "records": records(m, file, r),
                     "unreachable": "unreachable" in kinds,
                     "failed": any(x.get("type") == "failure" and not x.get("ignored") for _, x in r["events"]),
                     "not_run": bool(r["run"].get("not_run")), "note": r["run"].get("note") or ""})
    return {"file": file, "name": check_name(file), "anchor": check_anchor(file), "category": check_category(file),
            "registered": file in registry.CHECKS, "findings": len(fs), "worst": worst, "tally": tally(c),
            "problem": problem, "urgent": urgent, "open": urgent if long else problem,
            "no_status": any(r["measurement"] == "NOT_RECORDED" for r in c["rows"]),
            "notes": _unique(run.get("note") for run in c["runs"]), "withheld": _withheld(c),
            "rows": rows, "skipped": [{"host": s["host"], "reason": SKIP_REASON.get(s["reason"], s["reason"])}
                                      for s in c["skipped"]]}


def results(m):
    long = len(m["checks"]) > 5
    by_cat = {}
    for c in m["checks"].values():
        by_cat.setdefault(check_category(c["file"]), []).append(c)
    out = []
    for cat in CATEGORY_ORDER:
        if cat not in by_cat:
            continue
        out.append({"id": cat, "title": CATEGORY[cat],
                    "before_after": cat == "maintenance" and bool(m["app_checks"]),
                    "checks": [check_block(m, c, long) for c in by_cat[cat] if c["rows"]],
                    "not_configured": [check_name(c["file"]) for c in by_cat[cat] if not c["rows"]]})
    return out


def matrix(m):
    rows = []
    for cat in CATEGORY_ORDER:
        files = [f for f in m["checks"] if check_category(f) == cat]
        for f in files:
            cells = []
            for h in m["hosts"]:
                s = pair_state(m, f, h)
                key = None if s is None else s["key"] if m["assessed"] or s["key"] in ("SKIPPED", "NOT_RUN", "FAILED") \
                    else "NOT_ASSESSED"
                cells.append({"host": h, "state": key,
                              "anchor": s["row"]["anchor"] if s and s.get("row") and not s["row"]["run"].get("not_run")
                              else None, "runs": s.get("runs") if s else None})
            rows.append({"file": f, "name": check_name(f), "category": cat, "cells": cells})
    return {"hosts": m["hosts"], "rows": rows}


# ------------------------------------------------------------ Before/After

# Ordinal states for "worse after maintenance". NA (not applicable) is not on
# this scale: it is never treated as OK, and a change to or from it is not ranked.
RANK = {"OK": 0, "WARNING": 1, "UNKNOWN": 2, "ERROR": 3}


def before_after(m):
    """Pairs of application checks around maintenance, compared only when comparable.

    More than one Before or After record for the same host and check is
    ambiguous: the pair is shown with every record and nothing is compared.
    """
    pairs = {}
    for c in m["app_checks"]:
        p = pairs.setdefault((c["host"], c["playbook"]), {"host": c["host"], "playbook": c["playbook"],
                                                          "Before": [], "After": []})
        p.setdefault(c["phase"], []).append(c)
    out = []
    for p in pairs.values():
        ambiguous = len(p["Before"]) > 1 or len(p["After"]) > 1
        b = p["Before"][0] if len(p["Before"]) == 1 else None
        a = p["After"][0] if len(p["After"]) == 1 else None
        ranked = bool(b and a and b["status"] in RANK and a["status"] in RANK)
        worse = ranked and RANK[a["status"]] > RANK[b["status"]]
        change = ("Ambiguous: more than one record for a phase" if ambiguous
                  else "No After check recorded" if not a else "No Before check recorded" if not b
                  else "Worse after maintenance" if worse
                  else "Unchanged" if a["status"] == b["status"] else "Changed")
        comparable = bool(b and a and not ambiguous and registry.comparable(b, a))
        values = []
        if comparable:
            version = registry.application_version(a)
            for key in sorted(set(b.get("metrics") or {}) & set(a.get("metrics") or {})):
                spec = spec_for(p["playbook"], key, version)
                before, after = b["metrics"][key], a["metrics"][key]
                if not spec or spec["kind"] not in NUMERIC or not (_number(before) and _number(after)):
                    continue
                values.append({"key": key, "label": spec["label"], "unit": spec["unit"], "before": before,
                               "after": after, "delta": after - before,
                               "text": [value_text(spec["unit"], before), value_text(spec["unit"], after)]})
        out.append({"host": p["host"], "playbook": p["playbook"], "name": check_name(p["playbook"]),
                    "anchor": ba_anchor(p["host"], p["playbook"]),
                    "before": b["status"] if b else None, "after": a["status"] if a else None,
                    "records": {"Before": [x["status"] for x in p["Before"]], "After": [x["status"] for x in p["After"]]},
                    "ambiguous": ambiguous, "worse": worse, "change": change,
                    "note": (a or {}).get("note") or (b or {}).get("note") or "",
                    "comparable": comparable,
                    "versions": [registry.application_version(x) if x else None for x in (b, a)],
                    "values": values,
                    "not_compared": None if comparable or not (b and a) else
                    "Recorded under different metric contract versions" if registry.application_version(b)
                    != registry.application_version(a) else "Measurements not valid for comparison"})
    # "All After checks passed" only when every pair has exactly one After record and it is OK.
    after_ok = sum(1 for p in out if p["after"] == "OK")
    missing_after = sum(1 for p in out if not p["records"]["After"])
    return {"pairs": out, "after_ok": after_ok, "missing_after": missing_after,
            "all_after_ok": bool(out) and after_ok == len(out)}


# ------------------------------------------------------------ units

def family(unit):
    """The unit values convert into before they are aggregated or compared.

    Units on one ladder (bytes to GiB, ms to d) share a base: values are
    converted to it. Every other unit is its own family: B/s and bit/s, or a
    count and a percentage, are never mixed.
    """
    u = registry.UNITS.get(unit)
    if u is None:
        return None
    if u.ladder:
        for name, candidate in registry.UNITS.items():
            if candidate.ladder == u.ladder and candidate.base == 1:
                return name
    return unit


def to_family(unit, value):
    """The value in its family's base unit (a number), or None when it is not a number."""
    if not _number(value):
        return None
    u = registry.UNITS.get(unit)
    return value * u.base if u is not None and u.ladder else value


def normalise(records, target=None):
    """Records with numeric values in one common unit, and those that cannot be converted.

    ``target`` is the declared unit; without it the first record's unit is used.
    Returns (unit, converted records, excluded records).
    """
    numeric = [r for r in records if r["value"] is not None and r["unit"]]
    target = target or next((r["unit"] for r in numeric), None)
    if all(r["unit"] == target for r in numeric):  # the usual case: nothing to convert
        return target, [{**r, "recorded": [r["value"], r["unit"]]} for r in numeric], []
    base = family(target)
    same, excluded = [], []
    for r in numeric:
        if family(r["unit"]) == base:
            same.append({**r, "value": to_family(r["unit"], r["value"]) if _number(r["value"]) else r["value"],
                         "unit": base, "recorded": [r["value"], r["unit"]]})
        else:
            excluded.append(r)
    return base, same, excluded


def convert_policy(policy, unit):
    """A stored policy with its levels in ``unit``'s family base, for values converted by normalise()."""
    if not policy or family(unit) == unit:
        return policy
    def conv(level):
        return [to_family(unit, x) for x in level] if isinstance(level, list) else to_family(unit, level)
    return {**policy, **{k: conv(policy[k]) for k in ("warning", "high", "critical") if policy.get(k) is not None}}


def recorded(r):
    """The value as recorded, in its own unit (what stored levels apply to)."""
    return r["recorded"][0] if "recorded" in r else r["value"]


def _policy_of(m, file, key, version):
    if not m["a"]:
        return None
    cache, k = _memo("policy", id(m["a"]), file, key, version)
    if k not in cache:
        cache[k] = rules.policy_for(m["a"], file, key, version)
    return cache[k]


# ------------------------------------------------------------ ranking

def _distance(policy, value):
    """How far a value lies outside the innermost range of an outside_range policy (negative inside)."""
    low, high = policy["warning"] if policy.get("warning") else policy.get("high") or policy.get("critical")
    return max(low - value, value - high)


def rank_key(policy):
    """Sort key putting the worst value first, following the stored policy's direction."""
    direction = (policy or {}).get("direction")
    if direction == "lower_is_worse":
        return lambda r: (r["value"], r["label"])
    if direction == "outside_range":
        return lambda r: (-_distance(policy, r["value"]), r["label"])
    return lambda r: (-r["value"], r["label"])


RANK_ORDER = {"lower_is_worse": "lowest", "outside_range": "furthest outside the range", "higher_is_worse": "highest"}


# ------------------------------------------------------------ statistics

def _above_terms(assessed):
    """How an "above" count reads: its direction, the warning level when all values share it, and its subject.

    The stat key stays "above" (a registry contract); what it counts follows each stored policy:
    at or above the warning level, at or below it, or outside the warning range.
    """
    directions = {r["policy"].get("direction") for r in assessed}
    direction = directions.pop() if len(directions) == 1 else None
    warnings = {(json.dumps(r["policy"].get("warning")), (r.get("recorded") or [None, r.get("unit")])[1])
                for r in assessed}
    warning = None
    if len(warnings) == 1 and direction:
        bound, unit = next(iter(warnings))
        bound = json.loads(bound)
        if bound is not None:
            warning = (" to ".join(fmt.value(unit, b) for b in bound) if direction == "outside_range"
                       else fmt.value(unit, bound))
    one_per_host = len({r["host"] for r in assessed}) == len(assessed)
    return {"direction": direction, "warning": warning, "subject": "hosts" if one_per_host else "values"}


def statistic(m, file, field_key, stat, records, unit=None):
    """One statistic over recorded values. Missing values are listed, never counted as zero.

    Numeric values are converted to one unit first; values of another unit
    family are listed under ``excluded`` and left out of the result.
    """
    missing = sorted({r["host"] for r in records if r["value"] is None})
    present = [r for r in records if r["value"] is not None]
    excluded = []
    if unit in registry.UNITS and registry.UNITS[unit].kinds & NUMERIC:
        unit, present, excluded = normalise(present, unit)
    values = [r["value"] for r in present]
    numbers = [v for v in values if _number(v)]
    result, text, extra = None, fmt.NO_DATA, {}
    if stat in ("min", "max", "mean", "sum") and numbers:
        result = {"min": min, "max": max, "sum": sum, "mean": lambda xs: sum(xs) / len(xs)}[stat](numbers)
        text = fmt.value(unit, result)
    elif stat == "above":
        # Three separate counts: values judged against a stored level, values
        # with no stored level (not assessed), and hosts with no value at all.
        assessed = [r for r in present if r["policy"] and _number(r["value"])]
        flagged = [r for r in assessed if severity(r["policy"], recorded(r))]
        unassessed = [r for r in present if r not in assessed]
        result = len(flagged) if assessed else None
        extra = {"flagged": len(flagged), "assessed": len(assessed), "unassessed": len(unassessed),
                 "missing_count": len(missing), **_above_terms(assessed)}
        text = f"{len(flagged)} of {len(assessed)}" if assessed else "Not assessed"
        if assessed and unassessed:
            text += f", {len(unassessed)} not assessed"
    elif stat in ("earliest", "latest") and values:
        result = (min if stat == "earliest" else max)(values, key=lambda v: _moment(v) or dt.datetime.max)
        text = fmt.value(unit, result)
    elif stat == "count" and values:
        result = sum(len(v) if isinstance(v, list) else 1 for v in values)
        text = str(result)
    elif stat in ("count_true", "count_false") and values:
        result = sum(1 for v in values if v is (stat == "count_true"))
        text = f"{result} of {len(values)}"
    elif stat == "count_by_value" and values:
        result = dict(Counter(map(str, values)))
        text = ", ".join(f"{k} {n}" for k, n in sorted(result.items()))
    elif stat == "distinct" and values:
        result = len(set(map(str, values)))
        text = str(result)
    return {"field": field_key, "stat": stat, "value": result, "text": text, "unit": unit,
            "hosts": len({r["host"] for r in present}), "missing": missing,
            "excluded": sorted({r["host"] for r in excluded}), **extra}


# ------------------------------------------------------------ chart data from the registry

def _records(m, file, declaration, pattern):
    """Every recorded value of one declared field: per host and run, and per key for patterns.

    Rows that did not deliver a measurement are returned with value None and
    their state, so charts list them as missing instead of drawing zero. A
    host with duplicate events in one run is ambiguous and listed as missing;
    a playbook run more than once for a host gives one row per run.
    """
    c = m["checks"].get(file)
    out = []
    if c is None:
        return out
    operations = file in registry.CHECKS and registry.CHECKS[file].adapter == "operations"
    for r in c["rows"]:
        state = row_state(r)["key"]
        base = {"host": r["host"], "label": row_label(r), "run_id": r["run"]["run_id"], "goto": r["anchor"],
                "state": state}
        e = operation_event(r) if operations else event_of(r, "health")
        version = r["run"].get("metric_contract_version")
        if e is None or e.get("withheld") or e.get("status") == "NA":
            if not e or e.get("status") != "NA":
                out.append({**base, "key": None, "value": None, "unit": None, "policy": None,
                            "reason": "ambiguous" if r["ambiguous"] else "withheld" if e else "missing"})
            continue
        metrics = e.get("metrics") if e.get("type") == "operations" else {"root": e.get("root")}
        found = False
        for key, value in sorted((metrics or {}).items()):
            spec = spec_for(file, key, version)
            if not spec or spec["declaration"] != declaration:
                continue
            found = True
            item = registry.pattern_match(declaration, key) if pattern else None
            numeric = spec["kind"] in NUMERIC
            out.append({**base, "label": base["label"] + (" " + item if pattern else ""), "key": key, "item": item,
                        "value": value if not numeric or _number(value) else None, "unit": spec["unit"],
                        "kind": spec["kind"], "policy": _policy_of(m, file, key, version)})
        if not found and not pattern:
            out.append({**base, "key": None, "value": None, "unit": None, "policy": None, "reason": "missing"})
    return out


def _cap_note(shown, total, what, order):
    return {"shown": shown, "total": total, "what": what, "order": order,
            "text": f"Showing the {shown} {order} of {total} {what}. The data table lists all {total}."} \
        if total > shown else None


def _histogram(unit, rows):
    values = [r["value"] for r in rows]
    if unit == "percent":
        width, start, count = 5, 0, 20
    else:
        low, high = min(values), max(values)
        width = max(1, math.ceil((high - low) / 10)) if high > low else 1
        start, count = math.floor(low), 10
    bins = []
    for i in range(count):
        a = start + i * width
        items = [r for r in rows if min(count - 1, math.floor((r["value"] - start) / width)) == i]
        if items:
            bins.append({"from": a, "to": a + width, "count": len(items), "labels": [r["label"] for r in items],
                         "hosts": [r["host"] for r in items],
                         "text": f"{fmt.number(a)}–{fmt.number(a + width)}" + ("%" if unit == "percent" else "")})
    return bins


AGAINST = {
    "higher_is_worse": {None: "Below thresholds", "medium": "Above warning threshold",
                        "high": "Above high threshold", "critical": "Above critical threshold"},
    "lower_is_worse": {None: "Above thresholds", "medium": "Below warning threshold",
                       "high": "Below high threshold", "critical": "Below critical threshold"},
    "outside_range": {None: "Within range", "medium": "Outside warning range",
                      "high": "Outside high range", "critical": "Outside critical range"},
}


def field_label(field, unit):
    """A column or tile label: the declared label without its per-key placeholder."""
    text = registry.PLACEHOLDER.sub("", field.label).strip() if field else ""
    return text or registry.UNITS[unit].dimension.capitalize() if unit in registry.UNITS else text


def categorical(field, unit):
    """True for fields whose values are categories (bool, enum, status, text), never ranked as numbers."""
    u = registry.UNITS.get(field.unit if field and field.unit else unit)
    return u is not None and not (u.kinds & NUMERIC)


def value_word(field, value):
    """The shown word for a category value: the declared label, Yes and No for bool, else the value."""
    labels = dict(field.labels) if field else {}
    if value in labels:
        return labels[value]
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value)


def category_chart(figure, field, records):
    """A state grid or stacked count of category values. Rows keep host order; no numeric sort."""
    rows = [r for r in records if r["value"] is not None]
    declared = [v for v, _ in field.labels] if field else []
    seen = list(dict.fromkeys(r["value"] for r in rows))
    order = [v for v in declared if v in seen] + sorted((v for v in seen if v not in declared), key=str)
    counts = Counter(r["value"] for r in rows)
    ordered = sorted(rows, key=lambda r: (order.index(r["value"]), r["label"]))
    shown = ordered[:CAP]
    figure.update(
        categories=[{"value": v, "label": value_word(field, v), "count": counts[v]} for v in order],
        rows=[{"label": r["label"], "host": r["host"], "item": r.get("item"), "value": r["value"],
               "text": value_word(field, r["value"]), "goto": r["goto"], "severity": None} for r in ordered],
        shown=len(shown), cap=_cap_note(len(shown), len(ordered), figure["what"], "grouped by value"), axis=None,
        bands=None,
        table={"head": [("Host and item" if figure["pattern"] else "Host"), field_label(field, figure["unit"])],
               "rows": [[r["label"], value_word(field, r["value"])] for r in ordered]})
    figure["empty"] = not rows
    return figure


def registry_chart(m, file, chart, field):
    """Chart data for one declared chart: rows, order, cap, bands and missing values."""
    pattern = field is not None and chart.field in dict(registry.history(registry.CHECKS[file])[1])
    records = _records(m, file, chart.field, pattern)
    missing = [{"host": r["host"], "label": r["label"], "state": r["state"], "reason": r.get("reason")}
               for r in records if r["value"] is None]
    declared_unit = field.unit if field and field.unit else next((r["unit"] for r in records if r["unit"]), None)
    what = "mounts" if pattern and declared_unit == "percent" else "endpoints" if pattern else "hosts"
    figure = {"check": file, "check_name": check_name(file), "type": chart.type, "field": chart.field,
              "title": chart.question, "unit": declared_unit, "label": field.label if field else chart.field,
              "policy": None, "direction": None, "bands": None, "missing": missing, "pattern": pattern,
              "what": what, "excluded": []}
    if categorical(field, declared_unit):
        return category_chart(figure, field, records)
    unit, rows, excluded = normalise(records, declared_unit)
    rows = [r for r in rows if _number(r["value"])]
    figure["unit"] = unit
    figure["excluded"] = [{"host": r["host"], "label": r["label"], "unit": r["unit"]} for r in excluded]
    policy = next((r["policy"] for r in rows if r["policy"]), None)
    if unit != declared_unit:
        policy = convert_policy(policy, declared_unit)  # levels follow the values into the common unit
    figure.update(policy=policy["name"] if policy else None, direction=policy.get("direction") if policy else None,
                  bands=_levels(policy) if policy else None)
    ordered = sorted(rows, key=rank_key(policy))
    if chart.type == "histogram":
        bins = _histogram(unit, rows) if rows else []
        figure.update(bins=bins, rows=[], cap=None, axis=fmt.axis(unit, [r["value"] for r in rows]) if rows else None,
                      table={"head": ["Usage" if unit == "percent" else "Range", what.capitalize(), "Which"],
                             "rows": [[b["text"], b["count"], ", ".join(b["labels"])] for b in bins]})
    else:
        shown = ordered[:CAP]
        texts = fmt.column(unit, [r["value"] for r in ordered], field=field, thresholds=[
            x for level in (_levels(policy) if policy else []) for x in (level if isinstance(level, list) else [level])])
        declared = bool(field and field.policy)
        against = [(AGAINST[r["policy"]["direction"]][severity(r["policy"], recorded(r))] if r["policy"]
                    else "Not assessed") for r in ordered] if declared else None
        figure.update(rows=[{"label": r["label"], "host": r["host"], "item": r.get("item"), "value": r["value"],
                             "text": t, "goto": r["goto"], "run_id": r["run_id"],
                             "severity": severity(r["policy"], recorded(r))} for r, t in zip(ordered, texts)],
                      shown=len(shown),
                      cap=_cap_note(len(shown), len(ordered), what,
                                    "closest to expiry" if unit == "days_remaining" and policy
                                    else RANK_ORDER.get((policy or {}).get("direction"), "highest")),
                      axis=fmt.axis(unit, [r["value"] for r in rows]) if rows else None,
                      table={"head": [("Host and " + ("mount" if what == "mounts" else "endpoint")) if pattern
                                      else "Host", field_label(field, unit) if field else chart.field]
                             + (["Against thresholds"] if declared else []),
                             "rows": [[r["label"], t] + ([against[i]] if declared else [])
                                      for i, (r, t) in enumerate(zip(ordered, texts))]})
    figure["empty"] = not rows
    return figure


def default_charts(m, file):
    """Kind-based neutral charts for a registered check without a display block.

    Only fixed fields whose unit is a measured quantity (percent, capacity,
    duration and the like) recorded on at least two hosts: a plain count such
    as an HTTP status code stays in the table unless a display declares a
    chart. No bands, no warning colours, at most MAX_CHARTS per check.
    """
    check = registry.CHECKS.get(file)
    if check is None or check.adapter != "operations" or presentation(file):
        return []
    out = []
    for key, kind in check.fields:
        if kind not in NUMERIC or len(out) >= registry.MAX_CHARTS:
            continue
        records = [r for r in _records(m, file, key, False) if r["value"] is not None]
        unit = registry.UNITS.get(registry.default_unit(kind, key))
        if len({r["host"] for r in records}) < 2 or unit is None or unit.dimension not in MEASURE_DIMENSIONS:
            continue
        chart = registry.Chart("bar", key, "How does " + key + " compare across hosts?")
        figure = registry_chart(m, file, chart, None)
        figure.update(default=True, policy=None, direction=None, bands=None)
        for row in figure["rows"]:
            row["severity"] = None
        out.append(figure)
    return out


def check_statistics(m, file):
    d = presentation(file)
    if not d:
        return []
    fields = dict(d.fields)
    patterns = registry.history(registry.CHECKS[file])[1]
    return [statistic(m, file, s.field, s.stat, [r for r in _records(m, file, s.field, s.field in patterns)
                                                 if r["value"] is not None or r["key"] is None],
                      unit=fields[s.field].unit)
            | {"label": field_label(fields[s.field], fields[s.field].unit), "check": file} for s in d.stats]


# ------------------------------------------------------------ visual summary

def _state_counts(m, hosts, files):
    out = {h: Counter() for h in hosts}
    for f in files:
        for h in hosts:
            s = pair_state(m, f, h)
            if s and s["key"] != "SKIPPED":
                out[h][s["key"] if m["assessed"] else "NOT_ASSESSED"] += 1
    return out


def _state_series(cats, counts):
    keys = [(k, label) for k, label in STATE_ORDER if any(counts[x][k] for x in cats)]
    series = [{"key": k, "name": label, "data": [counts[x][k] for x in cats]} for k, label in keys]
    return keys, series, [sum(counts[x].values()) for x in cats]


def _by_host(findings):
    """Findings per host, so a host filter can recount a slice; findings with no host are under ""."""
    return dict(Counter(f.get("host") or "" for f in findings))


def findings_figures(m):
    if not m["assessed"] or not m["findings"]:
        return []
    fs = m["findings"]
    figs = []
    if len(fs) >= 3:
        items = [{"level": level, "name": LEVEL_LABEL[level], "value": sum(f["severity"] == level for f in fs),
                  "hosts": _by_host(f for f in fs if f["severity"] == level)}
                 for level in LEVELS]
        items = [i for i in items if i["value"]]
        figs.append({"title": "How severe are the findings?", "type": "donut", "items": items,
                     "table": {"head": ["Severity", "Findings"], "rows": [[i["name"], i["value"]] for i in items]}})
    areas = {check_category(f["check"]) if f.get("check") else "" for f in fs}
    if len(fs) >= 3 and len(areas) >= 2:
        area = lambda f: CATEGORY[check_category(f["check"])] if f.get("check") else "Whole run or report"  # noqa: E731
        by = Counter(area(f) for f in fs)
        names = [n for n, _ in sorted(by.items(), key=lambda x: -x[1])]
        if len(names) > 5:
            names = names[:4] + ["Other areas"]
        group = lambda f: area(f) if area(f) in names else "Other areas"  # noqa: E731
        # Areas exclude each other: every finding has one check, so each is counted in exactly one slice.
        items = [{"name": n, "value": sum(1 for f in fs if group(f) == n),
                  "hosts": _by_host(f for f in fs if group(f) == n)} for n in names]
        figs.append({"title": "Which areas do the findings come from?", "type": "pie", "items": items,
                     "table": {"head": ["Area", "Findings"], "rows": [[i["name"], i["value"]] for i in items]}})
    finding_hosts = {f["host"] for f in fs if f.get("host")}
    if len(finding_hosts) >= 2:
        every = [h for h in m["hosts"] if h in finding_hosts]
        count = Counter(f["host"] for f in fs if f.get("host"))
        hosts = sorted(every, key=lambda h: (-count[h], h))[:CAP] if len(every) > CAP else every
        levels = [level for level in LEVELS if any(f["severity"] == level and f.get("host") in every for f in fs)]
        tally_ = Counter((f.get("host"), f["severity"]) for f in fs)
        per = {(h, level): tally_[h, level] for h in every for level in levels}
        figs.append({"title": "Which hosts carry the findings?", "type": "stacked", "categories": hosts,
                     "series": [{"level": level, "name": LEVEL_LABEL[level], "data": [per[h, level] for h in hosts]}
                                for level in levels],
                     "totals": [count[h] for h in hosts],
                     "cap": _cap_note(len(hosts), len(every), "hosts with findings", "with the most findings"),
                     "table": {"head": ["Host"] + [LEVEL_LABEL[x] for x in levels] + ["Total"],
                               "rows": [[h] + [per[h, x] for x in levels] + [count[h]] for h in every]}})
    return figs


def results_figures(m):
    files = [f for f, c in m["checks"].items() if c["rows"]]
    if not files:
        return []
    distinct = {s["key"] for f in files for h in m["hosts"] for s in [pair_state(m, f, h)]
                if s and s["key"] != "SKIPPED"}
    if len(distinct) < 2:
        return []
    figs = []
    if len(m["hosts"]) >= 2:
        counts = _state_counts(m, m["hosts"], files)
        shown = [h for h in m["hosts"] if counts[h]]
        keys, series, totals = _state_series(shown, counts)
        figs.append({"title": "What did each host return?", "type": "stacked", "categories": shown, "series": series,
                     "totals": totals,
                     "table": {"head": ["Host"] + [label for _, label in keys] + ["Pairs"],
                               "rows": [[h] + [counts[h][k] for k, _ in keys] + [t] for h, t in zip(shown, totals)]}})
    if len(files) >= 2:
        per = {}
        for f in files:
            per[f] = Counter()
            for h in m["hosts"]:
                s = pair_state(m, f, h)
                if s and s["key"] != "SKIPPED":
                    per[f][s["key"] if m["assessed"] else "NOT_ASSESSED"] += 1
        shown = [f for f in files if per[f]]
        keys, series, totals = _state_series(shown, per)
        # One state per planned pair: (check, host, state) lets a host filter recount without adding categories up.
        pairs = [[i, h, s["key"] if m["assessed"] else "NOT_ASSESSED"] for i, f in enumerate(shown) for h in m["hosts"]
                 for s in [pair_state(m, f, h)] if s and s["key"] != "SKIPPED"]
        figs.append({"title": "What did each check return?", "type": "stacked",
                     "categories": [check_name(f) for f in shown], "anchors": [check_anchor(f) for f in shown],
                     "series": series, "totals": totals, "pairs": pairs,
                     "table": {"head": ["Check"] + [label for _, label in keys] + ["Hosts"],
                               "rows": [[check_name(f)] + [per[f][k] for k, _ in keys] + [t]
                                        for f, t in zip(shown, totals)]}})
    return figs


def execution_events_figure(m):
    events = {}
    for run in m["runs"]:
        for e in run["events"]:
            if e.get("type") in ("failure", "unreachable") and e.get("host"):
                events.setdefault(e["host"], Counter())[e["type"]] += 1
    if not events:
        return None
    hosts = sorted(events)
    return {"title": "Which hosts failed during execution?", "type": "stacked", "categories": hosts,
            "series": [s for s in ({"name": "Unreachable", "data": [events[h]["unreachable"] for h in hosts]},
                                   {"name": "Task failure", "data": [events[h]["failure"] for h in hosts]})
                       if any(s["data"])],
            "table": {"head": ["Host", "Unreachable", "Task failure"],
                      "rows": [[h, events[h]["unreachable"], events[h]["failure"]] for h in hosts]}}


BA_WORD = {"OK": "OK", "WARNING": "Warning", "UNKNOWN": "Unknown", "ERROR": "Error", "NA": "Not applicable"}


def before_after_figures(m, ba):
    if not ba["pairs"]:
        return []

    def word(status, records):
        if len(records) > 1:
            return "Ambiguous"
        return BA_WORD.get(status, "Unknown") if status else None

    rows = [{"name": f"{p['name']}, {p['host']}", "before": word(p["before"], p["records"]["Before"]),
             "after": word(p["after"], p["records"]["After"]), "note": p["note"], "goto": p["anchor"],
             "host": p["host"],
             # Only states on the ordinal scale are drawn; Not applicable and Ambiguous are listed, not placed.
             "plotted": [x in RANK for x in (p["before"], p["after"])] if not p["ambiguous"] else [False, False]}
            for p in ba["pairs"]]
    figs = [{"title": "Did application checks change after maintenance?", "type": "dumbbell",
             "scale": ["OK", "Warning", "Unknown", "Error"], "rows": rows,
             "table": {"head": ["Application check", "Before", "After", "Note"],
                       "rows": [[r["name"], r["before"] or "Not recorded", r["after"] or "Not recorded", r["note"]]
                                for r in rows]}}]
    # Measured quantities that changed between the phases: one chart per unit
    # family, values converted to its base unit (ms and s together, never B/s with bit/s).
    by_family = {}
    for p in ba["pairs"]:
        for v in p["values"]:
            unit = registry.UNITS.get(v["unit"])
            if unit is None or unit.dimension not in MEASURE_DIMENSIONS or v["before"] == v["after"]:
                continue
            base = family(v["unit"])
            by_family.setdefault(base, []).append({
                "name": f"{v['label']}, {p['name']}, {p['host']}", "host": p["host"], "key": v["key"], "unit": base,
                "recorded_unit": v["unit"], "before": to_family(v["unit"], v["before"]),
                "after": to_family(v["unit"], v["after"]), "goto": p["anchor"], "text": v["text"]})
    dimensions = Counter(registry.UNITS[base].dimension for base in by_family)
    for base, items in by_family.items():
        dimension = registry.UNITS[base].dimension
        what = dimension if dimensions[dimension] == 1 else f"{dimension} ({base})"
        figs.append({"title": f"Did the measured {what} change across the maintenance?", "type": "dumbbell",
                     "dimension": dimension, "unit": base, "rows": items,
                     "table": {"head": ["Measurement", "Before", "After"],
                               "rows": [[i["name"]] + i["text"] for i in items]}})
    return figs


def _timed(run):
    """A run with a parseable start and finish, the finish not before the start: it can be drawn."""
    start, end = _moment(run.get("started")), _moment(run.get("finished"))
    return start is not None and end is not None and end >= start


def timeline(m):
    """Executions on one time axis. A run without a usable start and finish is named, never placed."""
    timed = [r for r in m["runs"] if _timed(r)]
    if not timed:
        return None
    target = m["report"].get("target") or ""
    rows = [{"name": f"{r['run_id']} {check_name(r['file'])}" + (", " + r["target"] if r.get("target") and
                                                                 r["target"] != target else ""),
             "start": r["started"], "end": r["finished"], "rc": r["rc"], "goto": "run-" + r["run_id"]}
            for r in timed]
    untimed = [r for r in m["runs"] if not _timed(r)]
    return {"title": "How long did each execution take?", "type": "timeline", "rows": rows,
            "table": {"head": ["Run", "Started", "Finished", "Duration", "Exit code"],
                      "rows": [[r["name"], when(r["start"])["time"], when(r["end"])["time"],
                                duration_between(r["start"], r["end"]), r["rc"]] for r in rows]},
            "not_drawn": [f"{r['run_id']} {check_name(r['file'])}" for r in untimed]}


def primary_group(m):
    if m["profile"]:
        return PRIMARY.get(m["profile"].get("id"), "results")
    if m["app_checks"]:
        return "maintenance"
    first = next(iter(m["checks"]), None)
    return CAT_GROUP.get(check_category(first), "results") if first else "results"


def visual_summary(m, ba):
    figures = {gid: [] for gid, _ in GROUPS}
    tiles = {gid: [] for gid, _ in GROUPS}
    figures["findings"] = findings_figures(m)
    figures["results"] = results_figures(m)
    # Registry-driven charts, in report order, grouped by the check's area.
    has_extended = False
    for file, c in m["checks"].items():
        check = registry.CHECKS.get(file)
        if check is None or not c["rows"]:
            continue
        group = CAT_GROUP.get(check.category, "results")
        d = presentation(file)
        if d:
            fields = dict(d.fields)
            built = [registry_chart(m, file, chart, fields.get(chart.field)) for chart in d.charts]
            built = [f for f in built if not f["empty"]]
            figures[group].extend(built)
            tiles[group].extend(s for s in check_statistics(m, file) if s["hosts"] or s["missing"])
            has_extended |= file == "diagnostyka-rozszerzona.yml" and bool(built)
        else:
            figures["other"].extend(default_charts(m, file))
    # Legacy health callback: root filesystem use, when no extended diagnostics are charted.
    legacy = m["checks"].get("diagnostyka.yml")
    if not has_extended and legacy and any(event_of(r, "health") for r in legacy["rows"]):
        chart = registry.Chart("bullet", "root", "How full is the root filesystem?")
        figure = registry_chart(m, "diagnostyka.yml", chart,
                                registry.Field("Root filesystem", "percent", policy="disk"))
        if not figure["empty"]:
            figures["resources"].insert(0, figure)
    events = execution_events_figure(m)
    if events:
        figures["security"].append(events)
    figures["maintenance"].extend(before_after_figures(m, ba))
    groups = [{"id": gid, "title": title, "figures": figures[gid], "tiles": tiles[gid]}
              for gid, title in GROUPS if figures[gid] or tiles[gid]]
    if not groups:
        return {"groups": [], "count": 0}
    primary = primary_group(m)
    opened = {"findings", primary}
    if not any(g["id"] in opened for g in groups):
        opened.add(groups[0]["id"])
    for g in groups:
        g["open"] = g["id"] in opened
    return {"groups": groups, "count": sum(len(g["figures"]) for g in groups)}


# ------------------------------------------------------------ the page

def report_kind(m):
    r = m["report"]
    if m["profile"]:
        pid = m["profile"].get("id") or ""
        return PROFILE_KIND.get(pid, "Custom profile" if pid.startswith("custom-") else "Profile")
    if m["legacy"]:
        return "Legacy report"
    if r.get("application_checks"):
        return "Maintenance with application checks"
    if any((registry.CHECKS.get(run["file"]) or registry.Check("", "")).controlled for run in m["runs"]):
        return "Maintenance"
    return "Single check"


def verdict(m, groups):
    a = m["a"]
    cov = coverage(m)
    total = sum(a["severity_counts"].get(level, 0) for level in LEVELS) if a else 0
    parts = []
    if cov:
        n = cov["counts"]
        parts = [p for p in (("ok", n["OK"], "OK"), ("warn", n["WARNING"], "Warning"), ("err", n["ERROR"], "Error"),
                             ("notrec", n["NOT_RECORDED"], "Recorded, no producer status"),
                             ("na", n["NA"], "Not applicable"), ("unk", n["UNKNOWN"] + n["FAILED"], "Unknown or failed"),
                             ("notrun", n["NOT_RUN"], "Not run")) if p[1]]
    troubled = sorted({e["host"] for run in m["runs"] for e in run["events"]
                       if e.get("type") in ("failure", "unreachable") and e.get("host")})
    return {"assessed": m["assessed"], "total": total, "groups": groups, "highest": highest(a),
            "severity_counts": [[level, a["severity_counts"][level]] for level in LEVELS
                                if a and a["severity_counts"].get(level)],
            "status": REPORT_STATUS.get(m["report"].get("status"), "UNKNOWN"), "coverage": cov,
            "coverage_parts": [{"kind": k, "count": c, "label": label} for k, c, label in parts],
            "skipped": cov["counts"]["SKIPPED"] if cov else 0,
            "hosts": len(m["hosts"]), "troubled_hosts": troubled}


def coverage_section(m):
    profile = m["profile"]
    skipped = {}
    for s in (profile or {}).get("skipped", []):
        skipped.setdefault(s["reason"], []).append({"check": s["check"], "name": check_name(s["check"]),
                                                    "host": s["host"]})
    return {"profile": {k: profile.get(k) for k in ("id", "title", "version", "expected_hosts", "checks",
                                                    "uncovered_hosts", "refreshes_apt_metadata")} if profile else None,
            "skipped": [{"reason": SKIP_REASON.get(r, r), "items": items} for r, items in skipped.items()],
            "not_run": [{"check": check_name(r["file"]), "target": r.get("target"), "note": r.get("note")}
                        for r in m["runs"] if r.get("not_run")]}


def execution(m):
    runs = []
    for r in m["runs"]:
        hosts = r.get("expected_hosts") or list(r["stats"] or {})
        runs.append({"run_id": r["run_id"], "check": check_name(r["file"]), "target": r.get("target"),
                     "hosts": len(hosts) or None, "started": when(r["started"])["time"] if r.get("started") else None,
                     "duration": duration_between(r.get("started"), r.get("finished")) if r.get("started") else None,
                     "rc": r["rc"], "note": r.get("note") or "",
                     "metric_contract_version": r.get("metric_contract_version")})
    report = m["report"]
    return {"started": when(report.get("started")), "finished": when(report.get("finished")),
            "duration": duration_between(report.get("started"), report.get("finished")),
            "schema_version": report.get("schema_version"), "rules_version": m["rules_version"],
            "contract_versions": sorted({r["metric_contract_version"] for r in runs if r["metric_contract_version"]}),
            "maintenance_attempted": report.get("maintenance_attempted"),
            "runs": runs, "nonzero_exits": sum(1 for r in runs if r["rc"]), "timeline": timeline(m),
            "recap": [{"run_id": r["run_id"], "host": h, **{k: s.get(k) for k in (
                "ok", "changed", "failures", "unreachable", "skipped", "rescued", "ignored")}}
                      for r in m["runs"] for h, s in (r["stats"] or {}).items()]}


def build(report):
    """The complete view model of one published report. Never recalculates its assessment."""
    _MEMO.clear()
    m = model(report)
    groups = finding_groups(m)
    ba = before_after(m)
    title = report_title(report.get("title"))
    return {
        "report_id": report.get("report_id"), "title": title,
        "stored_title": report.get("title") if title != report.get("title") else None,
        "kind": report_kind(m), "target": report.get("target"), "legacy": m["legacy"],
        "assessed": m["assessed"], "rules_version": m["rules_version"], "hosts": m["hosts"],
        "checks": len(m["checks"]), "withheld": report.get("withheld", {}),
        "verdict": verdict(m, len(groups)),
        "findings": {"groups": groups, "severity_counts": dict((m["a"] or {}).get("severity_counts", {}))},
        "results": results(m), "before_after": ba, "matrix": matrix(m),
        "coverage": coverage_section(m), "execution": execution(m), "summary": visual_summary(m, ba),
    }
