"""Opt-in publication of saved reports for the read-only viewer (issue #41, stage 1).

The stored report JSON stays the source of truth. This module writes a separate,
allow-listed projection of it to a publication directory that a viewer account
can read. The registry is the allow-list: operation events are validated again
against the registered contract, so unregistered playbooks, unregistered
fields and invalid values never reach the publication directory. Values that
are withheld are counted and never logged.

Publication is off unless ``<base>/publish.json`` exists. It never raises into
the caller, never changes the report and never delays e-mail on failure.
"""
import datetime as dt
import errno
import json
import logging
import math
import os
from pathlib import Path
import re
import secrets
import stat
import time

from sakura_report_model import REPORT_ID
import sakura_report_registry as registry
from sakura_report_registry import CHECKS, HOST, SAFE, STATES, UNITS, validate_operation
from sakura_report_rules import HEALTH_ROOT, LEVELS, POLICIES, level_errors

FORMAT_VERSION = 1
CONFIG_NAME = "publish.json"
STATUS_NAME = "publish-status.json"
# A report withdrawn by retention (stage 11) leaves "<id>.removed"; such an ID is never published again.
REMOVED_SUFFIX = ".removed"
MAX_INPUT_BYTES = 32 * 1024 * 1024
MAX_OUTPUT_BYTES = 16 * 1024 * 1024
FILE_MODE = 0o640
STALE_SECONDS = 600
REPO = Path(__file__).resolve().parent

LOG = logging.getLogger("sakura.reports.publish")
LOG.addHandler(logging.NullHandler())

REPORT_STATUSES = frozenset(("OK", "OSTRZEŻENIE", "BŁĄD"))
TARGET = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}")
PLAYBOOK = re.compile(r"[a-z0-9][a-z0-9-]{0,80}\.yml")
TASK = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}")
RUN_ID = re.compile(r"run-[0-9]{4}")
RULE_ID = re.compile(r"[a-z][a-z_]{0,40}(?:\.[a-z][a-z_]{0,40}){1,3}")
POLICY = re.compile(r"[a-z][a-z0-9_]{0,40}")
NOTE_LABEL = re.compile(r"[A-Za-z0-9 ,.;:()'-]+")
GATE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,80}")
PROFILE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}")
UNIT_NAME = re.compile(r"[A-Za-z0-9_.@:\\-]+\.service")
PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?")
PACKAGE_VERSION = re.compile(r"[A-Za-z0-9.+:~-]+")
SERVICE = re.compile(r"(ssh|sshd|cron|crond|systemd-journald): "
                     r"(active|inactive|failed|activating|deactivating|unknown)")
# Free text is never trusted for its characters alone. Notes must match a
# message the runner itself writes; anything else, such as an exception text
# that could carry a path, host variable or credential, is withheld.
_NOTES = (
    r"Job timed out or was interrupted\.",
    r"Execution did not cover exactly the (?:selected|planned) hosts\.",
    r"Report measurement contract rejected [0-9]{1,6} event\(s\)\.",
    r"Unable to run: [A-Za-z]{1,40}",
    r"Target validation failed: [A-Za-z]{1,40}",
    r"Scheduled profile validation failed; no checks executed\.",
    r"Scope or applicability validation failed; further checks not run\.",
    r"Profile interrupted; further checks not run\.",
    r"Profile timed out or was interrupted; further checks not run\.",
    r"Scheduled profile time budget exhausted; further checks not run\.",
    r"Unexpected result scope; further checks not run\.",
    r"Profile interrupted during execution; result unavailable\.",
    r"Diagnostic execution unavailable\.?",
    r"Missing or unexpected host measurement",
    r"Execution failed",
    r"Interrupted or timed out; further checks not run",
    r"Inventory validation failed",
    r"Scope or application settings changed",
    r"Maintenance interrupted or timed out; verify remote state manually",
    r"Application settings changed; comparison unavailable",
    r"Post-maintenance checks unavailable",
    r"Missing required settings: [a-z0-9_]{1,64}(?:, [a-z0-9_]{1,64}){0,20}",
    r"Invalid or unsupported configuration",
    r"No complete application diagnostic configured",
)
NOTE = re.compile("(?:" + "|".join(_NOTES) + ")(?: (?:" + "|".join(_NOTES) + "))*")
NOTE_WITHHELD = "Details withheld."
# Recommendations are fixed text written by the rules. Only the exact texts of
# rules v1 to v3 (git history) and the current rules are published.
RECOMMENDATIONS = frozenset((
    'Arrange an isolated restore test; checksum verification alone does not prove recoverability.',
    'Check agent connectivity, service and manager registration.',
    'Compare with the approved configuration and establish whether the change was authorized.',
    'Confirm sustained memory pressure, swap and process usage.',
    'Error records last 24h',
    'Failed services',
    'Identify failed units and assess their impact before restarting anything.',
    'Manager connection',
    'OOM kills last 24h',
    'Plan an approved maintenance window; do not reboot automatically.',
    'Restore test',
    'Review OOM victims, kernel logs and memory limits.',
    'Review accounts with UID zero and validate authorization.',
    'Review affected units and recurring journal errors.',
    'Review candidates not included in the simulated upgrade.',
    'Review container state and health checks before taking action.',
    'Review execution failure, target coverage or timeout; repeat read-only checks when safe.',
    'Review existing package holds; do not remove them automatically.',
    'Review filesystem usage and growth; plan capacity or safe cleanup.',
    'Review inode consumption and file growth.',
    'Review missing or duplicate measurements; do not rely on this check.',
    'Review missing settings or unavailable measurements and repeat the check.',
    'Review official Ubuntu security candidates and plan approved maintenance.',
    'Review profile applicability and explicit host configuration.',
    'Review reboot requirements and schedule approved maintenance.',
    'Review simulated package changes and dependencies before approval.',
    'Review the disk threshold configured for this check.',
    'Review the effective SSH policy and validate alternate access before any change.',
    'Review the expected unit and assess service impact.',
    'Review the failed diagnostic and its recorded evidence.',
    'Review the interrupted or changed profile plan before repeating the check.',
    'Review the measurement contract; no valid result is available.',
    'Review the recorded warning and its scope.',
    'Review the report execution summary; the report did not complete successfully.',
    'Review unresolved sudo policy checks.',
    'Stop further maintenance and verify observed package state.',
    'UID zero accounts',
    'Unresolved accounts',
    'Verify all three base service measurements.',
    'Verify certificate ownership and arrange renewal before expiry.',
    'Verify endpoint reachability, certificate chain and trust.',
    'Verify host reachability and Ansible execution; missing data is not a healthy result.',
    'Verify the base service and review its status and logs.',
    'Verify the marker timestamp and system clock.',
    'Verify the real successful-run marker and scheduled worker.',
))
RECOMMENDATION_WITHHELD = "Recommendation withheld; see the rule documentation."
# Defence in depth for every published free-text value: credential-shaped
# content is withheld even when it passed the producer contract.
SECRET_LIKE = re.compile(
    r"-----BEGIN|\beyJ[A-Za-z0-9_-]{8,}\.|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{20,}"
    r"|\b(?:password|passwd|pwd|secret|token|api[_ -]?key|private[_ -]?key|bearer|authorization)\b\s*[=:]"
    r"|[A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@", re.IGNORECASE)
