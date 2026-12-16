"""Non-interactive commands using Sakura's existing inventory and report runner."""
from sakura_lifecycle_lock import lifecycle_lock
import sys
import argparse
import json
import os
import re
import shutil
import subprocess
import uuid

import sakura_console as core
import sakura_jobs as jobs
import sakura_playbooks as pb
import sakura_parameters as parameters
from sakura_language import access_label, audit_summary
from sakura_report_tui import host_detail
from sakura_report_html import (
    OPERATIONS_READ_ONLY, OPERATIONS_CONTROLLED, collect, row_issues,
    display_status, display_delivery, display_title,
)

GENERAL = (
    "diagnostyka.yml", "diagnostyka-rozszerzona.yml", "journal-audyt.yml",
    "oom-audyt.yml", "systemd-audyt.yml", "certyfikaty-audyt.yml",
    "mount-audyt.yml", "ssh-audyt.yml", "sudo-audyt.yml",
    "porty-audyt.yml", "konfiguracja-integralnosc.yml", "wazuh-agent-audyt.yml",
)
APPLICATIONS = {
    "nginx-diagnostyka.yml": ("sakura_nginx_url", "sakura_nginx_services"),
    "mysql-diagnostyka.yml": ("sakura_mysql_services",),
    "postgresql-diagnostyka.yml": ("sakura_postgresql_services",),
    "wazuh-diagnostyka.yml": ("sakura_wazuh_url", "sakura_wazuh_services"),
    "moodle-diagnostyka.yml": ("sakura_moodle_url", "sakura_moodle_services",
                             "sakura_moodle_cron_heartbeat"),
    "keycloak-diagnostyka.yml": ("sakura_keycloak_url", "sakura_keycloak_services"),
    "librenms-diagnostyka.yml": ("sakura_librenms_url", "sakura_librenms_services",
                               "sakura_librenms_poller_heartbeat"),
    "glpi-diagnostyka.yml": ("sakura_glpi_url", "sakura_glpi_services"),
    "apache-diagnostyka.yml": ("sakura_apache_url", "sakura_apache_services"),
    "stalwart-diagnostyka.yml": ("sakura_stalwart_services", "sakura_stalwart_ports", "sakura_stalwart_tls_host"),
    "semaphore-diagnostyka.yml": ("sakura_semaphore_url", "sakura_semaphore_services"),
    "docker-diagnostyka.yml": ("sakura_docker_containers",),
    "php-diagnostyka.yml": ("sakura_php_services",),
    "cron-audyt.yml": ("sakura_cron_services",),
    "backup-weryfikacja.yml": ("sakura_backup_dir",),
}
EXPECTED = (OPERATIONS_READ_ONLY | OPERATIONS_CONTROLLED |
            set(pb.CONTROLLED) | set(pb.REPORTING) | {pb.LEGACY_SECURITY})


def clean(value, limit=500):
    return "".join(c if c.isprintable() else " " for c in str(value))[:limit]


def emit(value):
    print(clean(value), flush=True)


def local_command(store, *args, timeout=60):
    # Never print raw subprocess output; inventory and Vault may contain secrets.
    return subprocess.run(args, cwd=store.root, text=True, capture_output=True,
                          timeout=timeout, env=dict(os.environ,
                          ANSIBLE_CONFIG=str(store.root / "ansible.cfg"),
                          ANSIBLE_LOG_PATH="/dev/null", ANSIBLE_DEBUG="False",
                          ANSIBLE_HOST_KEY_CHECKING="True", LC_ALL="C.UTF-8"))


def revision(root):
    try:
        p = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
                           text=True, capture_output=True, timeout=10)
        value = p.stdout.strip()
        if p.returncode == 0 and re.fullmatch(r"[a-f0-9]{7,40}", value):
            return value
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def target_hosts(store, target):
    groups, hosts = jobs.inventory_targets(store)
    if target not in groups + hosts:
        raise ValueError("Choose an existing, unambiguous inventory host or group.")
    output = jobs.inventory_command(store, "ansible", "all", "-i",
                                    str(store.root / "inventory.ini"),
                                    "--limit", target, "--list-hosts")
    selected = pb.parse_hosts(output)
    if not selected <= set(hosts):
        raise ValueError("Inventory contains unsupported or ambiguous host names.")
    return selected


def group_hosts(store, group):
    groups, _ = jobs.inventory_targets(store)
    if group not in groups:
        return set()
    output = jobs.inventory_command(store, "ansible-inventory", "-i",
                                    str(store.root / "inventory.ini"), "--graph", group)
    _, hosts = jobs.inventory_targets(store)
    names = {line.strip().rsplit("|--", 1)[-1] for line in output.splitlines()}
    return names & set(hosts)


