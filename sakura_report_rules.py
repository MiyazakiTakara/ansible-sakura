"""Deterministic, advisory findings over the versioned report (RF-03).

Producer outcome, execution quality and risk severity are different concepts.
Never authorize maintenance or change the legacy status/mail policy here.
"""
from collections import Counter
from dataclasses import dataclass
import logging
import math
from types import MappingProxyType

from sakura_report_registry import CHECKS, STATES, UNITS, field_spec, registry_errors, validate_operation

LOG = logging.getLogger("sakura.reports.rules")
LOG.addHandler(logging.NullHandler())

VERSION = 4
LEVELS = ("critical", "high", "medium", "low", "info")
DIRECTIONS = ("higher_is_worse", "lower_is_worse", "outside_range")


@dataclass(frozen=True)
class Policy:
    """A declared threshold policy (ADR 0001). Thresholds and direction come only from here.

    higher_is_worse: value >= warning is medium, >= high is high, >= critical is critical;
                     the levels must rise strictly.
    lower_is_worse:  value <= warning is medium, <= high is high, <= critical is critical;
                     the levels must fall strictly.
    outside_range:   levels are (low, high) ranges of acceptable values; outside warning is
                     medium, outside high is high, outside critical is critical. Each range
                     must lie inside the next one (warning within high within critical).
    warning and high are required; critical is optional. policy_errors() enforces this.
    """
    name: str
    unit: str
    direction: str
    warning: object
    high: object
    critical: object = None
    rule_id: str = ""
    title: str = ""
    recommendation: str = ""

    def public(self):
        return {"name": self.name, "unit": self.unit, "direction": self.direction,
                "warning": list(self.warning) if isinstance(self.warning, tuple) else self.warning,
                "high": list(self.high) if isinstance(self.high, tuple) else self.high,
                "critical": list(self.critical) if isinstance(self.critical, tuple) else self.critical,
                "rule_id": self.rule_id, "title": self.title}


# Values unchanged since rules v1 (git: ce0c8e9, 3992aa5, 838c6c4).
_POLICIES = {p.name: p for p in (
    Policy("disk", "percent", "higher_is_worse", 75, 90, None, "disk.capacity",
           "Filesystem usage above threshold",
           "Review filesystem usage and growth; plan capacity or safe cleanup."),
    Policy("inode", "percent", "higher_is_worse", 75, 90, None, "disk.inodes",
           "Inode usage above threshold", "Review inode consumption and file growth."),
    Policy("memory", "percent", "higher_is_worse", 85, 95, None, "memory.pressure",
           "Memory use above threshold", "Confirm sustained memory pressure, swap and process usage."),
    Policy("tls", "days_remaining", "lower_is_worse", 30, 7, 0, "tls.expiry",
           "Certificate expires soon or has expired",
           "Verify certificate ownership and arrange renewal before expiry."),
)}
POLICIES = MappingProxyType(_POLICIES)
# Compatibility view of the levels for code written before rules v4.
THRESHOLDS = MappingProxyType({name: (p.warning, p.high) for name, p in POLICIES.items()})
# Frozen: the policies rules v1 to v3 applied, for reports saved without
# assessment.policies, and the fields each applied to (check, declaration).
# Literal text on purpose: never edited, never derived from the live registry;
# a snapshot test guards it.
_V1_V3 = (
    {"name": "disk", "unit": "percent", "direction": "higher_is_worse", "warning": 75, "high": 90,
     "critical": None, "rule_id": "disk.capacity",
     "fields": [["diagnostyka-rozszerzona.yml", "Disk percent /[A-Za-z0-9_.@:+/-]{0,159}"],
                ["diagnostyka.yml", "root"]]},
    {"name": "inode", "unit": "percent", "direction": "higher_is_worse", "warning": 75, "high": 90,
     "critical": None, "rule_id": "disk.inodes",
     "fields": [["diagnostyka-rozszerzona.yml", "Inode percent /[A-Za-z0-9_.@:+/-]{0,159}"]]},
    {"name": "memory", "unit": "percent", "direction": "higher_is_worse", "warning": 85, "high": 95,
     "critical": None, "rule_id": "memory.pressure",
     "fields": [["diagnostyka-rozszerzona.yml", "Memory used percent"]]},
    {"name": "tls", "unit": "days_remaining", "direction": "lower_is_worse", "warning": 30, "high": 7,
     "critical": 0, "rule_id": "tls.expiry",
     "fields": [["certyfikaty-audyt.yml", "[A-Za-z0-9.-]{1,253}:[0-9]{1,5} days remaining"]]},
)
# The health callback is not an operations event; its one thresholded value.
HEALTH_ROOT = ("diagnostyka.yml", "root")
HISTORICAL_POLICIES = MappingProxyType({version: _V1_V3 for version in (1, 2, 3)})


