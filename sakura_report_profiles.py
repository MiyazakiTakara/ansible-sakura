"""Read-only composite report profiles, using the existing runner and lock.

Built-in profiles are code-owned; registration alone is not permission to run.
No arbitrary playbook, extra variables, Apply, timer installation or implicit mail.
"""
from types import MappingProxyType
import re
import subprocess

from sakura_report_registry import OPERATIONS_READ_ONLY

VERSION = 1
HEALTH = ("diagnostyka.yml", "diagnostyka-rozszerzona.yml", "oom-audyt.yml",
          "systemd-audyt.yml", "journal-audyt.yml", "mount-audyt.yml")
SECURITY = ("ssh-audyt.yml", "sudo-audyt.yml", "porty-audyt.yml",
            "wazuh-agent-audyt.yml", "certyfikaty-audyt.yml", "konfiguracja-integralnosc.yml")
APPLICATIONS = ("nginx-diagnostyka.yml", "apache-diagnostyka.yml", "mysql-diagnostyka.yml",
                "postgresql-diagnostyka.yml", "wazuh-diagnostyka.yml", "moodle-diagnostyka.yml",
                "keycloak-diagnostyka.yml", "librenms-diagnostyka.yml", "glpi-diagnostyka.yml",
                "stalwart-diagnostyka.yml", "semaphore-diagnostyka.yml",
                "docker-diagnostyka.yml", "php-diagnostyka.yml", "cron-audyt.yml")
BACKUP = ("backup-weryfikacja.yml",)
UPDATES = ("aktualizacje-audyt-szczegolowy.yml",)
PROFILES = MappingProxyType({
    "health": ("Infrastructure health", HEALTH),
    "security": ("Security audit", SECURITY),
    "applications": ("Application diagnostics", APPLICATIONS),
    "backup": ("Backup verification", BACKUP),
    "comprehensive": ("Comprehensive infrastructure report", HEALTH + SECURITY + APPLICATIONS + BACKUP),
    "updates": ("Ubuntu update audit (refresh APT metadata)", UPDATES),
})
ALLOWED = frozenset(HEALTH + SECURITY + APPLICATIONS + BACKUP + UPDATES)
OPTIONAL = frozenset(APPLICATIONS + BACKUP)
TASK_NAMES = {"diagnostyka.yml": "health", UPDATES[0]: "audit"}
MAX_RUNS = 512
RUN_TIMEOUT = 900


def validated_definition(name):
    if not isinstance(name, str) or name not in PROFILES:
        raise ValueError("Unknown report profile.")
    title, checks = PROFILES[name]
    if (not checks or len(set(checks)) != len(checks) or not set(checks) <= ALLOWED
            or not set(checks) <= OPERATIONS_READ_ONLY | {"diagnostyka.yml", UPDATES[0]}):
        raise ValueError("Unsafe report profile definition.")
    return title, checks


def plan(store, name, target):
    """Plan with local inventory only. Values/secrets never enter the plan."""
    from sakura_cli import target_hosts, group_hosts, configured_checks
    from sakura_jobs import TARGET, playbook_choices
    from sakura_playbooks import modes

    title, checks = validated_definition(name)
    if not isinstance(target, str) or not re.fullmatch(TARGET, target):
        raise ValueError("Choose one inventory host or group.")
    selected = target_hosts(store, target)
    if not selected or not selected <= group_hosts(store, "linux"):
        raise ValueError("Report profiles require a nonempty Linux inventory target.")
    choices = dict(playbook_choices())
    if any(check not in choices or modes(check) != ("Run report",) for check in checks):
        raise ValueError("A profile check is missing or is no longer read-only.")
    configured = configured_checks(store, selected) if OPTIONAL.intersection(checks) else {}
    ubuntu = group_hosts(store, "ubuntu") if UPDATES[0] in checks else set()
    entries, skipped = [], []
    for check in checks:
        if check in OPTIONAL:
            if check not in configured:
                raise ValueError("Application applicability metadata unavailable.")
            applicable = configured[check]
            reason = "not_configured"
        elif check in UPDATES:
            applicable = selected & ubuntu
            reason = "unsupported_os"
        else:
            applicable = selected
            reason = "not_applicable"
        if not applicable <= selected:
            raise ValueError("Check applicability exceeds selected scope.")
        skipped.extend({"check": check, "host": host, "reason": reason}
                       for host in sorted(selected - applicable))
        # One group execution when it covers exactly the selected scope.
        # Otherwise use only exact inventory aliases, never arbitrary patterns.
        scopes = [(target, applicable)] if applicable == selected else [
            (host, {host}) for host in sorted(applicable)]
        for scope, hosts in scopes:
            entries.append({"check": check, "target": scope, "expected_hosts": sorted(hosts)})
        if len(entries) > MAX_RUNS:
            raise ValueError("Profile plan is too large; choose a smaller inventory group.")
    covered = {host for entry in entries for host in entry["expected_hosts"]}
    return {"id": name, "version": VERSION, "title": title, "target": target,
            "expected_hosts": sorted(selected), "checks": list(checks),
            "entries": entries, "skipped": skipped, "uncovered_hosts": sorted(selected - covered),
            "refreshes_apt_metadata": UPDATES[0] in checks}