def configured_checks(store, selected):
    # Consume only configured/not configured flags; never return host variables.
    raw = jobs.inventory_command(store, "ansible-inventory", "-i",
                                 str(store.root / "inventory.ini"), "--list")
    data = json.loads(raw)
    hostvars = data.get("_meta", {}).get("hostvars", {})
    if not isinstance(hostvars, dict):
        raise ValueError("Inventory metadata unavailable.")
    return {name: {host for host in selected if any(
                hostvars.get(host, {}).get(key) for key in keys)}
            for name, keys in APPLICATIONS.items()}


def settings_summary(store):
    cfg = store.config()
    if not cfg["smtp_host"]:
        smtp = "not configured"
    else:
        try:
            core.validate_mail(cfg)
            smtp = "configured; syntax valid (delivery not tested)"
        except (ValueError, TypeError, KeyError):
            smtp = "configured; validation failed"
    if not cfg["ssh_key"]:
        key = "not configured"
    else:
        try:
            core.check_key(cfg)
            key = "valid local key file"
        except (ValueError, OSError):
            key = "invalid or unavailable"
    try:
        when = core.valid_time(cfg["time"])
    except (ValueError, TypeError):
        when = "invalid"
    return {"SMTP": smtp, "Unattended SSH key": key, "Daily time": when}


def timer_summary(unit):
    try:
        props = jobs.timer_properties(unit)
    except (OSError, subprocess.SubprocessError):
        return "WARN", "systemd unavailable"
    if "error" in props:
        return "WARN", "systemd unavailable"
    if props.get("LoadState") == "not-found":
        return "SKIP", "not installed"
    active = props.get("ActiveState", "unknown")
    enabled = props.get("UnitFileState", "unknown")
    if active == "active" and enabled == "enabled":
        return "PASS", "active, enabled"
    if active == "inactive" and enabled in ("disabled", "static"):
        return "SKIP", "disabled"
    return "WARN", clean(active) + ", " + clean(enabled)


class Summary:
    def __init__(self):
        self.counts = dict.fromkeys(("PASS", "WARN", "FAIL", "SKIP"), 0)

    def add(self, status, label, detail=""):
        self.counts[status] += 1
        emit(f"[{status}] {label}" + (": " + str(detail) if detail else ""))

    def finish(self):
        emit("SUMMARY " + " ".join(f"{key}={value}" for key, value in self.counts.items()))
        return 1 if self.counts["FAIL"] else 2 if self.counts["WARN"] else 0


def check_local(store, summary):
    emit("=== Controller ===")
    rev = revision(core.REPO)
    summary.add("PASS" if rev != "unknown" else "WARN", "Repository revision", rev)
    try:
        p = local_command(store, "git", "-C", str(core.REPO), "status", "--porcelain")
        summary.add("WARN" if p.returncode or p.stdout else "PASS",
                    "Repository working tree",
                    "modified or unavailable" if p.returncode or p.stdout else "clean")
    except (OSError, subprocess.SubprocessError):
        summary.add("WARN", "Repository working tree", "unavailable")
    for tool in ("ansible", "ansible-playbook", "ansible-inventory", "ansible-vault", "ssh", "systemctl"):
        summary.add("PASS" if shutil.which(tool) else "FAIL", tool,
                    "available" if shutil.which(tool) else "missing")
    try:
        groups, hosts = jobs.inventory_targets(store)
        summary.add("PASS" if hosts else "FAIL", "Inventory",
                    f"{len(hosts)} hosts, {len(groups)} groups")
    except (ValueError, OSError, subprocess.SubprocessError):
        summary.add("FAIL", "Inventory", "validation unavailable")
    for key, value in settings_summary(store).items():
        status = "WARN" if any(x in value for x in ("invalid", "failed")) else (
            "SKIP" if value == "not configured" else "PASS")
        summary.add(status, key, value)
    try:
        p = local_command(store, "loginctl", "show-user", str(os.getuid()),
                          "-p", "Linger", "--value", timeout=10)
        summary.add("PASS" if p.returncode == 0 and p.stdout.strip() == "yes" else "WARN",
                    "User linger", "enabled" if p.returncode == 0 and p.stdout.strip() == "yes" else "not enabled or unavailable")
    except (OSError, subprocess.SubprocessError):
        summary.add("WARN", "User linger", "unavailable")
    state, detail = timer_summary(core.UNIT)
    summary.add(state, "Daily schedule", detail)
    for job in jobs.jobs(store):
        state, detail = timer_summary(jobs.unit_name(job))
        summary.add(state, "Schedule " + job["id"] + " " + job["name"], detail)
    reports = store.reports()
    summary.add("PASS", "Saved reports", len(reports))
    if reports:
        last = store.load_report(reports[0])
        summary.add("PASS", "Last report",
                    f'{display_status(last["status"])} / {display_delivery(last["delivery"]["status"])} (historical)')
    emit("=== Playbook syntax ===")
    choices = dict(jobs.playbook_choices())
    for missing in sorted(EXPECTED - choices.keys()):
        summary.add("FAIL", missing, "missing repository file")
    for name in sorted(choices):
        try:
            p = local_command(store, "ansible-playbook", "-i", str(store.root / "inventory.ini"),
                              str(core.REPO / "playbooks" / name), "--syntax-check")
            summary.add("PASS" if p.returncode == 0 else "FAIL", name,
                        "syntax" if p.returncode == 0 else f"syntax failed (exit {p.returncode})")
        except (OSError, subprocess.SubprocessError):
            summary.add("FAIL", name, "syntax check unavailable or timed out")
    return choices