UNIT_BOUNDS = MappingProxyType({"percent": (0, 100)})


def _finite(x):
    return type(x) in (int, float) and math.isfinite(x)


def level_errors(direction, warning, high, critical, unit=None):
    """Problems with one set of policy levels; shared with the publication check."""
    if direction not in DIRECTIONS:
        return ["unknown direction"]
    if warning is None or high is None:
        return ["warning and high levels are required"]
    levels = [x for x in (warning, high, critical) if x is not None]
    bounds = UNIT_BOUNDS.get(unit)
    if direction == "outside_range":
        if not all(isinstance(x, (tuple, list)) and len(x) == 2 and all(_finite(n) for n in x) and x[0] < x[1]
                   for x in levels):
            return ["outside_range levels must be (low, high) ranges with low below high"]
        flat = [n for x in levels for n in x]
        for inner, outer in zip(levels, levels[1:]):
            if not (outer[0] <= inner[0] and inner[1] <= outer[1]) or tuple(outer) == tuple(inner):
                return ["outside_range levels must nest: warning inside high inside critical"]
    else:
        if not all(_finite(x) for x in levels):
            return ["levels must be finite numbers"]
        flat = levels
        rising = all(a < b for a, b in zip(levels, levels[1:]))
        falling = all(a > b for a, b in zip(levels, levels[1:]))
        if direction == "higher_is_worse" and not rising:
            return ["levels must rise strictly for higher_is_worse"]
        if direction == "lower_is_worse" and not falling:
            return ["levels must fall strictly for lower_is_worse"]
    if bounds and not all(bounds[0] <= n <= bounds[1] for n in flat):
        return ["levels outside the range of unit " + unit]
    return []


def policy_errors(name, p):
    if not isinstance(p, Policy):
        return [str(name)[:40] + ": not a Policy"]
    if (p.name != name or p.unit not in UNITS or not p.rule_id or not p.recommendation or not p.title):
        return [name + ": incomplete policy"]
    if not UNITS[p.unit].kinds & {"count", "integer", "decimal", "percent"}:
        return [name + ": policy on a non-numeric unit"]
    return [name + ": " + e for e in level_errors(p.direction, p.warning, p.high, p.critical, p.unit)]


def _policy_errors():
    return [e for name, p in POLICIES.items() for e in policy_errors(name, p)]


class _PolicyUnits:
    """Live view of policy units, so a test-scoped policy overlay is seen too."""

    def __contains__(self, name):
        return name in POLICIES

    def __getitem__(self, name):
        return POLICIES[name].unit


POLICY_UNITS = _PolicyUnits()


def self_check():
    """Policies and every registry display declaration, checked together."""
    return _policy_errors() + registry_errors(POLICY_UNITS)


def evaluate(policy, value):
    """Severity for one value under a declared policy, or None."""
    if not number(value):
        return None
    if policy.direction == "outside_range":
        for level, bounds in (("critical", policy.critical), ("high", policy.high), ("medium", policy.warning)):
            if bounds is not None and not bounds[0] <= value <= bounds[1]:
                return level
        return None
    worse = (lambda v, t: v >= t) if policy.direction == "higher_is_worse" else (lambda v, t: v <= t)
    for level, threshold in (("critical", policy.critical), ("high", policy.high), ("medium", policy.warning)):
        if threshold is not None and worse(value, threshold):
            return level
    return None


