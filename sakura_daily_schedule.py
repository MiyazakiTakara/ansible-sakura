"""Guarded activation of the existing daily report timer."""
from sakura_lifecycle_lock import serialized
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

import sakura_console as core
from sakura_jobs import inventory_command
from sakura_playbooks import parse_hosts
from sakura_backup import directory, regular

TIMER = core.UNIT + ".timer"
SERVICE = core.UNIT + ".service"


def paths():
    folder = Path.home() / ".config/systemd/user"
    return folder / SERVICE, folder / TIMER


def properties(name):
    result = core.systemctl("show", name,
                            "--property=LoadState,ActiveState,UnitFileState,FragmentPath,DropInPaths,NeedDaemonReload",
                            check=False)
    state = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    if state.get("LoadState") == "not-found":
        return state
    if result.returncode or state.get("LoadState") != "loaded":
        raise ValueError("Cannot verify daily systemd unit: " + name)
    return state


def current_units(store, *, idle_service=True):
    """Recognize only the canonical unit pair for this controller."""
    service, timer = paths()
    if service.parent.exists() or service.parent.is_symlink():
        directory(service.parent)
    present = tuple(p.exists() or p.is_symlink() for p in (service, timer))
    states = tuple(properties(p.name) for p in (service, timer))
    if not any(present):
        if any(s.get("LoadState") != "not-found" for s in states):
            raise ValueError("Daily schedule exists outside the managed unit directory.")
        return None, False, False
    if not all(present):
        raise ValueError("Incomplete daily unit pair; manual review required.")
    contents = []
    for path, state in zip((service, timer), states):
        if (state.get("LoadState") != "loaded" or state.get("FragmentPath") != str(path)
                or state.get("DropInPaths") or state.get("NeedDaemonReload") != "no"):
            raise ValueError("Unexpected or changed daily systemd unit: " + path.name)
        with regular(path) as stream:
            contents.append(stream.read(65537).decode("utf-8"))
    match = re.search(r"^OnCalendar=\*-\*-\* ([0-9]{2}:[0-9]{2}):00 Europe/Warsaw$",
                      contents[1], re.MULTILINE)
    if not match or tuple(contents) != core.daily_unit_text(store, {"time": match[1]}):
        raise ValueError("Refusing to manage a changed or foreign daily unit pair.")
    if idle_service and states[0].get("ActiveState") not in ("inactive", "failed"):
        raise ValueError("Daily report service is running; retry after it finishes.")
    active = states[1].get("ActiveState")
    enabled = states[1].get("UnitFileState")
    if active not in ("active", "inactive") or enabled not in ("enabled", "disabled"):
        raise ValueError("Daily timer has an unsupported state; manual review required.")
    return tuple(contents), active == "active", enabled == "enabled"


def snapshot(store):
    """Capture tested configuration and scope without displaying secrets."""
    cfg = store.config()
    core.valid_time(cfg["time"])
    key = core.check_key(cfg)
    key_hash = hashlib.sha256(key.read_bytes()).digest()
    inventory = str(store.root / "inventory.ini")
    # Include effective connection variables, not just aliases. Keep only a digest.
    effective = json.loads(inventory_command(store, "ansible-inventory", "-i", inventory, "--list"))
    fingerprint = hashlib.sha256(json.dumps(effective, sort_keys=True, ensure_ascii=True).encode()).digest()
    config_hash = hashlib.sha256((store.root / "ansible.cfg").read_bytes()).digest()
    scope = {}
    for task in ("health", "audit"):
        filename = core.TASKS[task][1]
        scope[task] = parse_hosts(inventory_command(store, "ansible-playbook", "-i", inventory,
                                                   str(core.REPO / "playbooks" / filename), "--list-hosts"))
    return cfg, key_hash, fingerprint, config_hash, scope


def verify_test(report, expected):
    if report["status"] not in ("OK", "OSTRZEŻENIE", "WARNING"):
        raise ValueError("Unattended test failed. See Report history. Timer unchanged.")
    if [run["task"] for run in report["runs"]] != ["health", "audit"]:
        raise ValueError("Unattended test did not cover both daily checks.")
    for run in report["runs"]:
        found = [set(event["hosts"]) for event in run["events"] if event["type"] == "stats"]
        if run["rc"] != 0 or found != [expected[run["task"]]]:
            raise ValueError("Unattended test did not cover the expected hosts.")


def restore_units(store, before):
    contents, active, enabled = before
    # A missing unit can make stop/disable return nonzero. Verify the final state.
    core.systemctl("stop", TIMER, check=False)
    if not enabled:
        core.systemctl("disable", TIMER, check=False)
    if contents is None:
        for path in paths():
            path.unlink(missing_ok=True)
    else:
        for path, text in zip(paths(), contents):
            core.atomic_text(path, text)
    core.systemctl("daemon-reload")
    if enabled:
        core.systemctl("enable", TIMER)
    if active:
        core.systemctl("start", TIMER)
    if current_units(store, idle_service=False) != before:
        raise ValueError("Previous daily schedule state could not be verified.")


@serialized
def enable(store, progress=None):
    if progress is not None:
        progress("Validating configuration and host scope")
    # Take the initial view under the same lock used by inventory/config edits.
    with store.lock():
        tested = snapshot(store)
        previous = current_units(store)
        linger = subprocess.run(["loginctl", "show-user", str(os.getuid()), "-p", "Linger", "--value"],
                                capture_output=True, text=True, timeout=10)
        if linger.returncode or linger.stdout.strip() != "yes":
            raise ValueError("User linger is disabled. Run loginctl enable-linger for this account.")
    report = store.run("daily", unattended=True, **({"progress": progress} if progress is not None else {}))
    if progress is not None:
        progress("Rechecking configuration and host scope")
    verify_test(report, tested[-1])
    with store.lock():
        if snapshot(store) != tested or current_units(store) != previous:
            raise ValueError("Daily schedule configuration or scope changed during test. Review and retry.")
        try:
            if progress is not None:
                progress("Installing and verifying daily timer")
            core.install_timer(store, tested[0])
            core.systemctl("enable", TIMER)
            core.systemctl("restart", TIMER)
            expected = (core.daily_unit_text(store, tested[0]), True, True)
            if current_units(store, idle_service=False) != expected:
                raise ValueError("Daily schedule activation could not be verified.")
        except BaseException:
            try:
                if progress is not None:
                    progress("Restoring previous daily timer")
                restore_units(store, previous)
            except Exception:
                raise ValueError("Daily schedule activation and restoration failed; inspect systemd units before retrying.") from None
            raise


@serialized
def disable(store):
    with store.lock():
        contents, _, _ = current_units(store, idle_service=False)
        if contents is None:
            return
        core.systemctl("disable", "--now", TIMER)
        if current_units(store, idle_service=False) != (contents, False, False):
            raise ValueError("Daily schedule disable could not be verified.")