OPAQUE = re.compile(r"[A-Za-z0-9+_=-]{24,}")
TITLE_FALLBACK = "Report"
STATS_KEYS = ("ok", "changed", "failures", "unreachable", "skipped", "rescued", "ignored")
AUDIT_COUNTS = ("kandydaci", "ubuntu_security", "symulacja_upgrade", "symulacja_nieaktualizowane")
LEGACY_TASKS = {"health": "diagnostyka.yml", "audit": "aktualizacje-audyt-szczegolowy.yml"}
EXECUTION = frozenset(("complete", "partial", "failed", "not_run", "skipped", "not_recorded"))
MEASUREMENT = STATES | {"NOT_RECORDED", "NOT_CONFIGURED"}
PHASES = frozenset(("run", "profile", "report", "Before", "After"))
SKIP_REASONS = frozenset(("not_configured", "unsupported_os", "not_applicable"))


class Refused(Exception):
    """A report or destination that must not be published. ``code`` is a fixed word."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _text(value, limit, pattern=None):
    return (isinstance(value, str) and 0 < len(value) <= limit and value.isprintable()
            and (pattern is None or pattern.fullmatch(value) is not None))


def _host(value):
    return isinstance(value, str) and HOST.fullmatch(value) is not None


def _int(value, low=0, high=10**18):
    return type(value) is int and low <= value <= high


def _time(value):
    if not isinstance(value, str) or len(value) > 40:
        return False
    try:
        dt.datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def secret_like(value):
    """True for text that looks like a credential, key, token or URL password."""
    if not isinstance(value, str):
        return False
    if SECRET_LIKE.search(value):
        return True
    return any(re.search(r"[A-Za-z]", t) and re.search(r"[0-9]", t) for t in OPAQUE.findall(value))


def _text_values(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, str):
                yield item


def _hosts(value):
    if not isinstance(value, list) or len(value) > 5000 or not all(_host(h) for h in value):
        raise Refused("malformed")
    return list(value)


# Publication format 1: what ``withheld`` may count, and why a metric set was withheld.
WITHHELD_KEYS = ("events", "metrics", "notes", "findings_metric", "titles", "recommendations", "policies")
OPERATION_WITHHELD = frozenset(("unregistered", "contract", "invalid", "suspected_secret"))
APPLICATION_WITHHELD = frozenset(("unregistered", "invalid"))
MARKER_KEYS = frozenset(("type", "host", "status", "withheld"))


class _Projection:
    def __init__(self, published=False):
        self.withheld = dict.fromkeys(WITHHELD_KEYS, 0)
        self.metric_keys = {}
        # True only when the viewer checks an already published file: the
        # markers this module writes for withheld metrics are then accepted as
        # they are, since the values they replaced are gone by design.
        self.published = published

    def marker(self, filename, item, reasons, keys):
        """A published withheld-metrics marker, or None when ``item`` is not one."""
        if not self.published or "withheld" not in item:
            return None
        reason = item["withheld"]
        if reason not in reasons or set(item) - keys:
            raise Refused("malformed")
        check = CHECKS.get(filename)
        unregistered = check is None or check.adapter != "operations"
        if (reason == "unregistered") != unregistered:
            raise Refused("malformed")
        self.withheld["metrics"] += 1
        return reason

    def note(self, value):
        if value in ("", None):
            return ""
        if _text(value, 400, NOTE):
            return value
        self.withheld["notes"] += 1
        return NOTE_WITHHELD

    def title(self, value):
        """Titles are built-in names or admin-chosen labels already used in e-mail."""
        if not _text(value, 200):
            raise Refused("malformed")
        if secret_like(value):
            self.withheld["titles"] += 1
            return TITLE_FALLBACK
        return value

    def recommendation(self, value):
        if not isinstance(value, str):
            raise Refused("malformed")
        if value in RECOMMENDATIONS or any(value == p.recommendation for p in POLICIES.values()):
            return value
        self.withheld["recommendations"] += 1
        return RECOMMENDATION_WITHHELD

    def operations(self, filename, version, event):
        check = CHECKS.get(filename)
        host = event.get("host") if _host(event.get("host")) else None
        status = event.get("status") if event.get("status") in STATES else None
        if host is None:
            self.withheld["events"] += 1
            return {"type": "withheld"}
        reason = self.marker(filename, event, OPERATION_WITHHELD, MARKER_KEYS)
        if reason is not None:
            out = {"type": "operations", "host": host, "withheld": reason}
            if "status" in event:
                if status is None:
                    raise Refused("malformed")
                out["status"] = status
            return out
        if check is None or check.adapter != "operations":
            reason = "unregistered"
        elif version is not None and not _int(version, 1, registry.VERSION):
            reason = "contract"
        elif not validate_operation(filename, event, version):
            reason = "invalid"
        elif any(secret_like(text) for key, value in event["metrics"].items()
                 for text in (key, *_text_values(value))):
            reason = "suspected_secret"
        else:
            metrics = {key: list(value) if isinstance(value, list) else value
                       for key, value in event["metrics"].items()}
            return {"type": "operations", "host": host, "status": status, "metrics": metrics}
        self.withheld["metrics"] += 1
        out = {"type": "operations", "host": host, "withheld": reason}
        if status is not None:
            out["status"] = status
        return out

    def event(self, filename, version, event):
        kind = event.get("type") if isinstance(event, dict) else None
        try:
            if kind == "operations":
                return self.operations(filename, version, event)
            if kind == "stats":
                hosts = event["hosts"]
                if not isinstance(hosts, dict) or len(hosts) > 5000:
                    raise Refused("malformed")
                out = {}
                for host, row in hosts.items():
                    if not _host(host) or not isinstance(row, dict):
                        raise Refused("malformed")
                    out[host] = {k: row[k] for k in STATS_KEYS if _int(row.get(k), 0, 10**9)}
                return {"type": "stats", "hosts": out}
            if not _host(event.get("host")):
                raise Refused("malformed")
            host = event["host"]
            if kind == "unreachable":
                return {"type": "unreachable", "host": host}
            if kind == "failure":
                return {"type": "failure", "host": host, "ignored": event.get("ignored") is True}
            if kind == "service" and isinstance(event.get("status"), str) and SERVICE.fullmatch(event["status"]):
                return {"type": "service", "host": host, "status": event["status"]}
            if kind == "health":
                root = event.get("root")
                if _int(root, 0, 100) and type(event.get("warning")) is bool:
                    return {"type": "health", "host": host, "root": root, "warning": event["warning"]}
            if kind == "audit" and all(_int(event.get(k), 0, 10**6) for k in AUDIT_COUNTS[:3]):
                out = {"type": "audit", "host": host, "restart": event.get("restart") is True}
                for key in AUDIT_COUNTS + ("hold", "held_candidates"):
                    out[key] = event.get(key) if _int(event.get(key), 0, 10**6) else None
                return out
            if kind == "package_delta" and type(event.get("preview")) is bool:
                actual = _changes(event.get("actual"))
                planned = event.get("planned")
                planned = None if planned is None else _changes(planned)
                return {"type": "package_delta", "host": host, "preview": event["preview"],
                        "actual": actual, "planned": planned}
            if kind == "maintenance" and type(event.get("reboot_required")) is bool:
                out = {"type": "maintenance", "host": host, "reboot_required": event["reboot_required"]}
                for key in ("preview", "reboot_required_before", "rebooted"):
                    value = event.get(key)
                    if value is not None and type(value) is not bool:
                        raise Refused("malformed")
                    out[key] = value
                seconds = event.get("reboot_seconds")
                out["reboot_seconds"] = seconds if _int(seconds, 0, 10**6) else None
                for key in ("services_checked", "failed_before", "failed_after"):
                    out[key] = _units(event.get(key))
                return out
        except (Refused, KeyError, TypeError, AttributeError):
            pass
        self.withheld["events"] += 1
        return {"type": "withheld"}

    def run(self, index, run):
        if not isinstance(run, dict) or not isinstance(run.get("events"), list) or len(run["events"]) > 100000:
            raise Refused("malformed")
        if not _int(run.get("rc"), -255, 255) or not _text(run.get("task"), 81, TASK):
            raise Refused("malformed")
        run_id = run.get("run_id", "run-" + str(index).zfill(4))
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            raise Refused("malformed")
        playbook = run.get("playbook")
        if playbook is not None and not _text(playbook, 85, PLAYBOOK):
            raise Refused("malformed")
        filename = playbook or LEGACY_TASKS.get(run["task"], run["task"])
        version = run.get("metric_contract_version")
        if version is not None and not _int(version, 1, 10**6):
            raise Refused("malformed")
        out = {"run_id": run_id, "task": run["task"], "playbook": playbook, "check": filename,
               "registered": filename in CHECKS, "rc": run["rc"],
               "metric_contract_version": version, "note": self.note(run.get("note"))}
        for key in ("started", "finished"):
            if key in run:
                if not _time(run[key]):
                    raise Refused("malformed")
                out[key] = run[key]
        if run.get("target") is not None:
            if not _text(run["target"], 63, TARGET):
                raise Refused("malformed")
            out["target"] = run["target"]
        if "expected_hosts" in run:
            out["expected_hosts"] = _hosts(run["expected_hosts"])
        if "not_run" in run:
            if type(run["not_run"]) is not bool:
                raise Refused("malformed")
            out["not_run"] = run["not_run"]
        out["events"] = [self.event(filename, version, event) for event in run["events"]]
        for pos, event in enumerate(out["events"]):
            self.metric_keys[(run_id, pos)] = _keys(event)
        return out

    def application_check(self, index, item):
        if not isinstance(item, dict) or not _host(item.get("host")):
            raise Refused("malformed")
        if item.get("phase") not in ("Before", "After") or item.get("status") not in STATES:
            raise Refused("malformed")
        name = item.get("playbook")
        if not _text(name, 81, GATE_NAME):
            raise Refused("malformed")
        version = item.get("metric_contract_version")
        if version is not None and not _int(version, 1, 10**6):
            raise Refused("malformed")
        out = {"host": item["host"], "playbook": name, "phase": item["phase"],
               "status": item["status"], "note": self.note(item.get("note")), "metrics": {}}
        if version is not None:  # absent on records saved before stage 1a: version 1
            out["metric_contract_version"] = version
        metrics = item.get("metrics") or {}
        reason = self.marker(name, item, APPLICATION_WITHHELD, frozenset((
            "host", "playbook", "phase", "status", "note", "metrics", "metric_contract_version", "withheld")))
        if reason is not None:
            if metrics:
                raise Refused("malformed")
            out["withheld"] = reason
        elif metrics:
            event = {"type": "operations", "host": item["host"], "status": item["status"], "metrics": metrics}
            # Validated under the record's own contract version (None: version 1).
            if validate_operation(name, event, version) and not any(
                    secret_like(text) for key, value in metrics.items() for text in (key, *_text_values(value))):
                out["metrics"] = {k: list(v) if isinstance(v, list) else v for k, v in metrics.items()}
            else:
                self.withheld["metrics"] += 1
                out["withheld"] = "unregistered" if name not in CHECKS else "invalid"
        self.metric_keys[("application", index)] = set(out["metrics"])
        return out


def _changes(items):
    if not isinstance(items, list) or len(items) > 5000:
        raise Refused("malformed")
    out = []
    for item in items:
        if not isinstance(item, dict) or set(item) != {"name", "old", "new"}:
            raise Refused("malformed")
        if not _text(item["name"], 200, PACKAGE):
            raise Refused("malformed")
        for value in (item["old"], item["new"]):
            if value is not None and not _text(value, 200, PACKAGE_VERSION):
                raise Refused("malformed")
        out.append({"name": item["name"], "old": item["old"], "new": item["new"]})
    return out


def _units(value):
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > 1000 or not all(_text(v, 200, UNIT_NAME) for v in value):
        raise Refused("malformed")
    return list(value)


def _keys(event):
    if event.get("type") == "operations":
        return set(event.get("metrics", {}))
    return {k for k in event if k not in ("type", "host")}


def _profile(profile, projection):
    try:
        if not isinstance(profile, dict) or not _text(profile["id"], 81, PROFILE_ID):
            raise Refused("malformed")
        if not _int(profile["version"], 1, 10**6):
            raise Refused("malformed")
        if not _text(profile["target"], 63, TARGET):
            raise Refused("malformed")
        checks = profile["checks"]
        if not isinstance(checks, list) or not all(_text(c, 85, PLAYBOOK) for c in checks):
            raise Refused("malformed")
        entries = []
        for entry in profile["entries"]:
            if not _text(entry["check"], 85, PLAYBOOK) or not _text(entry["target"], 63, TARGET):
                raise Refused("malformed")
            entries.append({"check": entry["check"], "target": entry["target"],
                            "expected_hosts": _hosts(entry["expected_hosts"])})
        skipped = []
        for item in profile["skipped"]:
            if (not _text(item["check"], 85, PLAYBOOK) or not _host(item["host"])
                    or item["reason"] not in SKIP_REASONS):
                raise Refused("malformed")
            skipped.append({"check": item["check"], "host": item["host"], "reason": item["reason"]})
        refreshes = profile.get("refreshes_apt_metadata", False)
        if type(refreshes) is not bool:
            raise Refused("malformed")
        return {"id": profile["id"], "version": profile["version"], "title": projection.title(profile["title"]),
                "target": profile["target"], "expected_hosts": _hosts(profile["expected_hosts"]),
                "checks": list(checks), "entries": entries, "skipped": skipped,
                "uncovered_hosts": _hosts(profile["uncovered_hosts"]),
                "refreshes_apt_metadata": refreshes}
    except (KeyError, TypeError, AttributeError):
        raise Refused("malformed") from None


def _source(item, out):
    run_id = item.get("run_id")
    if run_id is not None and (not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id)):
        raise Refused("malformed")
    check = item.get("check")
    if check is not None and not _text(check, 85, GATE_NAME):
        raise Refused("malformed")
    host = item.get("host")
    if host is not None and not _host(host):
        raise Refused("malformed")
    if item.get("phase") not in PHASES:
        raise Refused("malformed")
    out.update({"run_id": run_id, "check": check, "host": host, "phase": item["phase"]})
    for key in ("event_index", "skip_index", "application_index"):
        if key in item:
            if not _int(item[key], 0, 10**6):
                raise Refused("malformed")
            out[key] = item[key]
    return out


def _assessment(value, projection):
    """Validate the stored snapshot's shape; never recalculate it."""
    try:
        if not isinstance(value, dict) or not _int(value["rules_version"], 1, 10**6):
            raise Refused("malformed")
        checks = []
        for item in value["checks"]:
            out = _source(item, {})
            if item["execution"] not in EXECUTION or item["measurement_status"] not in MEASUREMENT:
                raise Refused("malformed")
            out.update(execution=item["execution"], measurement_status=item["measurement_status"])
            checks.append(out)
        findings = []
        for item in value["findings"]:
            out = _source(item, {})
            if not _text(item["rule_id"], 90, RULE_ID) or item["severity"] not in LEVELS:
                raise Refused("malformed")
            out.update(rule_id=item["rule_id"], severity=item["severity"],
                       recommendation=projection.recommendation(item["recommendation"]))
            if "metric" in item:
                if "application_index" in out:
                    keys = projection.metric_keys.get(("application", out["application_index"]), set())
                else:
                    keys = projection.metric_keys.get((out["run_id"], out.get("event_index")), set())
                if isinstance(item["metric"], str) and item["metric"] in keys:
                    out["metric"] = item["metric"]
                else:
                    projection.withheld["findings_metric"] += 1
            findings.append(out)
        counts = value["severity_counts"]
        if not isinstance(counts, dict) or set(counts) != set(LEVELS) or not all(
                _int(counts[k], 0, 10**9) for k in LEVELS):
            raise Refused("malformed")
        out = {"rules_version": value["rules_version"], "checks": checks, "findings": findings,
               "severity_counts": dict(counts)}
        if "policies" in value:
            out["policies"] = _policies(value["policies"], projection)
        return out
    except (KeyError, TypeError, AttributeError):
        raise Refused("malformed") from None


