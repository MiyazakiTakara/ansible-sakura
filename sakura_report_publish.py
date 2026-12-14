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

from sakura_report_model import REPORT_ID
from sakura_report_registry import CHECKS, HOST, SAFE, STATES, VERSION as CONTRACT_VERSION, validate_operation
from sakura_report_rules import LEVELS

FORMAT_VERSION = 1
CONFIG_NAME = "publish.json"
STATUS_NAME = "publish-status.json"
MAX_INPUT_BYTES = 32 * 1024 * 1024
MAX_OUTPUT_BYTES = 16 * 1024 * 1024
FILE_MODE = 0o640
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
GATE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,80}")
PROFILE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}")
UNIT_NAME = re.compile(r"[A-Za-z0-9_.@:\\-]+\.service")
PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?")
PACKAGE_VERSION = re.compile(r"[A-Za-z0-9.+:~-]+")
SERVICE = re.compile(r"(ssh|sshd|cron|crond|systemd-journald): "
                     r"(active|inactive|failed|activating|deactivating|unknown)")
# Free-text notes and recommendations: no paths, addresses or markup.
NOTE = re.compile(r"[A-Za-z0-9 _.,;:()'+%-]*")
STATS_KEYS = ("ok", "changed", "failures", "unreachable", "skipped", "rescued", "ignored")
AUDIT_COUNTS = ("kandydaci", "ubuntu_security", "symulacja_upgrade", "symulacja_nieaktualizowane")
LEGACY_TASKS = {"health": "diagnostyka.yml", "audit": "aktualizacje-audyt-szczegolowy.yml"}
EXECUTION = frozenset(("complete", "partial", "failed", "not_run", "skipped", "not_recorded"))
MEASUREMENT = STATES | {"NOT_RECORDED", "NOT_CONFIGURED"}
PHASES = frozenset(("run", "profile", "report", "Before", "After"))
SKIP_REASONS = frozenset(("not_configured", "unsupported_os", "not_applicable"))
DIRECTIONS = frozenset(("higher_is_worse", "lower_is_worse", "outside_range"))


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


def _hosts(value):
    if not isinstance(value, list) or len(value) > 5000 or not all(_host(h) for h in value):
        raise Refused("malformed")
    return list(value)


class _Projection:
    def __init__(self):
        self.withheld = {"events": 0, "metrics": 0, "notes": 0, "findings_metric": 0}
        self.metric_keys = {}

    def note(self, value):
        if value in ("", None):
            return ""
        if _text(value, 200, NOTE):
            return value
        self.withheld["notes"] += 1
        return "Details withheld."

    def operations(self, filename, version, event):
        check = CHECKS.get(filename)
        host = event.get("host") if _host(event.get("host")) else None
        status = event.get("status") if event.get("status") in STATES else None
        if host is None:
            self.withheld["events"] += 1
            return {"type": "withheld"}
        if check is None or check.adapter != "operations":
            reason = "unregistered"
        elif version is not None and not _int(version, 1, CONTRACT_VERSION):
            reason = "contract"
        elif not validate_operation(filename, event):
            reason = "invalid"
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
        out = {"host": item["host"], "playbook": name, "phase": item["phase"],
               "status": item["status"], "note": self.note(item.get("note")), "metrics": {}}
        metrics = item.get("metrics") or {}
        if metrics:
            event = {"type": "operations", "host": item["host"], "status": item["status"], "metrics": metrics}
            if validate_operation(name, event):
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


