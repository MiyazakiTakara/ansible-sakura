"""Controller data snapshots, isolated recovery and guarded repository updates."""
from sakura_lifecycle_lock import serialized
import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import uuid

import sakura_console as core

ID = r"[0-9]{8}T[0-9]{6}-[a-f0-9]{12}"
UNIT = r"sakura-ansible-(?:daily|backup|job-[a-f0-9]{12})\.(?:service|timer)"
PART = r"[A-Za-z0-9_.-]{1,255}"
MARKER = "# Managed by Sakura Ansible\n"
DATA_DIRS = ("host_vars", "group_vars", "tasks", ".sakura-sudo-status")
STATE_DIRS = ("reports", "jobs", "profiles")
# Controller files at the top of .sakura-automation. Stage 11 (issue #41) adds the opt-in
# publication and e-mail link settings and the ledger of reports withdrawn by retention.
STATE_FILES = ("settings.json", "backup-policy.json", "publish.json", "report-link.json", "publication-removed.json",
               "publication-removed.queue.json")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def directory(path, private=False):
    s = path.lstat()
    require(stat.S_ISDIR(s.st_mode) and s.st_uid == os.getuid() and
            not s.st_mode & (0o077 if private else 0o022),
            "Unsafe directory: " + str(path))
    return path


def private_parents(base, parent):
    directory(base, private=True)
    for part in parent.relative_to(base).parts:
        base = base / part
        base.mkdir(mode=0o700, exist_ok=True)
        directory(base, private=True)


def backup_root(store):
    base = Path.home() / "sakura-backups"
    base.mkdir(mode=0o700, exist_ok=True)
    directory(base, private=True)
    path = base / "managed"
    path.mkdir(mode=0o700, exist_ok=True)
    directory(path, private=True)
    require(not path.is_relative_to(store.root) and not store.root.is_relative_to(path)
            and not path.is_relative_to(core.REPO), "Backup storage overlaps the working directory or repository.")
    return path


def allowed(name):
    parts = name.split("/")
    if any(p in (".", "..") or not re.fullmatch(PART, p) for p in parts):
        return False
    if len(parts) == 2 and parts[0] == "units":
        return bool(re.fullmatch(UNIT, parts[1]))
    if parts[0] != "data" or len(parts) < 2:
        return False
    rest = parts[1:]
    if len(rest) == 1:
        return rest[0] in ("inventory.ini", "ansible.cfg") or rest[0].endswith((".yml", ".yaml"))
    if rest[0] in DATA_DIRS:
        return True
    if rest[0] == ".sakura-automation":
        return (len(rest) == 2 and rest[1] in STATE_FILES or
                len(rest) == 3 and rest[1] in STATE_DIRS and rest[2].endswith(".json"))
    return False


def walk(path, *, private=False):
    directory(path, private)
    for child in sorted(path.iterdir()):
        info = child.lstat()
        if stat.S_ISDIR(info.st_mode):
            yield from walk(child, private=private)
        else:
            require(stat.S_ISREG(info.st_mode), "Unsupported link or special file: " + str(child))
            yield child