POLICY_KEYS = frozenset(("name", "unit", "direction", "warning", "high", "critical", "rule_id", "title",
                         "fields"))
# Policy titles are free text written by the rules module: only known titles are published.
POLICY_TITLES = frozenset((
    "Filesystem usage above threshold", "Inode usage above threshold", "Memory use above threshold",
    "Certificate expires soon or has expired",
))
POLICY_TITLE_WITHHELD = "Threshold policy"


def _binding(entry):
    """A (check, declaration) pair is published only when the registry declares it."""
    if not (isinstance(entry, list) and len(entry) == 2 and all(isinstance(x, str) for x in entry)):
        return False
    check, declaration = entry
    if tuple(entry) == HEALTH_ROOT:
        return True
    if check not in CHECKS:
        return False
    fields, patterns = registry.history(CHECKS[check])
    return declaration in fields or declaration in patterns


def _policy(item, projection):
    """One stored policy, checked for meaning as well as shape; None when it is withheld."""
    if not isinstance(item, dict) or set(item) - POLICY_KEYS:
        raise Refused("malformed")
    if (not _text(item.get("name"), 41, POLICY) or not isinstance(item.get("unit"), str)
            or item["unit"] not in UNITS or "warning" not in item or "high" not in item):
        return None
    levels = [item.get(key) for key in ("warning", "high", "critical")]
    if not all(x is None or type(x) in (int, float) or (
            isinstance(x, list) and all(type(n) in (int, float) for n in x)) for x in levels):
        return None
    if any(not math.isfinite(n) or abs(n) > 10**12
           for x in levels if x is not None for n in (x if isinstance(x, list) else [x])):
        return None
    if level_errors(item.get("direction"), *levels, item["unit"]):
        return None
    if "rule_id" in item and not _text(item["rule_id"], 90, RULE_ID):
        return None
    out = {key: item[key] for key in ("name", "unit", "direction", "warning", "high", "critical") if key in item}
    if "rule_id" in item:
        out["rule_id"] = item["rule_id"]
    if "title" in item:
        if item["title"] in POLICY_TITLES or any(item["title"] == p.title for p in POLICIES.values()):
            out["title"] = item["title"]
        else:
            projection.withheld["titles"] += 1
            out["title"] = POLICY_TITLE_WITHHELD
    if "fields" in item:
        if not isinstance(item["fields"], list) or len(item["fields"]) > 500:
            return None
        out["fields"] = [list(x) for x in item["fields"] if _binding(x)]
        if len(out["fields"]) != len(item["fields"]):
            return None
    return out