def _profile(profile):
    try:
        if not isinstance(profile, dict) or not _text(profile["id"], 81, PROFILE_ID):
            raise Refused("malformed")
        if not _int(profile["version"], 1, 10**6) or not _text(profile["title"], 200):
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
        return {"id": profile["id"], "version": profile["version"], "title": profile["title"],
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
            if not _text(item["recommendation"], 300, NOTE):
                raise Refused("malformed")
            out.update(rule_id=item["rule_id"], severity=item["severity"],
                       recommendation=item["recommendation"])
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
            out["policies"] = _policies(value["policies"])
        return out
    except (KeyError, TypeError, AttributeError):
        raise Refused("malformed") from None


def _policies(items):
    """Rules v4 (ADR 0001): applied threshold policies, passed through when valid."""
    if not isinstance(items, list) or len(items) > 200:
        raise Refused("malformed")
    out = []
    for item in items:
        if (not isinstance(item, dict) or set(item) - {"name", "unit", "direction", "warning", "high", "rule_id"}
                or not _text(item.get("name"), 41, POLICY) or not _text(item.get("unit"), 20, POLICY)
                or item.get("direction") not in DIRECTIONS):
            raise Refused("malformed")
        for key in ("warning", "high"):
            value = item.get(key)
            numbers = value if isinstance(value, list) else [value]
            if not 1 <= len(numbers) <= 2 or not all(
                    type(n) in (int, float) and math.isfinite(n) and abs(n) <= 10**12 for n in numbers):
                raise Refused("malformed")
        if "rule_id" in item and not _text(item["rule_id"], 90, RULE_ID):
            raise Refused("malformed")
        out.append(dict(item))
    return out


def project(report, report_id):
    """Return the allow-listed projection of one saved report. Raises Refused."""
    if not isinstance(report_id, str) or not REPORT_ID.fullmatch(report_id):
        raise Refused("invalid_id")
    if not isinstance(report, dict) or not isinstance(report.get("runs"), list) or len(report["runs"]) > 5000:
        raise Refused("malformed")
    if "report_id" in report and report["report_id"] != report_id:
        raise Refused("id_mismatch")
    if not _text(report.get("title"), 200) or report.get("status") not in REPORT_STATUSES:
        raise Refused("malformed")
    if not _time(report.get("started")) or not _time(report.get("finished")):
        raise Refused("malformed")
    target = report.get("target")
    if target is not None and not _text(target, 63, TARGET):
        raise Refused("malformed")
    schema = report.get("schema_version")
    if schema is not None and not _int(schema, 1, 10**6):
        raise Refused("malformed")
    projection = _Projection()
    try:
        runs = [projection.run(index, run) for index, run in enumerate(report["runs"], 1)]
        out = {"publication_version": FORMAT_VERSION, "report_id": report_id, "schema_version": schema,
               "title": report["title"], "status": report["status"], "target": target,
               "started": report["started"], "finished": report["finished"], "runs": runs}
        if report.get("profile") is not None:
            out["profile"] = _profile(report["profile"])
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


def _open_directory(directory):
    path = Path(directory)
    if not path.is_absolute() or os.path.realpath(path) != str(path):
        raise Refused("unsafe_directory")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise Refused("unsafe_directory") from None
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        os.close(fd)
        raise Refused("unsafe_directory")
    return fd


def _read_existing(fd, name):
    try:
        handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except OSError:
        raise Refused("conflict") from None
    with os.fdopen(handle, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_OUTPUT_BYTES:
            raise Refused("conflict")
        return stream.read(MAX_OUTPUT_BYTES + 1)


def write(directory, report_id, data):
    """Atomically create ``<report_id>.json``; identical content is a no-op."""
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
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fchmod(stream.fileno(), FILE_MODE)
                os.fsync(stream.fileno())
            try:
                # link() never replaces an existing name, so a concurrent
                # publication of the same ID cannot be overwritten.
                os.link(temp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            except FileExistsError:
                if _read_existing(fd, name) == data:
                    return "unchanged"
                raise Refused("conflict") from None
            os.fsync(fd)
            return "published"
        finally:
            try:
                os.unlink(temp, dir_fd=fd)
            except FileNotFoundError:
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
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 4096):
            raise Refused("invalid_config")
        try:
            return json.loads(stream.read(4097).decode("utf-8"))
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


def after_save(store, report):
    """Hook for ``Store.save_report``. Never raises and never changes ``report``."""
    try:
        directory = configured_directory(store)
        if directory is None:
            return "disabled"
        result = publish(report, directory)
    except Refused as exc:
        result = "refused:" + exc.code
    except Exception:  # noqa: BLE001 - publication must never block the report or e-mail
        result = "refused:internal_error"
    report_id = report.get("report_id") if isinstance(report, dict) else None
    if result.startswith("refused:"):
        LOG.warning("Report publication refused (%s) for %s", result[8:],
                    report_id if isinstance(report_id, str) and REPORT_ID.fullmatch(report_id) else "unknown report")
    _record_status(store, report_id, result)
    return result


def _record_status(store, report_id, result):
    """Keep the last outcome privately for the operations CLI (stage 11)."""
    status = {"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "result": result,
              "report_id": report_id if isinstance(report_id, str) and REPORT_ID.fullmatch(report_id) else None}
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