def regular(path, private=False):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        s = os.fstat(fd)
        require(stat.S_ISREG(s.st_mode) and s.st_uid == os.getuid() and s.st_nlink == 1
                and not s.st_mode & (0o077 if private else 0o022),
                "Unsafe regular file: " + str(path))
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def transfer(src, dest=None, *, private=False):
    digest = hashlib.sha256()
    size = 0
    with regular(src, private) as stream:
        before = os.fstat(stream.fileno())
        with (contextlib.nullcontext(None) if dest is None else
              os.fdopen(os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb")) as out:
            while chunk := stream.read(1024 * 1024):
                size += len(chunk)
                digest.update(chunk)
                if out is not None:
                    out.write(chunk)
            if out is not None:
                out.flush()
                os.fsync(out.fileno())
        after = os.fstat(stream.fileno())
        require(size == before.st_size and (before.st_mtime_ns, before.st_ctime_ns) ==
                (after.st_mtime_ns, after.st_ctime_ns), "File changed during backup or verification.")
    return {"size": size, "sha256": digest.hexdigest()}


def git(*args):
    p = subprocess.run(["git", "-C", str(core.REPO), *args],
                       text=True, capture_output=True, timeout=120)
    require(p.returncode == 0, "Git operation failed: " + args[0])
    return p.stdout.strip()


def revision():
    value = git("rev-parse", "HEAD")
    require(re.fullmatch(r"[a-f0-9]{40}", value), "Unknown repository revision.")
    return value


def unit_files(store, *, strict=False):
    folder = Path.home() / ".config/systemd/user"
    if not folder.exists() and not folder.is_symlink():
        return {}
    directory(folder)
    files = {p.name: p for p in folder.iterdir() if re.fullmatch(UNIT, p.name)}
    selected = {}
    for name in sorted(files):
        if not name.endswith(".service"):
            continue
        path = files[name]
        with regular(path) as stream:
            content = stream.read(65537).decode()
        require(len(content) <= 65536, "Oversized Sakura unit.")
        if not content.startswith(MARKER) or (core.unit_quote("--root", True) + " " + core.unit_quote(store.root, True) + " ") not in content:
            require(not strict, "Unexpected Sakura service for another controller or unmanaged service: " + name)
            continue
        timer = name.removesuffix(".service") + ".timer"
        require(timer in files, "Sakura service has no corresponding timer: " + name)
        with regular(files[timer]) as stream:
            require(stream.read(65537).startswith(MARKER.encode()), "Unmanaged Sakura timer: " + timer)
        selected[name] = path
        selected[timer] = files[timer]
    if strict:
        require(set(selected) == set(files), "Unexpected or orphaned Sakura systemd unit.")
    return selected


def unit_state(name):
    try:
        p = core.systemctl("show", name, "-p", "LoadState", "-p", "ActiveState",
                           "-p", "UnitFileState", "-p", "FragmentPath",
                           "-p", "DropInPaths", "-p", "NeedDaemonReload", check=False)
    except (OSError, subprocess.SubprocessError):
        return {}
    if p.returncode:
        return {}
    return dict(line.split("=", 1) for line in p.stdout.splitlines() if "=" in line)


def sources(store):
    directory(store.root)
    for name in ("inventory.ini", "ansible.cfg"):
        yield store.root / name
    for path in sorted(store.root.iterdir()):
        if path.name.endswith((".yml", ".yaml")):
            yield path
    for name in DATA_DIRS:
        path = store.root / name
        if path.exists() or path.is_symlink():
            yield from walk(path)
    directory(store.base, private=True)
    for name in STATE_FILES:
        settings = store.base / name
        if settings.exists() or settings.is_symlink():
            yield settings
    for name in STATE_DIRS:
        path = store.base / name
        if path.exists() or path.is_symlink():
            directory(path, private=True)
            for child in sorted(path.iterdir()):
                require(child.name.endswith(".json"), "Unexpected file in Sakura state directory.")
                yield child


def manifest(path):
    directory(path, private=True)
    with regular(path / "manifest.json", private=True) as f:
        require(os.fstat(f.fileno()).st_size <= 32 * 1024 * 1024, "Oversized backup manifest.")
        m = json.load(f)
    require(isinstance(m, dict) and set(m) == {"schema", "id", "created", "revision", "root", "files", "timers"}
            and m["schema"] == 1 and m["id"] == path.name and re.fullmatch(ID, m["id"])
            and isinstance(m["revision"], str) and re.fullmatch(r"[a-f0-9]{40}", m["revision"])
            and isinstance(m["root"], str) and Path(m["root"]).is_absolute()
            and isinstance(m["timers"], dict) and isinstance(m["files"], dict)
            and {"data/inventory.ini", "data/ansible.cfg"} <= set(m["files"]),
            "Invalid backup manifest.")
    for name, info in m["files"].items():
        require(allowed(name) and isinstance(info, dict) and set(info) == {"sha256", "size"}
                and type(info["size"]) is int and info["size"] >= 0
                and isinstance(info["sha256"], str) and re.fullmatch(r"[a-f0-9]{64}", info["sha256"]),
                "Invalid backup file record.")
    return m


def verify_path(path):
    m = manifest(path)
    files = {p.relative_to(path).as_posix(): p for p in walk(path, private=True)}
    require(set(files) == set(m["files"]) | {"manifest.json"}, "Backup contains missing or unexpected files.")
    for name, info in m["files"].items():
        require(transfer(files[name], private=True) == info, "Backup checksum mismatch: " + name)
    return m


def create_locked(store, *, previous_timer_states=None):
    from sakura_smtp_vault import storage_state
    require(storage_state(store.raw_config()) != "legacy plaintext",
            "Migrate the SMTP password to Vault before backing up.")
    base = backup_root(store)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S")
    ident = stamp + "-" + uuid.uuid4().hex[:12]
    # The temporary parent is private; only a verified complete snapshot becomes visible.
    with tempfile.TemporaryDirectory(prefix=".staging-", dir=base) as tmp:
        path = Path(tmp) / ident
        path.mkdir(mode=0o700)
        files = {}
        def add(src, name, private=False):
            require(allowed(name) and name not in files, "Unsupported or duplicate backup file.")
            dest = path / name
            private_parents(path, dest.parent)
            files[name] = transfer(src, dest, private=private)
        for src in sources(store):
            rel = src.relative_to(store.root).as_posix()
            if src.name == "sakura-vault.yml":
                with regular(src, private=True) as f:
                    require(f.read(32).startswith(b"$ANSIBLE_VAULT;"), "Unencrypted Sakura Vault file.")
            add(src, "data/" + rel, private=rel.startswith(".sakura-automation/") or
                src.name == "sakura-vault.yml")
        units = unit_files(store)
        timers = {}
        for name, src in units.items():
            add(src, "units/" + name)
            if name.endswith(".timer"):
                timers[name] = (previous_timer_states.get(name, {}) if previous_timer_states is not None
                                else unit_state(name))
        m = {"schema": 1, "id": ident, "created": core.now(), "revision": revision(),
             "root": str(store.root), "files": files, "timers": timers}
        core.atomic_json(path / "manifest.json", m)
        verify_path(path)
        path.rename(base / ident)
    return m


def create(store):
    with store.lock():
        return create_locked(store)


def ids(store):
    return sorted((p.name for p in backup_root(store).iterdir() if re.fullmatch(ID, p.name)), reverse=True)


def choose(store, ident=None):
    if ident is None:
        names = ids(store)
        require(bool(names), "No controller backups. Run sakura backup first.")
        ident = names[0]
    require(isinstance(ident, str) and re.fullmatch(ID, ident), "Invalid backup ID.")
    return backup_root(store) / ident


def verify(store, ident=None):
    return verify_path(choose(store, ident))


def summary(m):
    return (m["id"] + " | revision " + m["revision"][:12] + " | " +
            str(len(m["files"])) + " files | " + str(sum(x["size"] for x in m["files"].values())) + " bytes")


def restore(store, ident, destination):
    import sakura_jobs as jobs
    import sakura_custom_profiles as profiles
    import sakura_report_profiles as report_profiles
    source = choose(store, ident)
    with store.lock():
        m = verify_path(source)
        require(m["revision"] == revision(), "Use the backup's repository revision before restoring: " + m["revision"])
        dest = Path(destination).expanduser()
        require(dest.is_absolute() and dest.name not in ("", ".", ".."), "Use a new absolute destination path.")
        parent = dest.parent.resolve(strict=True)
        directory(parent)
        dest = parent / dest.name
        base = backup_root(store)
        require(not dest.exists() and not dest.is_symlink()
                and all(not dest.is_relative_to(p) and not p.is_relative_to(dest)
                        for p in (store.root, base, core.REPO)),
                "Destination must be new and outside live data, backups and repository.")
        # Reserve the destination atomically; failed validation removes only this new tree.
        dest.mkdir(mode=0o700)
        try:
            for name, info in m["files"].items():
                if name.startswith("data/"):
                    target = dest / name.removeprefix("data/")
                    private_parents(dest, target.parent)
                    require(transfer(source / name, target, private=True) == info,
                            "Backup changed during recovery.")
            (dest / "sakura-inventory.py").symlink_to(core.REPO / "sakura-inventory.py")
            recovered = core.Store(dest)
            recovered.config()
            from sakura_backup_policy import policy
            policy(recovered)
            from sakura_smtp_vault import invoke
            for path in sorted((dest / "host_vars").glob("*/sakura-vault.yml")):
                try:
                    value = json.loads(invoke(dest, "decrypt", [str(path)]))
                    require(isinstance(value, dict) and isinstance(value.get("ansible_become_password"), str),
                            "Invalid host Vault contents.")
                except (ValueError, TypeError, OSError, subprocess.SubprocessError):
                    raise ValueError("Recovered host Vault cannot be decrypted with the retained key.") from None
            groups, hosts = jobs.inventory_targets(recovered)
            require(bool(groups or hosts), "Recovered inventory is empty or invalid.")
            profiles.list_custom(recovered)
            for job in jobs.jobs(recovered):
                name = jobs.profile_name(job["task"])
                if name:
                    report_profiles.validated_definition(name, recovered)
            for p in recovered.reports():
                require(isinstance(recovered.load_report(p), dict), "Invalid recovered report.")
            recovered_publication(recovered)
            # Reports removed by retention after this backup stay removed: the live register is merged in.
            import sakura_publication
            try:
                added = sakura_publication.merge_into_recovered(recovered, store)
                if added:
                    print(f"Removal register: {added} report IDs removed since this backup were carried over.")
            except sakura_publication.RegisterDamaged as exc:
                print(f"Warning: the live removal register is unusable ({exc}); it was not merged. The 410 markers "
                      "in the publication directory still block removed reports, and rebuild records them.")
        except BaseException:
            shutil.rmtree(dest)
            raise
    return dest


def recovered_publication(recovered):
    """Check the recovered publication settings by their shape only.

    The directory itself belongs to this host and may not exist where the copy is recovered;
    after recovery, 'sakura publication rebuild' publishes the stored reports again.
    """
    import sakura_publication
    import sakura_report_link
    import sakura_report_publish
    base = recovered.base
    if (base / sakura_report_publish.CONFIG_NAME).exists():
        try:
            value = sakura_report_publish._private_json(base / sakura_report_publish.CONFIG_NAME)
        except (OSError, ValueError, sakura_report_publish.Refused):
            value = None
        require(isinstance(value, dict) and set(value) == {"version", "directory"} and value["version"] == 1
                and isinstance(value["directory"], str) and value["directory"].startswith("/"),
                "Invalid recovered publication settings.")
    if (base / sakura_report_link.CONFIG_NAME).exists():
        try:
            sakura_report_link.configured_origin(recovered)
        except sakura_report_link.Invalid:
            raise ValueError("Invalid recovered e-mail link settings.") from None
    for name in (sakura_publication.LEDGER_NAME, sakura_publication.QUEUE_NAME):
        try:
            sakura_publication.validate_ledger_file(base / name)
        except (OSError, ValueError, TypeError):
            raise ValueError("Invalid recovered publication ledger.") from None


def validate_update_units(store, units):
    """Recognize only canonical unit pairs belonging to this controller."""
    import sakura_daily_schedule as daily
    import sakura_custom_schedule as custom
    import sakura_backup_policy as policy
    import sakura_jobs as jobs
    for name in sorted(units):
        if not name.endswith(".timer"):
            continue
        if name == daily.TIMER:
            daily.current_units(store, idle_service=False)
        elif name == policy.TIMER:
            policy.current_units(store, idle_service=False)
        else:
            ident = name.removeprefix(jobs.PREFIX).removesuffix(".timer")
            custom.current_units(store, jobs.load_job(store, ident), idle_service=False)


def effective_unit_state(name, path):
    state = unit_state(name)
    require(state.get("LoadState") == "loaded" and
            state.get("FragmentPath") == str(path) and
            not state.get("DropInPaths") and state.get("NeedDaemonReload") == "no",
            "Cannot verify effective systemd unit: " + name)
    return state


@contextlib.contextmanager
def paused_timers(store):
    """Pause only managed timers, then verify every original state on exit."""
    units = unit_files(store, strict=True)
    validate_update_units(store, units)
    fingerprints = {name: transfer(path) for name, path in units.items()}
    active = []
    previous = {}
    for name, path in units.items():
        state = effective_unit_state(name, path)
        if name.endswith(".timer"):
            previous[name] = state
            require(state.get("ActiveState") in ("active", "inactive") and
                    state.get("UnitFileState") in ("enabled", "disabled"),
                    "Unsupported timer state; manual review required: " + name)
            if state["ActiveState"] == "active":
                active.append(name)
        else:
            require(state.get("ActiveState") in ("inactive", "failed"),
                    "A Sakura job is running: " + name)

    def verify_identity(name):
        require(transfer(units[name]) == fingerprints[name],
                "Sakura unit changed during update: " + name)
        return effective_unit_state(name, units[name])

    try:
        if active:
            core.systemctl("stop", *active)
        for name in units:
            state = verify_identity(name)
            if name in previous:
                require(state.get("ActiveState") == "inactive" and
                        state.get("UnitFileState") == previous[name]["UnitFileState"],
                        "Sakura timer did not stop safely: " + name)
            else:
                require(state.get("ActiveState") in ("inactive", "failed"),
                        "A Sakura job is running: " + name)
        yield previous
    finally:
        failures = set()
        # Attempt restoration independently for each timer, even if another fails.
        for name in active:
            service = name.removesuffix(".timer") + ".service"
            try:
                verify_identity(service)
                state = verify_identity(name)
                require(state.get("UnitFileState") == previous[name]["UnitFileState"],
                        "Sakura timer enablement changed: " + name)
                core.systemctl("start", name)
            except Exception:
                failures.add(name)
        for name in units:
            try:
                state = verify_identity(name)
                if name in previous:
                    require(all(state.get(key) == previous[name][key]
                                for key in ("ActiveState", "UnitFileState")),
                            "Sakura timer state was not restored: " + name)
            except Exception:
                failures.add(name)
        require(not failures, "Timer restoration could not be verified; repository may have been updated. "
                "Inspect systemd before retrying: " + ", ".join(sorted(failures)))



@serialized
def update(store):
    require(git("branch", "--show-current") == "main" and not git("status", "--porcelain"),
            "Update requires a clean main branch.")
    before = revision()
    git("fetch", "--no-tags", "origin", "main")
    after = git("rev-parse", "FETCH_HEAD")
    require(re.fullmatch(r"[a-f0-9]{40}", after), "Invalid fetched revision.")
    if before == after:
        print("Already up to date.")
        return 0
    git("merge-base", "--is-ancestor", before, after)
    with store.lock():
        with paused_timers(store) as previous:
            require(revision() == before and not git("status", "--porcelain"), "Repository changed during update.")
            m = create_locked(store, previous_timer_states=previous)
            print("Verified pre-update backup: " + summary(m), flush=True)
            git("merge", "--ff-only", after)
            require(revision() == after and not git("status", "--porcelain"), "Update verification failed.")
    print("Updated to " + after[:12] + ". Previously active timers restored.")
    return 0


def command(store, args):
    if args.command == "update":
        return update(store)
    if args.command == "restore":
        m = verify(store, args.backup_id)
        print(summary(m))
        if args.confirm is None:
            print("Verified. Preview only. Use --destination /new/path --confirm RESTORE to recover data.")
        else:
            require(args.destination is not None, "A new --destination is required.")
            dest = restore(store, m["id"], args.destination)
            print("Recovered: " + str(dest) + ". Live data and systemd unchanged.")
        return 0
    if args.backup_action in (None, "create"):
        m = create(store)
        print("Verified backup: " + summary(m))
        print("Path: " + str(choose(store, m["id"])))
    elif args.backup_action == "list":
        names = ids(store)
        if not names:
            print("No backups. Run sakura backup.")
        for ident in names:
            try:
                print(summary(manifest(choose(store, ident))))
            except (ValueError, OSError, TypeError, KeyError):
                print(ident + " | invalid manifest")
    elif args.backup_action == "verify":
        print("PASS: " + summary(verify(store, args.backup_id)))
    else:
        from sakura_backup_policy import command as policy_command
        return policy_command(store, args)
    return 0
