"""Opt-in controller backup schedule and conservative local retention."""
from sakura_lifecycle_lock import serialized
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import sakura_backup as backup
import sakura_console as core

UNIT = "sakura-ansible-backup"
POLICY = "backup-policy.json"
DEFAULT = {"time": "02:30", "days": 30, "keep": 7, "auto_prune": False}
TIMER = UNIT + ".timer"
SERVICE = UNIT + ".service"


def validate(value):
    backup.require(isinstance(value, dict) and set(value) == set(DEFAULT),
                   "Invalid backup policy.")
    core.valid_time(value["time"])
    backup.require(type(value["days"]) is int and 1 <= value["days"] <= 3650
                   and type(value["keep"]) is int and 2 <= value["keep"] <= 1000
                   and type(value["auto_prune"]) is bool,
                   "Retention requires 1-3650 days, 2-1000 retained backups and an explicit auto-prune setting.")
    return value


def policy(store):
    path = store.base / POLICY
    try:
        with backup.regular(path, private=True) as stream:
            backup.require(os.fstat(stream.fileno()).st_size <= 4096, "Oversized backup policy.")
            return validate(json.load(stream))
    except FileNotFoundError:
        return dict(DEFAULT)


def owned_snapshots(store):
    """Only snapshots of this working directory are eligible for retention."""
    result = []
    for ident in backup.ids(store):
        path = backup.choose(store, ident)
        m = backup.manifest(path)
        if m["root"] != str(store.root):
            continue
        m = backup.verify_path(path)
        created = dt.datetime.fromisoformat(m["created"])
        backup.require(created.tzinfo is not None, "Backup creation time has no timezone.")
        result.append((created, ident, path))
    return sorted(result, reverse=True)


def prune_locked(store, *, apply=False, current_time=None):
    cfg = policy(store)
    now = current_time or dt.datetime.now(dt.timezone.utc)
    cutoff = now - dt.timedelta(days=cfg["days"])
    snapshots = owned_snapshots(store)
    # Verify everything before removing anything. Preserve at least the newest
    # configured number (minimum two); age alone never authorizes deletion.
    candidates = [(ident, path) for created, ident, path in snapshots[cfg["keep"]:]
                  if created < cutoff]
    if apply:
        for ident, path in candidates:
            m = backup.verify_path(path)
            backup.require(m["root"] == str(store.root), "Backup belongs to another controller.")
            shutil.rmtree(path)
            print("Removed verified expired backup: " + ident)
    else:
        for ident, _ in candidates:
            print("Would remove: " + ident)
    if not candidates:
        print("No backups eligible for removal.")
    return [ident for ident, _ in candidates]


def prune(store, *, apply=False):
    with store.lock():
        return prune_locked(store, apply=apply)


def scheduled(store, *, wait_for_lock=0):
    with store.lock(wait=wait_for_lock) if wait_for_lock else store.lock():
        cfg = policy(store)
        m = backup.create_locked(store)
        print("Verified scheduled backup: " + backup.summary(m), flush=True)
        if cfg["auto_prune"]:
            prune_locked(store, apply=True)
    return 0


def unit_paths():
    folder = Path.home() / ".config/systemd/user"
    if folder.exists() or folder.is_symlink():
        backup.directory(folder)
    return folder / SERVICE, folder / TIMER


def unit_text(store, cfg):
    command = " ".join(core.unit_quote(v, True) for v in
                       [sys.executable, core.REPO / "sakura_backup_policy.py",
                        "--root", store.root, "--scheduled"])
    return (
        backup.MARKER + "[Unit]\nDescription=Sakura Ansible controller backup\n"
        "[Service]\nType=oneshot\nUMask=0077\nExecStart=" + command +
        "\nTimeoutStartSec=40min\n",
        backup.MARKER + "[Unit]\nDescription=Sakura Ansible backup schedule\n"
        "[Timer]\nOnCalendar=*-*-* " + cfg["time"] + ":00 Europe/Warsaw\n"
        "Persistent=true\n[Install]\nWantedBy=timers.target\n",
    )


def existing_units(store, cfg):
    paths = unit_paths()
    present = [p.exists() or p.is_symlink() for p in paths]
    if not any(present):
        return None
    backup.require(all(present), "Incomplete backup unit pair; manual review required.")
    for path, expected in zip(paths, unit_text(store, cfg)):
        with backup.regular(path) as stream:
            backup.require(stream.read(65537).decode() == expected,
                           "Refusing to manage a changed or foreign backup unit: " + str(path))
    return paths