def check_access(store, inventory_api, selected, summary):
    with store.lock():
        emit("=== SSH and sudo ===")
        _, _, records = inventory_api.load()
        reachable = set()
        for host in sorted(selected):
            if host not in records:
                summary.add("FAIL", host, "not supported by the inventory editor")
                continue
            try:
                ssh, sudo = inventory_api.test_host_access(host, records[host])
                summary.add("PASS" if ssh == "PASS" else "FAIL", host + " SSH", access_label(ssh))
                if ssh == "PASS":
                    reachable.add(host)
                if sudo == "PASS (not saved)":
                    summary.add("WARN", host + " sudo", "PASS; local test status not saved")
                elif sudo == "PASS":
                    summary.add("PASS", host + " sudo", access_label(sudo))
                elif sudo in ("POMIN", "BRAK HASLA"):
                    summary.add("SKIP", host + " sudo", "SSH failed or no stored sudo password")
                else:
                    summary.add("FAIL", host + " sudo", access_label(sudo))
                from sakura_ssh_access import status
                auto_ssh, auto_sudo = status(inventory_api, host, records[host])
                for label, value in (("automation SSH", auto_ssh), ("automation sudo", auto_sudo)):
                    summary.add("FAIL" if value == "FAIL" else "PASS" if value == "PASS" else "SKIP",
                                host + " " + label, value)
            except (ValueError, OSError, subprocess.SubprocessError):
                summary.add("FAIL", host, "access check unavailable")
        return reachable


def report_summary(report, summary, label, expected, details=False):
    hosts, tasks = collect(report)
    for host in sorted(expected):
        row = hosts.get(host)
        if row is None:
            summary.add("FAIL", label + " / " + host, "no measurements")
            continue
        rank, issues = row_issues(row, tasks)
        operation = row.get("operations", {})
        state = "FAIL" if rank == 0 else "WARN" if rank == 1 else "PASS"
        if operation.get("status") == "NA" and rank == 1:
            state = "SKIP"
        status = operation.get("status", "")
        summary.add(state, label + " / " + host,
                    "; ".join([status] + issues).strip("; ") or "completed")
        if details:
            for line in host_detail(host, row, tasks).splitlines()[1:]:
                if line.strip():
                    emit("    " + line)
        else:
            metrics = operation.get("metrics", {})
            if "health" in tasks:
                health = row.get("health", {})
                emit(f'    Disk root={health.get("root", "?")}% | base service results={len(row.get("services", []))}')
            if "audit" in tasks:
                audit = row.get("audit", {})
                emit("    " + audit_summary(audit))
            # Include numeric/boolean summaries, not account/endpoint names or raw lists.
            safe = [f"{key}={len(val) if isinstance(val, list) else val}"
                    for key, val in metrics.items()
                    if (type(val) in (int, float, bool) or isinstance(val, list))
                    and re.fullmatch(r"[A-Za-z0-9 /_-]{1,100}", key)]
            if safe:
                emit("    " + ", ".join(safe))
    if report["status"] == "BŁĄD" and not any(
            row_issues(row, tasks)[0] == 0 for row in hosts.values()):
        summary.add("FAIL", label, "execution or measurement validation failed")