def number(value):
    return type(value) in (int, float) and -10**18 <= value <= 10**18


def measure(findings, source, code, severity, recommendation, metric=None):
    item = {**source, "rule_id": code, "severity": severity, "recommendation": recommendation}
    if metric is not None:
        item["metric"] = metric
    findings.append(item)


_INVALID_LOGGED = set()


def valid_policy(name):
    """The declared policy, or None when it is unknown or invalid (logged once, without data)."""
    policy = POLICIES.get(name)
    if policy is None or not policy_errors(name, policy):
        return policy
    if name not in _INVALID_LOGGED:
        _INVALID_LOGGED.add(name)
        LOG.warning("Invalid threshold policy %s ignored", name)
    return None


def declared_policy(filename, key, version=None):
    """(policy, declaration) a registry display declares for this key, or (None, None)."""
    spec = field_spec(filename, key, POLICY_UNITS, version)
    if not spec or not spec["policy"]:
        return None, None
    policy = valid_policy(spec["policy"])
    return (policy, spec["declaration"]) if policy else (None, None)


def metric_rules(findings, source, filename, kind, event, applied=None, version=None):
    """Use only the registered producer, never infer from arbitrary text.

    ``applied`` maps the names of the policies evaluated to the (check,
    declaration) pairs they applied to (rules v4). ``version`` is the
    measurement's metric_contract_version.
    """
    applied = {} if applied is None else applied

    def add(code, level, action, key=None):
        measure(findings, source, code, level, action, key)

    def apply(policy, key, value, declaration):
        if not number(value):
            return
        applied.setdefault(policy.name, set()).add((filename, declaration))
        level = evaluate(policy, value)
        if level:
            add(policy.rule_id, level, policy.recommendation, key)

    if kind == "health":
        apply(POLICIES["disk"], "root", event.get("root"), HEALTH_ROOT[1])
        if event.get("warning") is True and number(event.get("root")) and event["root"] < POLICIES["disk"].warning:
            add("disk.producer_warning", "medium", "Review the disk threshold configured for this check.", "root")
        return
    if kind == "audit":
        if number(event.get("ubuntu_security")) and event["ubuntu_security"] > 0:
            add("updates.security", "high", "Review official Ubuntu security candidates and plan approved maintenance.", "ubuntu_security")
        if number(event.get("symulacja_upgrade")) and event["symulacja_upgrade"] > 0:
            add("updates.available", "medium", "Review simulated package changes and dependencies before approval.", "symulacja_upgrade")
        elif number(event.get("kandydaci")) and event["kandydaci"] > 0:
            held = event.get("held_candidates")
            if type(held) is not int or held != event["kandydaci"]:
                add("updates.unplanned", "medium", "Review candidates not included in the simulated upgrade.", "kandydaci")
        if number(event.get("held_candidates")) and event["held_candidates"] > 0:
            add("updates.held", "info", "Review existing package holds; do not remove them automatically.", "held_candidates")
        if event.get("restart") is True:
            add("system.reboot_required", "medium", "Plan an approved maintenance window; do not reboot automatically.", "restart")
        return
    if kind == "maintenance":
        if event.get("reboot_required") is True:
            add("system.reboot_required", "medium", "Review reboot requirements and schedule approved maintenance.", "reboot_required")
        return
    if kind == "package_delta":
        if event.get("preview") is True and event.get("actual"):
            add("maintenance.preview_changed", "critical", "Stop further maintenance and verify observed package state.", "actual")
        return
    if kind == "service":
        if isinstance(event.get("status"), str) and not event["status"].endswith(": active"):
            add("service.base_unhealthy", "high", "Verify the base service and review its status and logs.", "status")
        return
    if kind != "operations" or not validate_operation(filename, event, version):
        return
    if event["status"] == "NA":
        return
    m = event["metrics"]
    # Rules v4: one generic threshold rule for every field whose registry
    # display declares a policy. No threshold is derived from a unit or kind.
    for key, value in sorted(m.items()):
        policy, declaration = declared_policy(filename, key, version)
        if policy is not None:
            apply(policy, key, value, declaration)
    if filename == "certyfikaty-audyt.yml":
        for key, value in sorted(m.items()):
            if value == "TLS verification or connection failed":
                add("tls.probe_failed", "high", "Verify endpoint reachability, certificate chain and trust.", key)
    if filename == "oom-audyt.yml" and m.get("OOM kills last 24h", 0) > 0:
        add("memory.oom", "high", "Review OOM victims, kernel logs and memory limits.", "OOM kills last 24h")
    if filename == "journal-audyt.yml" and m.get("Error records last 24h", 0) > 0:
        add("logs.errors", "medium", "Review affected units and recurring journal errors.", "Error records last 24h")
    if filename == "systemd-audyt.yml" and m.get("Failed services"):
        add("service.failed_units", "high", "Identify failed units and assess their impact before restarting anything.", "Failed services")
    if filename == "ssh-audyt.yml":
        for key in ("permitrootlogin", "passwordauthentication", "permitemptypasswords"):
            if m.get(key) == "yes":
                add("ssh." + key, "high" if key != "passwordauthentication" else "medium",
                    "Review the effective SSH policy and validate alternate access before any change.", key)
    if filename == "sudo-audyt.yml":
        if "UID zero accounts" in m and len(m["UID zero accounts"]) != 1:
            add("sudo.uid_zero", "high", "Review accounts with UID zero and validate authorization.", "UID zero accounts")
        if m.get("Unresolved accounts"):
            add("sudo.unresolved", "medium", "Review unresolved sudo policy checks.", "Unresolved accounts")
    if filename == "wazuh-agent-audyt.yml" and m.get("Manager connection") in ("disconnected", "pending"):
        add("wazuh.agent_connection", "high", "Check agent connectivity, service and manager registration.", "Manager connection")
    if filename == "konfiguracja-integralnosc.yml":
        for key, value in sorted(m.items()):
            if value == "Changed":
                add("integrity.changed", "high", "Compare with the approved configuration and establish whether the change was authorized.", key)
    if filename in ("moodle-diagnostyka.yml", "librenms-diagnostyka.yml"):
        label = "Cron" if filename.startswith("moodle") else "Poller"
        age, limit = label + " heartbeat age seconds", label + " heartbeat maximum age seconds"
        if number(m.get(age)) and number(m.get(limit)) and m[age] > m[limit]:
            add("application.stale_heartbeat", "high", "Verify the real successful-run marker and scheduled worker.", age)
        if number(m.get(age)) and m[age] < 0:
            add("application.clock_skew", "medium", "Verify the marker timestamp and system clock.", age)
    if filename == "docker-diagnostyka.yml":
        for key in ("Expected containers missing", "Expected containers not running", "Unhealthy or dead containers"):
            if m.get(key):
                add("docker.container_unhealthy", "high", "Review container state and health checks before taking action.", key)
    if filename == "backup-weryfikacja.yml" and m.get("Restore test") == "Not performed":
        add("backup.restore_unverified", "info", "Arrange an isolated restore test; checksum verification alone does not prove recoverability.", "Restore test")
    # Service checks are emitted by explicit, registered producers.
    for key, value in sorted(m.items()):
        if key.startswith("Service ") and key != "Service checks" and value not in ("active", "unknown"):
            add("service.expected_inactive", "high", "Review the expected unit and assess service impact.", key)