def current_units(store, *, idle_service=True, allow_failed=False):
    from sakura_daily_schedule import properties
    paths = unit_paths()
    cfg = policy(store)
    existing = existing_units(store, cfg)
    states = [properties(path.name) for path in paths]
    if existing is None:
        backup.require(all(state.get("LoadState") == "not-found" for state in states),
                       "Backup schedule exists outside the managed directory.")
        return None, False, False
    for path, state in zip(paths, states):
        backup.require(state.get("LoadState") == "loaded" and
                       state.get("FragmentPath") == str(path) and
                       not state.get("DropInPaths") and state.get("NeedDaemonReload") == "no",
                       "Unexpected or changed backup systemd unit: " + path.name)
    if idle_service:
        backup.require(states[0].get("ActiveState") in ("inactive", "failed"),
                       "Backup service is running; retry after it finishes.")
    active, enabled = states[1].get("ActiveState"), states[1].get("UnitFileState")
    allowed_states = ("active", "inactive", "failed") if allow_failed else ("active", "inactive")
    backup.require(active in allowed_states and enabled in ("enabled", "disabled"),
                   "Backup timer has an unsupported state; manual review required.")
    return unit_text(store, cfg), active == "active", enabled == "enabled"


def restore_timer_state(store, before):
    # Activation does not rewrite files; restore only the original timer state.
    contents, active, enabled = before
    observed = current_units(store, idle_service=False, allow_failed=True)
    backup.require(observed[0] == contents, "Backup units changed; refusing restoration.")
    if not active:
        core.systemctl("stop", TIMER)
    core.systemctl("enable" if enabled else "disable", TIMER)
    if active:
        core.systemctl("start", TIMER)
    backup.require(current_units(store, idle_service=False) == before,
                   "Previous backup schedule state could not be verified.")



@serialized
def configure_schedule(store, when):
    core.valid_time(when)
    with store.lock():
        old = policy(store)
        previous = current_units(store)
        backup.require(not previous[1] and not previous[2],
                       "Disable the backup schedule before changing its time.")
        cfg = validate(dict(old, time=when))
        paths = unit_paths()
        paths[0].parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        backup.directory(paths[0].parent)
        policy_path = store.base / POLICY
        had_policy = policy_path.exists()
        try:
            for path, text in zip(paths, unit_text(store, cfg)):
                core.atomic_text(path, text)
            core.atomic_json(policy_path, cfg)
            core.systemctl("daemon-reload")
            backup.require(current_units(store) == (unit_text(store, cfg), False, False),
                           "Backup schedule configuration could not be verified.")
        except BaseException:
            try:
                if previous[0] is not None:
                    for path, text in zip(paths, previous[0]):
                        core.atomic_text(path, text)
                else:
                    for path in paths:
                        path.unlink(missing_ok=True)
                if had_policy:
                    core.atomic_json(policy_path, old)
                else:
                    policy_path.unlink(missing_ok=True)
                core.systemctl("daemon-reload")
                backup.require(current_units(store) == previous,
                               "Previous backup configuration could not be verified.")
            except Exception:
                raise ValueError("Backup schedule configuration and restoration failed; inspect systemd before retrying.") from None
            raise
    print("Saved disabled backup schedule: daily " + when + " Europe/Warsaw.")



@serialized
def enable_schedule(store):
    with store.lock():
        before = current_units(store)
        backup.require(before[0] is not None, "Configure the backup schedule first.")
        linger = subprocess.run(["loginctl", "show-user", str(os.getuid()), "-p", "Linger", "--value"],
                                capture_output=True, text=True, timeout=10)
        backup.require(linger.returncode == 0 and linger.stdout.strip() == "yes",
                       "User linger is disabled. Enable linger for this account first.")
        m = backup.create_locked(store)
        print("Verified activation backup: " + backup.summary(m), flush=True)
        try:
            core.systemctl("enable", TIMER)
            core.systemctl("start", TIMER)
            backup.require(current_units(store, idle_service=False) == (before[0], True, True),
                           "Backup schedule activation could not be verified.")
        except BaseException:
            try:
                restore_timer_state(store, before)
            except Exception:
                raise ValueError("Backup schedule activation and restoration failed; inspect systemd before retrying.") from None
            raise
    print("Backup schedule: active, enabled.")