def run_check(store, filename, target, expected, summary, details, mode="Run report"):
    # Only the explicit reviewed check list is accepted here, never arbitrary Apply.
    allowed = set(GENERAL) | set(APPLICATIONS) | {
        "lynis-audyt.yml", "aktualizacje-audyt-szczegolowy.yml", "aktualizacje-dnf.yml"}
    required_mode = "Preview" if filename == "aktualizacje-dnf.yml" else "Run report"
    if filename not in allowed or mode != required_mode:
        raise ValueError("Unsafe diagnostic selection.")
    try:
        found = pb.manual_scope(store, filename, target, mode)
        if found != expected:
            summary.add("FAIL", filename + " / " + target, "target changed")
            return True
        emit("RUN " + filename + " / " + target + " (" + mode + ")")
        report = pb.run_manual(store, filename, target, mode, [], expected,
                               save=False, notify=False, timeout=1200)
        report_summary(report, summary, filename, expected, details)
        return not any(run["rc"] == 124 for run in report["runs"])
    except (ValueError, OSError, subprocess.SubprocessError):
        summary.add("FAIL", filename + " / " + target, "scope or execution unavailable")
        return True


def check(store, args, inventory_api):
    summary = Summary()
    emit("=== Sakura Ansible check ===")
    choices = check_local(store, summary)
    if args.local:
        return summary.finish()
    try:
        selected = target_hosts(store, args.target)
        linux = group_hosts(store, "linux")
    except (ValueError, OSError, subprocess.SubprocessError):
        summary.add("FAIL", "Remote scope", "inventory or target validation failed")
        return summary.finish()
    if not selected <= linux:
        summary.add("FAIL", "Remote scope", "target includes hosts outside Linux")
        return summary.finish()
    emit("=== Remote target: " + args.target + " (" + str(len(selected)) + " hosts) ===")
    reachable = check_access(store, inventory_api, selected, summary)
    for host in sorted(selected - reachable):
        summary.add("SKIP", host + " remaining remote checks", "SSH check failed")
    scopes = [(args.target, selected)] if reachable == selected else [
        (host, {host}) for host in sorted(reachable)]
    emit("=== System and security diagnostics ===")
    for filename in GENERAL + (("lynis-audyt.yml",) if args.deep or args.full else ()):
        if filename in choices:
            for target, hosts in scopes:
                if not run_check(store, filename, target, hosts, summary, args.details):
                    return summary.finish()
    if not (args.deep or args.full):
        summary.add("SKIP", "Lynis", "use --deep or --full")
    emit("=== Configured applications and backup verification ===")
    try:
        configured = configured_checks(store, reachable)
    except (ValueError, OSError, subprocess.SubprocessError, TypeError, AttributeError):
        configured = {}
        summary.add("WARN", "Application inventory settings", "could not validate configuration")
    for name, hosts in configured.items():
        if not hosts:
            summary.add("SKIP", name, "no explicit settings in selected inventory")
        for host in sorted(hosts):
            if name in choices and not run_check(store, name, host, {host}, summary, args.details):
                return summary.finish()
    if args.updates or args.full:
        emit("=== Update audits (metadata refresh only) ===")
        for group, filename, mode in (
                ("ubuntu", "aktualizacje-audyt-szczegolowy.yml", "Run report"),
                ("oracle_linux", "aktualizacje-dnf.yml", "Preview")):
            relevant = reachable & group_hosts(store, group)
            if not relevant:
                summary.add("SKIP", filename, "no compatible selected hosts")
                continue
            # One group run if its complete scope is selected, otherwise exact hosts.
            scopes = [(group, relevant)] if relevant == group_hosts(store, group) else [
                (h, {h}) for h in sorted(relevant)]
            for target, hosts in scopes:
                if filename in choices and not run_check(store, filename, target, hosts, summary, args.details, mode):
                    return summary.finish()
    else:
        summary.add("SKIP", "Update audits", "use --updates or --full (refreshes package indexes)")
    return summary.finish()


def resolve_job(store, value):
    found = [job for job in jobs.jobs(store) if job["id"] == value or job["name"] == value]
    if len(found) != 1:
        raise ValueError("Task not found or name ambiguous; use its ID.")
    return found[0]


def scheduled_kind(filename):
    kind = dict(jobs.playbook_choices()).get(filename)
    if not kind:
        raise ValueError("Playbook not approved for scheduling.")
    return kind


def show_task(store, job):
    state, detail = timer_summary(jobs.unit_name(job))
    filename = jobs.task_label(job["task"]) if jobs.profile_name(job["task"]) else core.TASKS[job["task"]][1] or "daily"
    emit(f'{job["id"]} | {job["name"]} | {filename} | {job["target"]} | '
         f'{job["frequency"]} {job["time"]} | {state}: {detail}')