def _policies(items, projection):
    """Rules v4 (ADR 0001): the applied threshold policies, published only when they make sense.

    A policy with unknown units, levels out of order, ranges that do not nest
    or fields the registry never declared is withheld, so the viewer falls
    back to neutral charts instead of drawing wrong bands.
    """
    if not isinstance(items, list) or len(items) > 200:
        raise Refused("malformed")
    out, names = [], set()
    for item in items:
        policy = _policy(item, projection)
        if policy is None or policy["name"] in names:
            projection.withheld["policies"] += 1
            continue
        names.add(policy["name"])
        out.append(policy)
    return out


def project(report, report_id, published=False):
    """Return the allow-listed projection of one saved report. Raises Refused.

    ``published=True`` is for the viewer only: it re-projects a file this
    module wrote, accepting its own withheld-metrics markers (see
    ``_Projection.marker``). Publication itself never passes it.
    """
    if not isinstance(report_id, str) or not REPORT_ID.fullmatch(report_id):
        raise Refused("invalid_id")
    if not isinstance(report, dict) or not isinstance(report.get("runs"), list) or len(report["runs"]) > 5000:
        raise Refused("malformed")
    if "report_id" in report and report["report_id"] != report_id:
        raise Refused("id_mismatch")
    if report.get("status") not in REPORT_STATUSES:
        raise Refused("malformed")
    if not _time(report.get("started")) or not _time(report.get("finished")):
        raise Refused("malformed")
    target = report.get("target")
    if target is not None and not _text(target, 63, TARGET):
        raise Refused("malformed")
    schema = report.get("schema_version")
    if schema is not None and not _int(schema, 1, 10**6):
        raise Refused("malformed")
    projection = _Projection(published)
    title = projection.title(report.get("title"))
    try:
        runs = [projection.run(index, run) for index, run in enumerate(report["runs"], 1)]
        out = {"publication_version": FORMAT_VERSION, "report_id": report_id, "schema_version": schema,
               "title": title, "status": report["status"], "target": target,
               "started": report["started"], "finished": report["finished"], "runs": runs}
        if report.get("profile") is not None:
            out["profile"] = _profile(report["profile"], projection)
        if "application_checks" in report:
            items = report["application_checks"]
            if not isinstance(items, list) or len(items) > 5000:
                raise Refused("malformed")
            out["application_checks"] = [projection.application_check(i, x) for i, x in enumerate(items)]
        if "maintenance_attempted" in report:
            if type(report["maintenance_attempted"]) is not bool:
                raise Refused("malformed")
            out["maintenance_attempted"] = report["maintenance_attempted"]
        if "assessment" in report:
            out["assessment"] = _assessment(report["assessment"], projection)
    except (KeyError, TypeError, AttributeError, RecursionError):
        raise Refused("malformed") from None
    out["withheld"] = dict(projection.withheld)
    return out


