"""Private profile definitions. Call mutations while holding the runner lock."""
import re
from pathlib import Path
import stat

CUSTOM_ID = r"custom-[a-z0-9][a-z0-9-]{0,39}"
PROFILE_ID = r"[a-z][a-z0-9-]{0,47}"


def valid_id(name):
    return isinstance(name, str) and re.fullmatch(PROFILE_ID, name) is not None


def validate(record):
    from sakura_report_profiles import ALLOWED
    if not isinstance(record, dict) or set(record) != {"id", "title", "checks", "version"}:
        raise ValueError("Invalid custom profile definition.")
    ident, title, checks = record["id"], record["title"], record["checks"]
    if not isinstance(ident, str) or not re.fullmatch(CUSTOM_ID, ident):
        raise ValueError("Use a profile ID starting with custom- followed by lowercase letters, digits or hyphens.")
    if not isinstance(title, str) or not 1 <= len(title) <= 64 or not title.isprintable():
        raise ValueError("Profile title must contain 1–64 printable characters.")
    if type(record["version"]) is not int or record["version"] != 1:
        raise ValueError("Unsupported profile format.")
    if (not isinstance(checks, list) or not checks or len(checks) > len(ALLOWED) or
            any(not isinstance(c, str) or c not in ALLOWED for c in checks) or
            len(set(checks)) != len(checks)):
        raise ValueError("Choose distinct checks from the approved report profile library.")
    return record


def path(store, ident):
    from sakura_console import private_dir
    if not isinstance(ident, str) or not re.fullmatch(CUSTOM_ID, ident):
        raise ValueError("Invalid custom profile ID.")
    return private_dir(store.base / "profiles") / (ident + ".json")


def load(store, ident):
    from sakura_console import private_read
    p = path(store, ident)
    s = p.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_size > 32768:
        raise ValueError("Unsafe profile file.")
    rec = validate(private_read(p))
    if rec["id"] != ident:
        raise ValueError("Profile ID mismatch.")
    return rec


def list_custom(store):
    return [load(store, p.stem) for p in sorted(path(store, "custom-placeholder").parent.glob("*.json"))]


def references(store, ident):
    from sakura_jobs import jobs
    return [job["id"] for job in jobs(store) if job["task"] == "profile-" + ident]


def save(store, ident, title, checks, *, previous=None):
    from sakura_console import atomic_json
    rec = validate({"id": ident, "title": title, "checks": list(checks), "version": 1})
    p = path(store, ident)
    if previous is None:
        if p.exists() or p.is_symlink() or references(store, ident):
            raise ValueError("Profile already exists or is referenced by a job.")
    else:
        if load(store, ident) != previous:
            raise ValueError("Profile changed; reopen it before editing.")
        if references(store, ident):
            raise ValueError("Remove or change referencing jobs before editing this profile.")
    atomic_json(p, rec)
    return rec


def delete(store, ident, previous):
    if load(store, ident) != previous:
        raise ValueError("Profile changed; reopen it before deletion.")
    if references(store, ident):
        raise ValueError("Remove or change referencing jobs before deleting this profile.")
    path(store, ident).unlink()


def local_ids(root):
    directory = Path(root) / ".sakura-automation" / "profiles"
    if directory.is_symlink() or not directory.is_dir():
        return []
    return sorted(p.stem for p in directory.glob("*.json")
                  if not p.is_symlink() and p.is_file() and re.fullmatch(CUSTOM_ID, p.stem))