def edit_task(store, args, old=None):
    if old:
        jobs.assert_disabled(old)
    new = dict(old or {"id": uuid.uuid4().hex[:12], "frequency": "daily", "time": "07:00"})
    for key in ("name", "target", "frequency", "time"):
        value = getattr(args, key, None)
        if value is not None:
            new[key] = value
    if args.playbook:
        new["task"] = scheduled_kind(args.playbook)
    if getattr(args, "profile", None):
        new["task"] = "profile-" + args.profile
    jobs.validate(new)
    if any(job["name"] == new["name"] and job["id"] != new["id"] for job in jobs.jobs(store)):
        raise ValueError("Task name already exists.")
    jobs.selected_hosts(store, new["task"], new["target"])
    jobs.save_job(store, new)
    emit("Saved disabled task: " + new["id"])


def parser():
    p = argparse.ArgumentParser(prog="sakura", description="Sakura Ansible CLI. No arguments opens the existing console.")
    sub = p.add_subparsers(dest="command")
    sub.add_parser("help", help="show this help")
    sub.add_parser("version", help="show the repository revision")
    backup = sub.add_parser("backup", help="manage private controller backups, schedule and retention")
    backups = backup.add_subparsers(dest="backup_action")
    backups.add_parser("create")
    backups.add_parser("list")
    verify = backups.add_parser("verify")
    verify.add_argument("backup_id", nargs="?")
    from sakura_backup_policy import add_arguments
    add_arguments(backups)
    restore = sub.add_parser("restore", help="verify and recover into a new directory")
    restore.add_argument("backup_id", nargs="?")
    restore.add_argument("--destination")
    restore.add_argument("--confirm", choices=["RESTORE"])
    sub.add_parser("update", help="verified controller backup before a fast-forward code update")
    sub.add_parser("servers", help="list inventory host aliases and groups")
    server = sub.add_parser("server", help="show, add, edit, test or remove inventory hosts")
    servers = server.add_subparsers(dest="server_action", required=True)
    for action in ("show", "test", "sudo", "remove", "automation"):
        item = servers.add_parser(action)
        item.add_argument("host")
        if action in ("sudo", "remove", "automation"):
            item.add_argument("--confirm", choices=[{"sudo": "SAVE", "remove": "REMOVE",
                                                     "automation": "AUTHORIZE"}[action]], required=True)
    add = servers.add_parser("add", help="add a host with already provisioned SSH key access")
    add.add_argument("name")
    add.add_argument("--address", required=True)
    add.add_argument("--user", required=True)
    add.add_argument("--port", default="22")
    add.add_argument("--os", choices=["ubuntu", "ol"], required=True)
    add.add_argument("--environment", choices=["test", "production"], required=True)
    add.add_argument("--fingerprint", help="trusted SHA256 SSH host key fingerprint")
    add.add_argument("--sudo-ws", action="store_true", help="use /usr/bin/sudo.ws")
    add.add_argument("--confirm", choices=["ADD"], required=True)
    modify = servers.add_parser("edit", help="edit a saved host; connection changes require SSH and sudo tests")
    modify.add_argument("host")
    modify.add_argument("--name")
    modify.add_argument("--address")
    modify.add_argument("--user")
    modify.add_argument("--port")
    modify.add_argument("--os", choices=["ubuntu", "ol"])
    modify.add_argument("--environment", choices=["test", "production"])
    modify.add_argument("--fingerprint")
    modify.add_argument("--confirm", choices=["EDIT"], required=True)
    completion = sub.add_parser("completion", help="print shell completion setup")
    completion.add_argument("shell", choices=["bash"])
    sub.add_parser("playbooks", help="list playbooks, modes and scheduling approval")
    sub.add_parser("tasks", help="list saved schedules")
    sub.add_parser("status", help="show daily and custom schedule state")
    sub.add_parser("settings", help="show redacted configuration status")
    config = sub.add_parser("config", help="manage validated per-host playbook parameters")
    config_sub = config.add_subparsers(dest="config_action", required=True)
    schema = config_sub.add_parser("schema", help="list supported parameters and examples")
    schema.add_argument("--playbook")
    listing = config_sub.add_parser("list", help="list configured keys without values")
    listing.add_argument("--target", default="linux")
    show = config_sub.add_parser("show", help="show one host's validated effective parameters")
    show.add_argument("host")
    show.add_argument("--playbook")
    setting = config_sub.add_parser("set", help="set one parameter; lists and objects use JSON")
    setting.add_argument("host")
    setting.add_argument("key")
    setting.add_argument("value")
    multiple = config_sub.add_parser("set-many", help="atomically set parameters using one JSON object")
    multiple.add_argument("host")
    multiple.add_argument("values")
    reset = config_sub.add_parser("reset", help="remove a Sakura-managed parameter")
    reset.add_argument("host")
    reset.add_argument("key")
    from sakura_publication import add_arguments as publication_arguments
    publication_arguments(sub)
    housekeeping = sub.add_parser("housekeeping", help="manage SMTP password storage, report retention and retries")
    actions = housekeeping.add_subparsers(dest="action", required=True)
    actions.add_parser("status", help="show policy and counts without exposing credentials")
    actions.add_parser("migrate-smtp", help="encrypt the existing plaintext SMTP password with Sakura Vault")
    policy = actions.add_parser("configure", help="set opt-in housekeeping policy")
    policy.add_argument("--retention-days", type=int)
    policy.add_argument("--keep-latest", type=int)
    policy.add_argument("--retry", choices=["on", "off"])
    prune = actions.add_parser("prune", help="preview retention candidates or explicitly remove them")
    prune.add_argument("--apply", action="store_true")
    prune.add_argument("--confirm", choices=["PRUNE"])
    actions.add_parser("retry", help="retry a bounded batch of due, safe mail failures")
    history = sub.add_parser("history", help="list recent report summaries")
    history.add_argument("--limit", type=int, default=10)
    from sakura_report_profiles import ALLOWED
    profiles = sub.add_parser("reports", help="manage, plan and run report profiles")
    profile_actions = profiles.add_subparsers(dest="profile_action", required=True)
    profile_actions.add_parser("list", help="list built-in and custom profiles")
    profile_actions.add_parser("checks", help="list available checks and schedule eligibility")
    show_profile = profile_actions.add_parser("show", help="show profile checks")
    show_profile.add_argument("profile")
    for action in ("create", "edit"):
        item = profile_actions.add_parser(action)
        item.add_argument("profile")
        item.add_argument("--title", required=action == "create")
        item.add_argument("--checks", nargs="+", choices=sorted(ALLOWED), required=action == "create")
    remove_profile = profile_actions.add_parser("delete")
    remove_profile.add_argument("profile")
    remove_profile.add_argument("--confirm", choices=["DELETE"], required=True)
    for action in ("plan", "run"):
        profile = profile_actions.add_parser(action)
        profile.add_argument("profile")
        profile.add_argument("--target", required=True)
        if action == "run":
            profile.add_argument("--mail", action="store_true", help="send one saved report")
    latest = sub.add_parser("report", help="show latest saved report")
    latest.add_argument("--latest", action="store_true", help="select the latest report (default)")
    ping = sub.add_parser("ping", help="test SSH and sudo")
    ping.add_argument("--target", default="linux")
    discover = sub.add_parser("discover", help="discover infrastructure and propose missing parameters")
    discover.add_argument("--target", default="linux")
    preflight = sub.add_parser("preflight", help="check configured applications before maintenance without changing servers")
    preflight.add_argument("--target", default="linux")
    scan = sub.add_parser("check", help="run controller, syntax and safe fleet diagnostics")
    scan.add_argument("--target", default="linux")
    scan.add_argument("--local", action="store_true", help="controller and syntax checks only")
    scan.add_argument("--deep", action="store_true", help="also run Lynis if installed")
    scan.add_argument("--updates", action="store_true", help="include package audits; may refresh metadata")
    scan.add_argument("--full", action="store_true", help="include --deep and --updates")
    scan.add_argument("--details", action="store_true", help="include selected detailed metrics; may contain internal names")
    run = sub.add_parser("run", help="run one repository playbook, defaulting to report or preview")
    run.add_argument("playbook")
    run.add_argument("--target", "--limit", dest="target", required=True)
    run.add_argument("--packages", nargs="+", default=[])
    run.add_argument("--apply", action="store_true")
    run.add_argument("--confirm", choices=["APPLY"])
    run.add_argument("--mail", action="store_true", help="send the saved report through configured SMTP")
    create = sub.add_parser("createtask", help="save a disabled reporting schedule")
    create.add_argument("--name", required=True)
    selection = create.add_mutually_exclusive_group(required=True)
    selection.add_argument("--playbook")
    selection.add_argument("--profile")
    create.add_argument("--target", required=True)
    create.add_argument("--frequency", choices=list(jobs.DAYS), default="daily")
    create.add_argument("--time", default="07:00")
    edit = sub.add_parser("edittask", help="edit a disabled reporting schedule")
    edit.add_argument("task")
    edit.add_argument("--name")
    selection = edit.add_mutually_exclusive_group()
    selection.add_argument("--playbook")
    selection.add_argument("--profile")
    edit.add_argument("--target")
    edit.add_argument("--frequency", choices=list(jobs.DAYS))
    edit.add_argument("--time")
    for command, description in (
        ("runtask", "run a saved reporting schedule now"),
        ("enabletask", "enable a schedule after an unattended test"),
        ("disabletask", "disable a schedule without interrupting running jobs"),
        ("deletetask", "delete a disabled schedule, keeping its reports"),
    ):
        action = sub.add_parser(command, help=description, description=description)
        action.add_argument("task")
        if command == "deletetask":
            action.add_argument("--confirm", choices=["DELETE"], required=True)
    return p