def encode(projection):
    data = (json.dumps(projection, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                       allow_nan=False) + "\n").encode("utf-8")
    if len(data) > MAX_OUTPUT_BYTES:
        raise Refused("too_large")
    return data


def _no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def verify(report_id, data):
    """The projection in ``data``, or Refused when the bytes are not exactly what publication writes.

    The single check of a published file, used by the viewer for every file it serves and by
    the e-mail link (is_published): UTF-8 JSON without duplicate keys, NaN or Infinity,
    ``publication_version`` and ``report_id`` as written, a ``withheld`` record with exactly
    the keys of format 1, and a re-projection (``published=True``, accepting publication's own
    markers) that gives the same data and counts no more withheld values than declared.
    """
    try:
        if len(data) > MAX_OUTPUT_BYTES:
            raise Refused("too_large")
        value = json.loads(data.decode("utf-8"), parse_constant=_reject_constant, object_pairs_hook=_no_duplicates)
        if (not isinstance(value, dict) or value.get("publication_version") != FORMAT_VERSION
                or value.get("report_id") != report_id):
            raise Refused("envelope")
        withheld = value.get("withheld")
        if (not isinstance(withheld, dict) or set(withheld) != set(WITHHELD_KEYS)
                or not all(type(v) is int and 0 <= v <= 10**9 for v in withheld.values())):
            raise Refused("withheld")
        source = {k: v for k, v in value.items() if k not in ("publication_version", "report_id", "withheld")}
        again = project(source, report_id, published=True)
        counted = again.pop("withheld")
        if again != {k: v for k, v in value.items() if k != "withheld"}:
            raise Refused("not_a_publication")
        if any(counted[key] > withheld[key] for key in WITHHELD_KEYS):
            raise Refused("withheld_counts")
    except Refused:
        raise
    except (ValueError, UnicodeDecodeError, RecursionError, TypeError, KeyError, AttributeError):
        raise Refused("malformed") from None
    return value


