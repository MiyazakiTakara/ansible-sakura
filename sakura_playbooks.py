"""Manual playbook execution from the console, using the existing report runner."""
import json
import re
import subprocess

from sakura_jobs import inventory_command, inventory_targets, playbook_choices
from sakura_report_html import OPERATIONS_READ_ONLY, OPERATIONS_CONTROLLED
import sakura_maintenance_gate as gate


FULL = "aktualizacje-instalacja.yml"
PACKAGES = "aktualizacje-pakiety.yml"
SECURITY = "aktualizacje-security-kontrolowane.yml"
REBOOT = "restart-kontrolowany.yml"
LEGACY_SECURITY = "aktualizacje-security.yml"
CONTROLLED = (FULL, PACKAGES, SECURITY, REBOOT)
REPORTING = ("diagnostyka.yml", "aktualizacje-audyt-szczegolowy.yml", "aktualizacje-audyt.yml")


def modes(filename):
    if filename in CONTROLLED or filename in OPERATIONS_CONTROLLED:
        return ("Preview", "Apply")
    if filename == LEGACY_SECURITY:
        return ("Preview",)
    if filename in REPORTING or filename in OPERATIONS_READ_ONLY:
        return ("Run report",)
    return ("Run as written",)


def manual_arguments(filename, mode, packages=()):
    if mode not in modes(filename):
        raise ValueError("Invalid execution mode for this playbook.")
    variables = {}
    args = []
    if filename in OPERATIONS_CONTROLLED or filename in OPERATIONS_READ_ONLY:
        variables["sakura_apply"] = mode == "Apply"
        variables["allow_production"] = mode == "Apply"
    if filename in CONTROLLED or filename == LEGACY_SECURITY:
        variables["target_hosts"] = "ubuntu"
    if filename in CONTROLLED:
        variables["allow_production"] = mode == "Apply"
    if filename in (FULL, PACKAGES) and mode == "Preview":
        args.append("--check")
    if filename == SECURITY:
        variables["security_install"] = mode == "Apply"
    if filename == REBOOT:
        variables["reboot_now"] = mode == "Apply"
    if filename == PACKAGES:
        if not packages or any(not re.fullmatch(r"[a-z0-9][a-z0-9+.-]+", p) for p in packages):
            raise ValueError("Enter package names separated by spaces (no wildcards or options).")
        if mode == "Apply" and any(re.match(r"^(wazuh|zabbix)(-|$)", p) for p in packages):
            raise ValueError("Wazuh and Zabbix packages require their separate maintenance procedure.")
        variables["packages"] = list(packages)
    if variables:
        args += ["-e", json.dumps(variables)]
    return args