def configuration_command(store, args):
    action = args.config_action
    if action == "schema":
        for line in parameters.schema_lines(args.playbook):
            print(line)
        return
    if action == "list":
        for host in sorted(target_hosts(store, args.target)):
            emit(host)
            rows = parameters.configuration_lines(store, host)
            for line in rows or ["No explicit supported parameters"]:
                emit("  " + line)
        return
    if action == "show":
        keys = set(parameters.PLAYBOOK_FIELDS.get(args.playbook, [])) if args.playbook else None
        if args.playbook and not keys:
            raise ValueError("No configurable fields for this playbook.")
        emit(args.host)
        for line in parameters.configuration_lines(store, args.host, values=True):
            if keys is None or line.partition(" | ")[0] in keys:
                print("  " + line)
        return
    if action == "set":
        parameters.set_values(store, args.host, {args.key: parameters.decode(args.key, args.value)})
    elif action == "set-many":
        try:
            values = json.loads(args.values)
        except (ValueError, RecursionError):
            raise ValueError("Expected a JSON object of playbook parameters.") from None
        parameters.set_values(store, args.host, parameters.validate_mapping(values))
    elif action == "reset":
        parameters.set_values(store, args.host, remove=[args.key])
    emit("Saved and verified local inventory for " + args.host + ". No playbook executed.")