def unexecuted(entry, note):
    return {"task": TASK_NAMES.get(entry["check"], entry["check"]), "playbook": entry["check"],
            "target": entry["target"], "expected_hosts": entry["expected_hosts"],
            "rc": 1, "events": [], "note": note, "not_run": True}


def verify_result(result, entry):
    """Keep only results belonging to this approved scope."""
    expected = set(entry["expected_hosts"])
    found, retained = set(), []
    unexpected = False
    for event in result["events"]:
        if event["type"] == "stats":
            hosts = event["hosts"]
            found.update(hosts)
            unexpected |= bool(set(hosts) - expected)
            retained.append({**event, "hosts": {h: s for h, s in hosts.items() if h in expected}})
        elif event.get("host") in expected:
            retained.append(event)
        else:
            unexpected = True
    result["events"] = retained
    result["expected_hosts"] = sorted(expected)
    result["target"] = entry["target"]
    if found != expected or unexpected:
        result["rc"] = result["rc"] or 1
        result["note"] = "Execution did not cover exactly the planned hosts."
    return unexpected


def execute(store, name, target, *, notify=False, confirmed_plan=None, progress=None):
    """Execute a fresh or explicitly reviewed plan; save exactly one report.

    Scope and applicability are revalidated before each run. A timeout,
    interruption or changed scope stops subsequent executions; their absence is
    explicitly recorded. Ordinary failed checks do not hide later diagnostics.
    """
    from sakura_console import now, run_status
    from sakura_cli import target_hosts, group_hosts, configured_checks
    from sakura_playbooks import manual_scope, manual_arguments

    with store.lock():
        planned = plan(store, name, target)
        if confirmed_plan is not None and planned != confirmed_plan:
            raise ValueError("Profile scope changed since review; inspect a new plan.")
        started, cfg = now(), store.config()
        runs, stop = [], None
        selected = set(planned["expected_hosts"])
        applicable = {check: {host for entry in planned["entries"] if entry["check"] == check
                              for host in entry["expected_hosts"]} for check in planned["checks"]}
        for entry in planned["entries"]:
            check, scope = entry["check"], entry["target"]
            expected = set(entry["expected_hosts"])
            if stop:
                runs.append(unexecuted(entry, stop))
                continue
            try:
                if progress:
                    progress(check, scope)
                if (target_hosts(store, target) != selected or
                        not selected <= group_hosts(store, "linux")):
                    raise ValueError("Selected inventory scope changed.")
                if check in OPTIONAL and configured_checks(store, selected).get(check) != applicable[check]:
                    raise ValueError("Application applicability changed.")
                if check in UPDATES and (selected & group_hosts(store, "ubuntu")) != applicable[check]:
                    raise ValueError("Ubuntu scope changed.")
                if manual_scope(store, check, scope, "Run report") != expected:
                    raise ValueError("Playbook scope changed.")
            except (ValueError, OSError, subprocess.SubprocessError, KeyError, TypeError):
                stop = "Scope or applicability validation failed; further checks not run."
                runs.append(unexecuted(entry, stop))
                continue
            except KeyboardInterrupt:
                stop = "Profile interrupted; further checks not run."
                runs.append(unexecuted(entry, stop))
                continue
            try:
                result = store.run_one(TASK_NAMES.get(check, check), cfg, False,
                                       target=scope, playbook=check,
                                       extra_args=manual_arguments(check, "Run report"),
                                       timeout=RUN_TIMEOUT)
                result["playbook"] = check
                result["task"] = TASK_NAMES.get(check, check)
                if verify_result(result, entry):
                    stop = "Unexpected result scope; further checks not run."
                if result["rc"] == 124:
                    stop = "Profile timed out or was interrupted; further checks not run."
            except KeyboardInterrupt:
                result = unexecuted(entry, "Profile interrupted during execution; result unavailable.")
                result["not_run"] = False
                result["rc"] = 124
                stop = "Profile interrupted; further checks not run."
            except (ValueError, OSError, subprocess.SubprocessError, KeyError, TypeError):
                result = unexecuted(entry, "Diagnostic execution unavailable.")
                result["not_run"] = False
            runs.append(result)
        status = run_status(runs)
        if status == "OK" and planned["uncovered_hosts"]:
            status = "OSTRZEŻENIE"
        report = {"title": planned["title"], "target": target, "started": started,
                  "finished": now(), "runs": runs, "status": status, "profile": planned,
                  "delivery": {"status": "Nie wysłano"}}
        return store.save_report(report, cfg if notify else {**cfg, "smtp_host": ""})
