"""Canonical unit checks and rollback for custom reporting schedules."""
import hashlib
import json
import re

import sakura_console as core
import sakura_jobs as jobs
from sakura_backup import directory, regular
from sakura_daily_schedule import properties


def snapshot(store):
    cfg = store.config()
    key = core.check_key(cfg)
    with regular(key, private=True) as stream:
        key_hash = hashlib.sha256(stream.read()).digest()
    try:
        effective = json.loads(jobs.inventory_command(
            store, "ansible-inventory", "-i", str(store.root / "inventory.ini"), "--list"))
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Unable to validate effective inventory.") from None
    inventory_hash = hashlib.sha256(json.dumps(effective, sort_keys=True).encode()).digest()
    config_hash = hashlib.sha256((store.root / "ansible.cfg").read_bytes()).digest()
    return cfg, key_hash, inventory_hash, config_hash


def current_units(store, job, *, idle_service=True):
    paths = jobs.unit_paths(job)
    if paths[0].parent.exists() or paths[0].parent.is_symlink():
        directory(paths[0].parent)
    states = [properties(path.name) for path in paths]
    present = [path.exists() or path.is_symlink() for path in paths]
    if not any(present):
        if any(state.get("LoadState") != "not-found" for state in states):
            raise ValueError("Custom schedule exists outside the managed directory.")
        return None, False, False
    if not all(present):
        raise ValueError("Incomplete custom schedule unit pair.")
    contents = []
    for path, state in zip(paths, states):
        if (state.get("LoadState") != "loaded" or state.get("FragmentPath") != str(path)
                or state.get("DropInPaths") or state.get("NeedDaemonReload") != "no"):
            raise ValueError("Unexpected or changed custom systemd unit: " + path.name)
        with regular(path) as stream:
            contents.append(stream.read(65537).decode("utf-8"))
    # A disabled job can have been edited since the old timer was installed.
    # Accept only canonical units for the same controller and job ID.
    match = re.search(r"^OnCalendar=(.+) ([0-9]{2}:[0-9]{2}):00 Europe/Warsaw$",
                      contents[1], re.MULTILINE)
    frequency = next((name for name, value in jobs.DAYS.items()
                      if match and match[1] == value), None)
    if not frequency or tuple(contents) != jobs.unit_text(
            store, dict(job, frequency=frequency, time=match[2])):
        raise ValueError("Refusing to manage a changed or foreign custom unit pair.")
    if idle_service and states[0].get("ActiveState") not in ("inactive", "failed"):
        raise ValueError("Custom report service is running; retry after it finishes.")
    active, enabled = states[1].get("ActiveState"), states[1].get("UnitFileState")
    if active not in ("active", "inactive") or enabled not in ("enabled", "disabled"):
        raise ValueError("Custom timer has an unsupported state; manual review required.")
    return tuple(contents), active == "active", enabled == "enabled"


def restore(store, job, before):
    contents, active, enabled = before
    timer = jobs.unit_name(job) + ".timer"
    core.systemctl("stop", timer, check=False)
    if not enabled:
        core.systemctl("disable", timer, check=False)
    paths = jobs.unit_paths(job)
    if contents is None:
        for path in paths:
            path.unlink(missing_ok=True)
    else:
        for path, text in zip(paths, contents):
            core.atomic_text(path, text)
    core.systemctl("daemon-reload")
    if enabled:
        core.systemctl("enable", timer)
    if active:
        core.systemctl("start", timer)
    if current_units(store, job, idle_service=False) != before:
        raise ValueError("Previous custom schedule state could not be verified.")


def activate(store, job, before):
    """Called under both lifecycle and runner locks after scope validation."""
    timer = jobs.unit_name(job) + ".timer"
    try:
        jobs.install_job(store, job)
        core.systemctl("enable", timer)
        core.systemctl("start", timer)
        if current_units(store, job, idle_service=False) != (jobs.unit_text(store, job), True, True):
            raise ValueError("Custom schedule activation could not be verified.")
    except BaseException:
        try:
            restore(store, job, before)
        except Exception:
            raise ValueError("Custom schedule activation and restoration failed; inspect systemd before retrying.") from None
        raise


def disable(store, job):
    before = current_units(store, job, idle_service=False)
    if before[0] is None:
        return
    core.systemctl("disable", "--now", jobs.unit_name(job) + ".timer")
    if current_units(store, job, idle_service=False) != (before[0], False, False):
        raise ValueError("Custom schedule disable could not be verified.")