def main(root, inventory_api, argv=None):
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == "__complete":
        from sakura_completion import complete
        return complete(root, inventory_api, parser(), raw[1:])
    p = parser()
    args = p.parse_args(raw)
    if args.command in (None, "help"):
        p.print_help()
        return 0
    if args.command == "version":
        emit("Sakura Ansible " + revision(core.REPO))
        return 0
    if args.command == "completion":
        from sakura_completion import BASH
        print(BASH)
        return 0
    store = core.Store(root)
    if args.command in ("backup", "restore", "update"):
        from sakura_backup import command
        return command(store, args)
    if args.command == "server":
        from sakura_server_cli import command
        return command(store, inventory_api, args)
    if args.command == "housekeeping":
        from sakura_report_lifecycle import command
        return command(store, args)
    if args.command == "publication":
        from sakura_publication import command
        return command(store, args)
    if args.command == "config":
        configuration_command(store, args)
        return 0
    if args.command == "discover":
        from sakura_discovery import discover
        return discover(store, args.target)
    if args.command == "preflight":
        from sakura_maintenance_gate import preflight
        return preflight(store, args.target)
    if args.command == "reports":
        import sakura_report_profiles as profiles
        import sakura_custom_profiles as custom
        action = args.profile_action
        if action == "list":
            for name, (title, checks) in profiles.definitions(store).items():
                emit(f"{name} | {title} | {len(checks)} checks | " +
                     ("schedule eligible" if set(checks) <= profiles.SCHEDULE_ALLOWED else "manual only"))
            return 0
        if action == "checks":
            for name in sorted(profiles.ALLOWED):
                emit(name + " | " + ("schedule eligible" if name in profiles.SCHEDULE_ALLOWED else "manual only"))
            return 0
        if action == "show":
            title, checks = profiles.validated_definition(args.profile, store)
            emit(title)
            for name in checks:
                emit(name)
            return 0
        if action in ("create", "edit", "delete"):
            with store.lock():
                old = custom.load(store, args.profile) if action != "create" else None
                if action == "delete":
                    custom.delete(store, args.profile, old)
                    emit("Profile deleted; reports retained.")
                else:
                    custom.save(store, args.profile, args.title if args.title is not None else old["title"],
                                args.checks if args.checks is not None else old["checks"], previous=old)
                    emit("Profile saved; no schedule was started.")
            return 0
        with store.lock():
            planned = profiles.plan(store, args.profile, args.target)
        emit("Profile: " + planned["id"] + " | Target: " + planned["target"])
        if planned["refreshes_apt_metadata"]:
            emit("APT metadata refresh only; no package installation.")
        for entry in planned["entries"]:
            emit(entry["check"] + " | " + entry["target"] + " | " + ", ".join(entry["expected_hosts"]))
        for item in planned["skipped"]:
            emit("SKIP " + item["host"] + " | " + item["check"] + " | " + item["reason"])
        if args.profile_action == "plan":
            return 0
        report = profiles.execute(store, args.profile, args.target, notify=args.mail, confirmed_plan=planned,
                         progress=lambda check, scope: emit("RUN " + check + " / " + scope))
        for line in core.render(report).splitlines():
            emit(line)
        emit("Report ID: " + report["report_id"])
        return 1 if report["status"] == "BŁĄD" or report["delivery"]["status"].startswith("Błąd") else 0
    if args.command == "check":
        return check(store, args, inventory_api)
    if args.command == "ping":
        summary = Summary()
        check_access(store, inventory_api, target_hosts(store, args.target), summary)
        return summary.finish()
    if args.command == "servers":
        _, _, hosts = inventory_api.load()
        for name, rec in sorted(hosts.items()):
            emit(name + " | " + ", ".join(rec["groups"]))
    elif args.command == "playbooks":
        for name, kind in jobs.playbook_choices():
            emit(name + " | " + "/".join(pb.modes(name)) + " | " +
                 ("schedulable" if kind else "manual only"))
    elif args.command == "settings":
        for key, value in settings_summary(store).items():
            emit(key + ": " + value)
    elif args.command in ("tasks", "status"):
        if args.command == "status":
            state, detail = timer_summary(core.UNIT)
            emit("Daily schedule | " + state + ": " + detail)
        for job in jobs.jobs(store):
            show_task(store, job)
    elif args.command == "history":
        if not 1 <= args.limit <= 100:
            raise ValueError("History limit must be from 1 to 100.")
        paths = store.reports()[:args.limit]
        if not paths:
            emit("No saved reports.")
            return 0
        unreadable = 0
        for path in paths:
            label, ok = core.history_entry(store, path, finished=True)
            emit(label)
            unreadable += int(not ok)
        if unreadable:
            emit(f"Unreadable reports: {unreadable}. Files retained.")
            return 1
    elif args.command == "report":
        paths = store.reports()
        if not paths:
            raise ValueError("No saved reports.")
        _, details = core.history_details(store, paths[0])
        for line in details.splitlines():
            emit(line)
    elif args.command == "run":
        if args.playbook not in dict(jobs.playbook_choices()):
            raise ValueError("Unknown repository playbook.")
        modes = pb.modes(args.playbook)
        if args.apply:
            mode = "Apply" if "Apply" in modes else "Run as written"
            if mode not in modes or args.confirm != "APPLY":
                raise ValueError("Apply requires a supported mode and --confirm APPLY.")
        else:
            if args.confirm or modes == ("Run as written",):
                raise ValueError("This playbook requires explicit --apply --confirm APPLY.")
            mode = modes[0]
        if args.packages and args.playbook != pb.PACKAGES:
            raise ValueError("--packages is only for the selected-packages playbook.")
        expected = pb.manual_scope(store, args.playbook, args.target, mode, args.packages)
        emit("Target: " + args.target + " | " + mode + " | Hosts: " + ", ".join(sorted(expected)))
        if args.apply:
            emit("Applying explicit inventory settings. Verify backups and maintenance scope.")
        report = pb.run_manual(store, args.playbook, args.target, mode, args.packages,
                               expected, notify=args.mail)
        for line in core.render(report).splitlines():
            emit(line)
        return 1 if report["status"] == "BŁĄD" or report["delivery"]["status"].startswith("Błąd") else 0
    elif args.command == "createtask":
        with lifecycle_lock(store), store.lock():
            edit_task(store, args)
    elif args.command == "edittask":
        with lifecycle_lock(store), store.lock():
            edit_task(store, args, resolve_job(store, args.task))
    elif args.command == "runtask":
        job = resolve_job(store, args.task)
        jobs.selected_hosts(store, job["task"], job["target"])
        report = jobs.run_job(store, job)
        for line in core.render(report).splitlines():
            emit(line)
        return 1 if report["status"] == "BŁĄD" or report["delivery"]["status"].startswith("Błąd") else 0
    elif args.command == "enabletask":
        jobs.enable_job(store, resolve_job(store, args.task))
        emit("Schedule enabled after unattended test.")
    elif args.command == "disabletask":
        with lifecycle_lock(store), store.lock():
            job = resolve_job(store, args.task)
            from sakura_custom_schedule import disable
            disable(store, job)
        emit("Schedule disabled; a running report is not interrupted.")
    elif args.command == "deletetask":
        with lifecycle_lock(store), store.lock():
            job = resolve_job(store, args.task)
            jobs.assert_disabled(job)
            from sakura_custom_schedule import current_units
            current_units(store, job)
            for path in jobs.unit_paths(job):
                path.unlink(missing_ok=True)
            core.systemctl("daemon-reload")
            jobs.job_path(store, job["id"]).unlink()
        emit("Task deleted; reports retained.")
    return 0