def _open_directory(directory):
    """The directory must be private to the controller user and the viewer group.

    Owner: the current user. Mode: no group write and no access for others
    (for example 0750 or 2750), so only the viewer's group can read reports.
    """
    path = Path(directory)
    if not path.is_absolute() or os.path.realpath(path) != str(path):
        raise Refused("unsafe_directory")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise Refused("unsafe_directory") from None
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_mode & 0o027:
        os.close(fd)
        raise Refused("unsafe_directory")
    return fd


def _read_existing(fd, name, group=None):
    # A concurrent writer holds a second link (its temporary name) for a moment
    # between link() and unlink(); wait for it instead of reporting a conflict.
    # ``group``: also require the file's group (the viewer's group, as the viewer does).
    for _ in range(50):
        try:
            handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except OSError:
            raise Refused("conflict") from None
        with os.fdopen(handle, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_OUTPUT_BYTES or info.st_uid != os.getuid():
                raise Refused("conflict")
            if info.st_nlink == 1:
                if stat.S_IMODE(info.st_mode) != FILE_MODE or (group is not None and info.st_gid != group):
                    raise Refused("unsafe_file")
                data = stream.read(MAX_OUTPUT_BYTES + 1)
                if len(data) != info.st_size:
                    raise Refused("conflict")  # changed while read
                return data
        time.sleep(0.02)
    raise Refused("conflict")


def _remove_stale(fd, report_id):
    """Remove temporary files left by an interrupted publication of this ID."""
    prefix = "." + report_id + "."
    for name in os.listdir(fd):
        if name.startswith(prefix) and name.endswith(".tmp"):
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                # Only files old enough to belong to an interrupted run; a
                # concurrent writer's fresh temporary file is left alone.
                if (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                        and time.time() - info.st_mtime > STALE_SECONDS):
                    os.unlink(name, dir_fd=fd)
            except FileNotFoundError:
                pass


def write(directory, report_id, data):
    """Atomically create ``<report_id>.json``; identical content is a no-op.

    Safe for concurrent writers: the final name is created with link(), which
    never replaces an existing file, so exactly one writer publishes and the
    others see identical content ("unchanged") or a conflict.
    """
    if not isinstance(report_id, str) or not REPORT_ID.fullmatch(report_id):
        raise Refused("invalid_id")
    if len(data) > MAX_OUTPUT_BYTES:
        raise Refused("too_large")
    name = report_id + ".json"
    fd = _open_directory(directory)
    temp = "." + report_id + "." + secrets.token_hex(8) + ".tmp"
    try:
        try:
            os.stat(name, dir_fd=fd, follow_symlinks=False)
            exists = True
        except FileNotFoundError:
            exists = False
        if exists:
            if _read_existing(fd, name) == data:
                return "unchanged"
            raise Refused("conflict")
        try:
            os.stat(report_id + REMOVED_SUFFIX, dir_fd=fd, follow_symlinks=False)
            raise Refused("withdrawn")  # removed by retention: never published again
        except FileNotFoundError:
            pass
        _remove_stale(fd, report_id)
        try:
            handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fchmod(stream.fileno(), FILE_MODE)
                os.fsync(stream.fileno())
            try:
                os.link(temp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            except FileExistsError:
                if _read_existing(fd, name) == data:
                    return "unchanged"
                raise Refused("conflict") from None
            os.fsync(fd)
            return "published"
        except OSError:
            raise Refused("io_error") from None
        finally:
            try:
                os.unlink(temp, dir_fd=fd)
            except OSError:
                pass
    finally:
        os.close(fd)


def publish(report, directory, report_id=None):
    report_id = report_id or (report.get("report_id") if isinstance(report, dict) else None)
    data = encode(project(report, report_id))
    return write(directory, report_id, data)


def publish_file(path, directory):
    """Publish one stored report file, including legacy files without an ID."""
    path = Path(path)
    if not REPORT_ID.fullmatch(path.stem) or path.suffix != ".json":
        raise Refused("invalid_id")
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise Refused("unsafe_source" if exc.errno == errno.ELOOP else "unreadable") from None
    with os.fdopen(handle, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise Refused("unsafe_source")
        raw = stream.read(MAX_INPUT_BYTES + 1)
    if len(raw) > MAX_INPUT_BYTES:
        raise Refused("too_large")
    try:
        report = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
        raise Refused("malformed") from None
    return publish(report, directory, path.stem)


def _reject_constant(name):
    raise ValueError(name)


def _private_json(path):
    handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(handle, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 65536):
            raise Refused("invalid_config")
        try:
            return json.loads(stream.read(65537).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise Refused("invalid_config") from None


def configured_directory(store):
    """Return the publication directory, or None when publication is off."""
    path = Path(store.base) / CONFIG_NAME
    try:
        os.lstat(path)
    except FileNotFoundError:
        return None
    try:
        config = _private_json(path)
    except OSError:
        raise Refused("invalid_config") from None
    if (not isinstance(config, dict) or set(config) != {"version", "directory"} or config["version"] != 1
            or not isinstance(config["directory"], str) or not config["directory"].startswith("/")
            or len(config["directory"]) > 512 or os.path.normpath(config["directory"]) != config["directory"]):
        raise Refused("invalid_config")
    directory = Path(config["directory"])
    for private in (Path(store.base).resolve(), Path(store.root).resolve(), REPO):
        if directory == private or private in directory.parents or directory in private.parents:
            raise Refused("unsafe_directory")
    return directory


IDENTITY = ("publication_version", "report_id", "schema_version", "title", "status", "target", "started",
            "finished", "maintenance_attempted")
RUN_IDENTITY = ("run_id", "task", "playbook", "check", "rc", "started", "finished", "target")


def _identity(projection):
    """What names a report and its runs; stable across later changes to the projection rules."""
    profile = projection.get("profile")
    return ({key: projection.get(key) for key in IDENTITY}, profile.get("id") if isinstance(profile, dict) else None,
            [{key: run.get(key) for key in RUN_IDENTITY} for run in projection["runs"]])


def is_published(store, report, report_id):
    """True only when ``<report_id>.json`` is a sound publication of this very report (stage 10).

    - publication is configured and its directory passes _open_directory (owner, mode, no link);
    - the file is read as write() reads it (_read_existing: regular file, no link, one link
      after a concurrent writer's window, owner, mode 0640, size), and must also have the
      directory's group, the group the viewer reads with;
    - verify() accepts it, the same check the viewer makes before serving it;
    - it matches the source report's projection: byte for byte as publication would write it
      now, or, for a report published by an earlier version of the projection rules, with
      the same identity (_identity): ID, title, status, target, times, profile and runs.
      The delivery status is never part of a projection, so a changing e-mail status
      cannot make a publication look different.

    Never raises: anything else, including a conflict, means "not published".
    """
    try:
        if not _valid_id(report_id):
            return False
        directory = configured_directory(store)
        if directory is None:
            return False
        expected = project(report, report_id)
        fd = _open_directory(directory)
        try:
            data = _read_existing(fd, report_id + ".json", group=os.fstat(fd).st_gid)
        finally:
            os.close(fd)
        if data == encode(expected):
            return True
        published = verify(report_id, data)
        return _identity(published) == _identity(expected)
    except Exception:  # noqa: BLE001 - only ever decides whether a link is added
        return False


# Refusals worth retrying later: the destination, not the report, was the problem.
TRANSIENT = frozenset(("unsafe_directory", "io_error", "internal_error", "invalid_config"))
MAX_PENDING = 200


def _attempt(store, directory, report=None, report_id=None):
    try:
        if report is not None:
            return publish(report, directory)
        return publish_file(Path(store.history) / (report_id + ".json"), directory)
    except Refused as exc:
        return "refused:" + exc.code
    except Exception:  # noqa: BLE001 - publication must never block the report or e-mail
        return "refused:internal_error"


def _log(result, report_id):
    if result.startswith("refused:"):
        LOG.warning("Report publication refused (%s) for %s", result[8:],
                    report_id if isinstance(report_id, str) and REPORT_ID.fullmatch(report_id) else "unknown report")


def after_save(store, report):
    """Hook for ``Store.save_report``. Never raises and never changes ``report``.

    A publication that failed for a transient reason (directory missing or
    unsafe, I/O error) is queued and retried after the next saved report, or
    with ``retry_pending``. Reports refused for their content are not retried.
    """
    report_id = report.get("report_id") if isinstance(report, dict) else None
    try:
        try:
            directory = configured_directory(store)
        except Refused as exc:
            directory, result = None, "refused:" + exc.code
        else:
            if directory is None:
                return "disabled"
            result = _attempt(store, directory, report=report)
        _log(result, report_id)
        pending = _load_pending(store)
        if result.startswith("refused:") and result[8:] in TRANSIENT and _valid_id(report_id):
            pending.append(report_id)
        elif directory is not None and result in ("published", "unchanged"):
            pending = _retry(store, directory, pending)
        _record_status(store, report_id, result, pending)
        return result
    except Exception:  # noqa: BLE001
        return "refused:internal_error"


def retry_pending(store):
    """Retry queued publications (for the operations CLI, stage 11)."""
    directory = configured_directory(store)
    if directory is None:
        return []
    pending = _retry(store, directory, _load_pending(store))
    _record_status(store, None, "retried", pending)
    return pending


def drop_pending(store, report_ids):
    """Remove withdrawn reports from the retry queue (stage 11). Like the queue itself, never raises."""
    pending = _load_pending(store)
    kept = [x for x in pending if x not in set(report_ids)]
    if kept != pending:
        _record_status(store, None, "withdrawn", kept)
    return len(pending) - len(kept)


def _retry(store, directory, pending):
    remaining = []
    for report_id in pending:
        result = _attempt(store, directory, report_id=report_id)
        _log(result, report_id)
        if result.startswith("refused:") and result[8:] in TRANSIENT:
            remaining.append(report_id)
    return remaining


def _valid_id(value):
    return isinstance(value, str) and REPORT_ID.fullmatch(value) is not None


def _load_pending(store):
    try:
        status = _private_json(Path(store.base) / STATUS_NAME)
    except (OSError, Refused, ValueError):
        return []
    items = status.get("pending") if isinstance(status, dict) else None
    if not isinstance(items, list):
        return []
    return list(dict.fromkeys(x for x in items if _valid_id(x)))[-MAX_PENDING:]


def _record_status(store, report_id, result, pending):
    """Keep the last outcome and the retry queue privately (mode 0600)."""
    status = {"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "result": result,
              "report_id": report_id if _valid_id(report_id) else None,
              "pending": list(dict.fromkeys(pending))[-MAX_PENDING:]}
    temp = Path(store.base) / (".publish-status." + secrets.token_hex(8))
    try:
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(status, stream)
        os.replace(temp, Path(store.base) / STATUS_NAME)
    except OSError:
        try:
            os.unlink(temp)
        except OSError:
            pass