def parse_hosts(output):
    """Parse only the host lists emitted by Ansible --list-hosts."""
    lines = output.splitlines()
    found = set()
    seen = False
    for i, line in enumerate(lines):
        match = re.fullmatch(r"\s*hosts \((\d+)\):\s*", line)
        if not match:
            continue
        seen = True
        count = int(match[1])
        names = [name.strip() for name in lines[i+1:i+1+count]]
        if len(names) != count or len(set(names)) != count or any(
                not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", name) for name in names):
            raise ValueError("Could not validate Ansible host list.")
        found.update(names)
    if not seen or not found:
        raise ValueError("No matching hosts for this playbook.")
    return found


def manual_scope(store, filename, target, mode, packages=()):
    from sakura_console import REPO
    if filename not in dict(playbook_choices()):
        raise ValueError("Playbook not found in the repository.")
    groups, hosts = inventory_targets(store)
    if target not in groups + hosts:
        raise ValueError("Choose an existing, unambiguous inventory host or group.")
    inventory = str(store.root / "inventory.ini")
    expected = parse_hosts(inventory_command(store, "ansible", "all", "-i", inventory,
                                             "--limit", target, "--list-hosts"))
    args = manual_arguments(filename, mode, packages)
    actual = parse_hosts(inventory_command(store, "ansible-playbook", "-i", inventory,
                                           str(REPO / "playbooks" / filename),
                                           "--limit", target, *args, "--list-hosts"))
    if actual != expected:
        raise ValueError("Playbook does not cover every selected host. Choose a compatible target.")
    return expected


def run_manual(store, filename, target, mode, packages, confirmed_hosts, progress=None,
               *, save=True, notify=True, timeout=None):
    from sakura_console import now, run_status
    with store.lock():
        started = now()
        cfg = store.config()
        task = dict(playbook_choices()).get(filename) or filename
        guarded = filename in gate.PROTECTED and mode == "Apply"
        checks = []
        attempted = False
        execution_target = target
        try:
            expected = manual_scope(store, filename, target, mode, packages)
            if expected != confirmed_hosts:
                raise ValueError("Inventory changed since confirmation. Review the target again.")
            if guarded:
                if len(expected) != 1:
                    raise ValueError("Guarded Apply requires one host. Use Preview for a group.")
                execution_target = next(iter(expected))
                if manual_scope(store, filename, execution_target, mode, packages) != expected:
                    raise ValueError("Host scope changed before maintenance.")
                plan, problems = gate.plan(store, execution_target)
                checks.extend(gate.run_phase(store, cfg, execution_target, plan, problems, "Before", progress))
                if not gate.passed(checks):
                    raise ValueError("Application preflight blocked Apply. No maintenance executed.")
                if (manual_scope(store, filename, target, mode, packages) != expected
                        or manual_scope(store, filename, execution_target, mode, packages) != expected
                        or gate.plan(store, execution_target) != (plan, problems)):
                    checks.append(gate.record(execution_target, "configuration", "Before", "ERROR",
                                              "Scope or application settings changed"))
                    raise ValueError("Configuration changed after preflight. No maintenance executed.")
            attempted = True
            result = store.run_one(task, cfg, False, target=execution_target, playbook=filename,
                                   extra_args=manual_arguments(filename, mode, packages),
                                   progress=progress, **({'timeout': timeout} if timeout is not None else {}))
            result["expected_hosts"] = sorted(expected)
            found = {host for event in result["events"] if event["type"] == "stats"
                     for host in event["hosts"]}
            if found != expected:
                result["rc"] = result["rc"] or 1
                result["note"] = "Execution did not cover exactly the selected hosts."
                for host in sorted(expected - found):
                    result["events"].append({"type": "failure", "host": host, "ignored": False})
        except (ValueError, OSError, subprocess.SubprocessError, TypeError, KeyError) as exc:
            result = {"task": task, "rc": 1, "events": [],
                      "note": str(exc) if isinstance(exc, ValueError) else "Unable to run: " + type(exc).__name__}
        if guarded and attempted:
            if result["rc"] == 124:
                checks.append(gate.record(execution_target, "remaining checks", "After", "UNKNOWN",
                                          "Maintenance interrupted or timed out; verify remote state manually"))
            else:
                try:
                    current = gate.plan(store, execution_target)
                    if current != (plan, problems):
                        checks.append(gate.record(execution_target, "configuration", "After", "ERROR",
                                                  "Application settings changed; comparison unavailable"))
                    else:
                        checks.extend(gate.run_phase(store, cfg, execution_target, plan, problems, "After", progress))
                except (ValueError, OSError, subprocess.SubprocessError, TypeError, KeyError):
                    checks.append(gate.record(execution_target, "configuration", "After", "ERROR",
                                              "Post-maintenance checks unavailable"))
        report = {"title": filename + " | " + mode, "target": target,
                  "started": started, "finished": now(), "runs": [result],
                  "status": run_status([result]), "delivery": {"status": "Nie wysłano"}}
        if guarded:
            report["application_checks"] = checks
            report["maintenance_attempted"] = attempted
            if (not attempted or not gate.passed(checks)
                    or not any(item["phase"] == "After" for item in checks)):
                report["status"] = "BŁĄD"
        return store.save_report(report, cfg if notify else {**cfg, 'smtp_host': ''}) if save else report


def playbook_action(ui, store, filename, show_report):
    groups, hosts = inventory_targets(store)
    targets = [("Group: " + x, x) for x in groups] + [("Host: " + x, x) for x in hosts]
    if not targets:
        raise ValueError("No selectable inventory targets.")
    target = targets[ui.menu("Target", [label for label, _ in targets])][1]
    choices = modes(filename)
    mode = choices[ui.menu("Execution mode", list(choices))]
    packages = ui.input("Packages", "Package names separated by spaces").split() if filename == PACKAGES else []
    ui.busy("Checking playbook and target...")
    expected = manual_scope(store, filename, target, mode, packages)
    if filename in gate.PROTECTED and mode == "Apply" and len(expected) != 1:
        raise ValueError("Guarded Apply requires one host. Use Preview for a group.")
    details = [filename, "Mode: " + mode, "Target: " + target,
               "Hosts (" + str(len(expected)) + "):", *sorted(expected)]
    if filename in gate.PROTECTED and mode == "Apply":
        details += ["", "Application checks must pass before maintenance.",
                    "The same checks run again afterward. No automatic rollback."]
    if packages:
        details += ["Packages: " + ", ".join(packages)]
    if filename in OPERATIONS_CONTROLLED:
        details += ["", "Uses explicit operation settings from inventory host_vars.",
                    "Review those settings before applying."]
    if mode in ("Apply", "Run as written"):
        details += ["", "This can change servers or restart services.",
                    "Verify backups, maintenance window and playbook contents."]
    elif mode == "Preview":
        details += ["", "No package installation or reboot is requested.",
                    "Ansible check mode is not a sandbox; read checks may still run."]
    else:
        if filename in OPERATIONS_READ_ONLY:
            details += ["", "Runs the selected checks using inventory settings."]
        elif filename == "diagnostyka.yml":
            details += ["", "Checks base services, disks and system health."]
        else:
            details += ["", "This report may refresh APT indexes."]
    risky = mode in ("Apply", "Run as written")
    if not ui.message("Review execution", "\n".join(details),
                      confirm="continue" if risky else "run"):
        return
    if risky and ui.input("Confirm execution", "Type APPLY to execute (Esc: cancel)") != "APPLY":
        return

    def progress(elapsed, count, task):
        h, w = ui.frame("Running playbook", "Waiting for Ansible to finish.")
        if h < 10 or w < 32:
            ui.put(3, 2, "Enlarge the terminal.")
        else:
            ui.put(4, 2, filename)
            ui.put(5, 2, "Target: " + target + " | " + mode)
            ui.put(6, 2, f"Elapsed: {elapsed // 60:02d}:{elapsed % 60:02d} | Tasks started: {count}")
            ui.put(7, 2, "Last started: " + task)
        ui.s.refresh()

    show_report(ui, run_manual(store, filename, target, mode, packages, expected, progress=progress))