def producer_finding(findings, source, status, specific):
    if status == "UNKNOWN":
        measure(findings, source, "measurement.incomplete", "medium",
                "Review missing settings or unavailable measurements and repeat the check.")
    elif status == "ERROR":
        measure(findings, source, "check.error", "high",
                "Review the failed diagnostic and its recorded evidence.")
    elif status == "WARNING" and not specific:
        measure(findings, source, "check.warning", "medium",
                "Review the recorded warning and its scope.")


def assessment(report):
    """Compute one immutable snapshot; sources reference existing report data.

    Never recalculate saved findings on delivery retry or historical display.
    """
    findings, checks, applied = [], [], {}
    for index, run in enumerate(report["runs"], 1):
        run_id = run.get("run_id", "run-" + str(index).zfill(4))
        task = run["task"]
        filename = run.get("playbook") or {"health": "diagnostyka.yml",
                  "audit": "aktualizacje-audyt-szczegolowy.yml"}.get(task, task)
        contract = CHECKS.get(filename)
        events = run["events"]
        summaries = [e["hosts"] for e in events if e["type"] == "stats"]
        stats = summaries[0] if len(summaries) == 1 else {}
        expected = set(run.get("expected_hosts", stats))
        base = {"run_id": run_id, "check": filename, "host": None, "phase": "run"}
        version = run.get("metric_contract_version")
        if run.get("not_run"):
            measure(findings, base, "execution.not_run", "high",
                    "Review the interrupted or changed profile plan before repeating the check.")
            for host in sorted(expected):
                checks.append({**base, "host": host, "execution": "not_run", "measurement_status": "UNKNOWN"})
            continue
        if run["rc"] or len(summaries) != 1 or not stats or expected != set(stats):
            measure(findings, base, "execution.incomplete", "high",
                    "Review execution failure, target coverage or timeout; repeat read-only checks when safe.")
        host_events = {}
        for pos, event in enumerate(events):
            if event["type"] != "stats" and "host" in event:
                host_events.setdefault(event["host"], []).append((pos, event))
        hosts = expected | set(stats) | set(host_events)
        for host in sorted(hosts):
            source = {**base, "host": host}
            per_host = host_events.get(host, [])
            summary = stats.get(host, {})
            valid_scope = "expected_hosts" not in run or host in expected
            failed = (not summary or not valid_scope or
                      not summary.get("ok") or
                      any(summary.get(k) for k in ("failures", "unreachable", "ignored", "rescued")) or
                      any(e["type"] in ("failure", "unreachable") for _, e in per_host))
            execution = "failed" if failed else "partial" if run["rc"] or len(summaries) != 1 else "complete"
            status = "UNKNOWN"
            required = ()
            if contract and contract.adapter in ("operations", "health", "audit", "maintenance", "package_delta"):
                required = (contract.adapter,)
                if contract.adapter == "package_delta":
                    required += ("maintenance",)
            measured = {kind: [(i, e) for i, e in per_host if e["type"] == kind] for kind in required}
            complete = bool(required) and all(len(items) == 1 for items in measured.values())
            if failed:
                measure(findings, source, "execution.host_failed", "high",
                        "Verify host reachability and Ansible execution; missing data is not a healthy result.")
            if required and not complete:
                measure(findings, source, "measurement.missing_or_ambiguous", "high",
                        "Review missing or duplicate measurements; do not rely on this check.")
            if complete and valid_scope:
                if contract.adapter == "operations":
                    pos, event = measured["operations"][0]
                    if validate_operation(filename, event, version):
                        status = event["status"]
                        ref = {**source, "event_index": pos}
                        before = len(findings)
                        metric_rules(findings, ref, filename, "operations", event, applied, version)
                        producer_finding(findings, ref, status, any(
                            item["severity"] in ("critical", "high", "medium") for item in findings[before:]))
                    else:
                        measure(findings, source, "measurement.invalid", "high",
                                "Review the measurement contract; no valid result is available.")
                else:
                    # Legacy callback fields are already filtered; no reconstructed
                    # producer status is invented for adapters without a status.
                    status = "NOT_RECORDED"
                    for kind in required:
                        pos, event = measured[kind][0]
                        metric_rules(findings, {**source, "event_index": pos}, filename, kind, event, applied)
                    if contract.adapter == "health":
                        for pos, event in per_host:
                            if event["type"] == "service":
                                metric_rules(findings, {**source, "event_index": pos}, filename, "service", event, applied)
                        services = [e.get("status", "").partition(": ") for _, e in per_host
                                    if e["type"] == "service"]
                        names = {name for name, sep, value in services if sep and value}
                        if (len(services) != 3 or names not in (
                                {"ssh", "cron", "systemd-journald"},
                                {"sshd", "crond", "systemd-journald"})):
                            status = "UNKNOWN"
                            measure(findings, source, "measurement.services_incomplete", "medium",
                                    "Verify all three base service measurements.")
            checks.append({**source, "execution": execution, "measurement_status": status})
    profile = report.get("profile")
    if profile:
        for index, skipped in enumerate(profile["skipped"]):
            checks.append({"run_id": None, "check": skipped["check"], "host": skipped["host"],
                           "phase": "profile", "skip_index": index, "execution": "skipped",
                           "measurement_status": "NOT_CONFIGURED" if skipped["reason"] == "not_configured" else "NA"})
        for host in profile["uncovered_hosts"]:
            measure(findings, {"run_id": None, "check": None, "host": host, "phase": "profile"},
                    "profile.no_applicable_checks", "medium",
                    "Review profile applicability and explicit host configuration.")
    for index, check in enumerate(report.get("application_checks", [])):
        source = {"run_id": None, "check": check["playbook"], "host": check["host"],
                  "phase": check["phase"], "application_index": index}
        status = check["status"]
        # These records include preflight configuration errors, not just probes.
        checks.append({**source, "execution": "not_recorded", "measurement_status": status})
        event = {"type": "operations", "host": check["host"], "status": status, "metrics": check.get("metrics", {})}
        before = len(findings)
        # Before/After records store their contract version from stage 1a; older ones are version 1.
        version = check.get("metric_contract_version")
        if event["metrics"] and not validate_operation(check["playbook"], event, version):
            measure(findings, source, "measurement.invalid", "high",
                    "Review the measurement contract; no valid result is available.")
            continue
        metric_rules(findings, source, check["playbook"], "operations", event, applied, version)
        producer_finding(findings, source, status, any(
            item["severity"] in ("critical", "high", "medium") for item in findings[before:]))
    if report["status"] == "BŁĄD" and not any(x["severity"] in ("high", "critical") for x in findings):
        measure(findings, {"run_id": None, "check": None, "host": None, "phase": "report"},
                "report.error", "high", "Review the report execution summary; the report did not complete successfully.")
    counts = Counter(item["severity"] for item in findings)
    # Rules v4 (ADR 0001): the policies this assessment applied, so the viewer
    # never reads current rules for an old report.
    return {"rules_version": VERSION, "checks": checks, "findings": findings,
            "severity_counts": {level: counts[level] for level in LEVELS},
            "policies": [{**POLICIES[name].public(), "fields": sorted(map(list, applied[name]))}
                         for name in sorted(applied)]}


def policies_for(assessment_snapshot):
    """Levels for a saved assessment: stored policies, else the frozen history table.

    Returns None (neutral charts, no bands) for a missing or unknown version.
    Saved assessments are never recalculated.
    """
    if not isinstance(assessment_snapshot, dict):
        return None
    if isinstance(assessment_snapshot.get("policies"), list):
        return {p["name"]: p for p in assessment_snapshot["policies"] if isinstance(p, dict) and "name" in p}
    history = HISTORICAL_POLICIES.get(assessment_snapshot.get("rules_version"))
    return {p["name"]: dict(p) for p in history} if history else None


def policy_for(assessment_snapshot, check, key, version=None):
    """The policy a saved report applied to one metric, or None (neutral).

    Resolved only from what the report stored (or the frozen history table)
    and the contract version of the measurement: a later change of a policy,
    a display binding or a contract never changes an old report's meaning.
    """
    levels = policies_for(assessment_snapshot)
    if not levels:
        return None
    if (check, key) == HEALTH_ROOT:
        declaration = key
    else:
        spec = field_spec(check, key, None, version)
        if spec is None:
            return None
        declaration = spec["declaration"]
    return next((p for p in levels.values()
                 if [check, declaration] in (p.get("fields") or [])), None)