@serialized
def disable_schedule(store):
    with store.lock():
        before = current_units(store, idle_service=False)
        if before[0] is None:
            print("No backup schedule configured.")
            return
        try:
            core.systemctl("disable", "--now", TIMER)
            backup.require(current_units(store, idle_service=False) == (before[0], False, False),
                           "Backup schedule disable could not be verified.")
        except BaseException:
            try:
                restore_timer_state(store, before)
            except Exception:
                raise ValueError("Backup schedule disable and restoration failed; inspect systemd before retrying.") from None
            raise
    print("Backup schedule disabled.")



def retention(store, args):
    with store.lock():
        old = policy(store)
        updates = {k: v for k, v in (("days", args.days), ("keep", args.keep))
                   if v is not None}
        if args.auto is not None:
            updates["auto_prune"] = args.auto == "on"
        cfg = validate(dict(old, **updates))
        if updates:
            backup.require(not cfg["auto_prune"] or args.confirm == "PRUNE",
                           "Changing an automatic pruning policy requires --confirm PRUNE.")
            core.atomic_json(store.base / POLICY, cfg)
        elif args.confirm is not None:
            raise ValueError("No retention settings supplied.")
    print("Retention: keep at least " + str(cfg["keep"]) + " verified backups; minimum age "
          + str(cfg["days"]) + " days; automatic pruning " + ("enabled." if cfg["auto_prune"] else "disabled."))


def status(store):
    cfg = policy(store)
    print("Backup time: " + cfg["time"] + " Europe/Warsaw")
    print("Retention: " + str(cfg["days"]) + " days | keep at least " + str(cfg["keep"]))
    print("Automatic pruning: " + ("enabled" if cfg["auto_prune"] else "disabled"))
    if existing_units(store, cfg) is None:
        print("Schedule: not configured")
    else:
        timer = backup.unit_state(TIMER)
        print("Schedule: " + timer.get("ActiveState", "unknown") + ", " + timer.get("UnitFileState", "unknown"))
        p = core.systemctl("show", TIMER, "-p", "NextElapseUSecRealtime", "--value", check=False)
        if p.returncode == 0:
            print("Next backup: " + (p.stdout.strip() or "not scheduled"))
        p = core.systemctl("show", SERVICE, "-p", "Result", "-p", "ExecMainStatus",
                           "-p", "ExecMainExitTimestamp", check=False)
        if p.returncode == 0:
            print("Scheduled service state: " + p.stdout.strip().replace("\n", " | "))
    own = []
    for ident in backup.ids(store):
        m = backup.manifest(backup.choose(store, ident))
        if m["root"] == str(store.root):
            own.append(m)
    print("Controller backups: " + str(len(own)))
    if own:
        print("Latest backup (manifest only): " + backup.summary(own[0]))
    return 0


def add_arguments(backups):
    backups.add_parser("status", help="show backup schedule and retention")
    schedule = backups.add_parser("schedule", help="configure or control the daily backup timer")
    actions = schedule.add_subparsers(dest="schedule_action", required=True)
    set_time = actions.add_parser("set", help="save a disabled daily backup timer")
    set_time.add_argument("--time", required=True)
    enable = actions.add_parser("enable", help="verify a backup and enable the daily timer")
    enable.add_argument("--confirm", required=True, choices=["ENABLE"])
    actions.add_parser("disable", help="disable the daily timer")
    ret = backups.add_parser("retention", help="show or configure retention")
    ret.add_argument("--days", type=int)
    ret.add_argument("--keep", type=int)
    ret.add_argument("--auto", choices=["on", "off"])
    ret.add_argument("--confirm", choices=["PRUNE"])
    cleanup = backups.add_parser("prune", help="preview expired backups or explicitly remove them")
    cleanup.add_argument("--confirm", choices=["PRUNE"])


def command(store, args):
    if args.backup_action == "status":
        return status(store)
    if args.backup_action == "schedule":
        if args.schedule_action == "set":
            configure_schedule(store, args.time)
        elif args.schedule_action == "enable":
            enable_schedule(store)
        elif args.schedule_action == "disable":
            disable_schedule(store)
    elif args.backup_action == "retention":
        retention(store, args)
    elif args.backup_action == "prune":
        prune(store, apply=args.confirm == "PRUNE")
    else:
        raise ValueError("Unknown backup action.")
    return 0


def main():
    parser = argparse.ArgumentParser(description="Scheduled Sakura controller backup")
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--scheduled", required=True, action="store_true")
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error("Run as the Ansible user, without sudo.")
    try:
        return scheduled(core.Store(args.root), wait_for_lock=90)
    except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError) as exc:
        print("Scheduled backup failed: " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
