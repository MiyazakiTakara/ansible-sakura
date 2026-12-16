"""Publication lifecycle on the controller (issue #41, stage 11).

    sakura publication status
    sakura publication retry
    sakura publication rebuild [--apply --confirm REBUILD] [--replace]
    sakura publication repair-register --confirm REPAIR
    sakura publication enable DIRECTORY
    sakura publication disable
    sakura publication link status | on HTTPS-ORIGIN | off

Everything here runs as the controller account, which owns the stored reports, the
publication directory and the two opt-in files (``publish.json``, ``report-link.json``).
The viewer and its service account never run this code.

Retention keeps two separate records:

* The removal register, ``.sakura-automation/publication-removed.json`` (mode 0600, part of
  controller backups), is the lasting record: every report ID removed by retention, with
  the time, up to ``MAX_REMOVED`` IDs (the oldest leave first). Rebuild and retry never
  publish an ID in it. Recovering a controller backup merges the live register into the
  recovered one, so an older backup cannot bring removed reports back.
* ``<id>.removed`` markers in the publication directory make the viewer answer 410. They
  are derived from the register and bounded: ``MARKER_DAYS`` days, at most ``MAX_MARKERS``.
  After that an ID answers 404, but it stays in the register. A marker also blocks
  publication of its ID at the lowest level (``sakura_report_publish.write``).

A register that cannot be read is never taken as empty. Withdrawals then go to a queue,
``publication-removed.queue.json``, the markers are still written, and rebuild and retry
refuse until the register is restored from a controller backup or rebuilt from the
markers with ``repair-register``. Saving reports and sending e-mail are not affected:
``withdraw`` logs and returns, it never raises. The CLI commands raise ValueError with a
message for the operator.
"""
import datetime as dt
import json
import logging
import os
from pathlib import Path
import secrets
import stat

import sakura_report_link as report_link
import sakura_report_publish as publish
from sakura_report_model import REPORT_ID

LEDGER_NAME = "publication-removed.json"   # the lasting removal register
QUEUE_NAME = "publication-removed.queue.json"
REGISTER_VERSION = 2
MARKER_SUFFIX = publish.REMOVED_SUFFIX
MARKER_DAYS = 365
MAX_MARKERS = 5000
MAX_REMOVED = 100_000
# One entry is '"<28-character ID>":"<25-character time>",' (58 bytes); the limit leaves room.
ENTRY_BYTES = 64
MAX_REGISTER_BYTES = MAX_REMOVED * ENTRY_BYTES + 1024
LOG = logging.getLogger("sakura.reports.publish")


class RegisterDamaged(ValueError):
    """The removal register (or its queue) exists but cannot be trusted."""


def _now():
    return dt.datetime.now(dt.timezone.utc)


def _private_write(path, value, compact=False):
    temp = path.parent / ("." + path.name + "." + secrets.token_hex(8))
    handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            if compact:
                json.dump(value, stream, sort_keys=True, separators=(",", ":"))
            else:
                json.dump(value, stream, indent=1, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.lexists(temp):
            os.unlink(temp)


# The register ------------------------------------------------------------------------------

def _no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _time(value):
    at = dt.datetime.fromisoformat(value)
    if at.tzinfo is None:
        raise ValueError("no time zone")
    return at


def _read_register_file(path, limit=MAX_REGISTER_BYTES):
    """{report_id: ISO time}; {} when the file does not exist; RegisterDamaged for anything else."""
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise RegisterDamaged(f"{Path(path).name} cannot be opened ({exc.strerror})") from None
    with os.fdopen(handle, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RegisterDamaged(f"{Path(path).name} is not a regular file")
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise RegisterDamaged(f"{Path(path).name} must belong to this account with mode 600")
        if info.st_size > limit:
            raise RegisterDamaged(f"{Path(path).name} is larger than {limit} bytes")
        raw = stream.read(limit + 1)
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates)
        if not isinstance(value, dict) or set(value) != {"version", "removed"} or value["version"] != REGISTER_VERSION:
            raise ValueError("format")
        removed = value["removed"]
        if not isinstance(removed, dict) or len(removed) > MAX_REMOVED:
            raise ValueError("entries")
        for report_id, at in removed.items():
            if not REPORT_ID.fullmatch(report_id) or not isinstance(at, str):
                raise ValueError("entry")
            _time(at)
    except (UnicodeDecodeError, ValueError, TypeError, RecursionError):
        raise RegisterDamaged(f"{Path(path).name} is damaged") from None
    return removed


def ledger(store):
    """The removal register: {report_id: ISO time}. Raises RegisterDamaged; never reads a damaged file as empty."""
    return _read_register_file(Path(store.base) / LEDGER_NAME)


def queued_removals(store):
    """Withdrawals not yet in the register (it was damaged or could not be written). Raises RegisterDamaged."""
    return _read_register_file(Path(store.base) / QUEUE_NAME)


def removed_ids(store):
    """Every ID removed by retention: the register and its queue. Raises RegisterDamaged."""
    return {**queued_removals(store), **ledger(store)}


def _bounded(entries):
    """The register keeps the newest MAX_REMOVED IDs."""
    newest = sorted(entries.items(), key=lambda item: (_time(item[1]), item[0]), reverse=True)[:MAX_REMOVED]
    return dict(sorted(newest))


def marker_ids(entries, now):
    """The IDs that answer 410: removed within MARKER_DAYS, the newest MAX_MARKERS of them."""
    cutoff = now - dt.timedelta(days=MARKER_DAYS)
    recent = [(k, v) for k, v in entries.items() if _time(v) >= cutoff]
    recent.sort(key=lambda item: (_time(item[1]), item[0]), reverse=True)
    return {k for k, _ in recent[:MAX_MARKERS]}


def _save_ledger(store, entries):
    _private_write(Path(store.base) / LEDGER_NAME, {"version": REGISTER_VERSION, "removed": _bounded(entries)},
                   compact=True)


def _save_queue(store, entries):
    path = Path(store.base) / QUEUE_NAME
    if entries:
        _private_write(path, {"version": REGISTER_VERSION, "removed": _bounded(entries)}, compact=True)
    else:
        path.unlink(missing_ok=True)


def _merge_queue(store):
    """Move queued withdrawals into the register. Raises RegisterDamaged; returns the register."""
    entries = ledger(store)
    queued = queued_removals(store)
    if queued:
        entries = {**queued, **entries}
        _save_ledger(store, entries)
        _save_queue(store, {})
    return entries


def validate_ledger_file(path):
    """For restore: the register must have the exact shape this module writes. Raises ValueError."""
    _read_register_file(Path(path))


def merge_into_recovered(recovered, live):
    """Recovery of a controller backup: the recovered register gains every ID the live one has.

    Returns how many IDs were added. Raises RegisterDamaged when the live register or its queue
    is damaged: the caller decides (the markers in the publication directory still protect).
    """
    current = removed_ids(live)
    entries = ledger(recovered)
    added = {k: v for k, v in current.items() if k not in entries}
    if added:
        _save_ledger(recovered, {**entries, **added})
    return len(added)


# The publication directory -----------------------------------------------------------------

def _own_regular(fd, name):
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise publish.Refused("unsafe_file")
    return info


def _mark(fd, report_id):
    name = report_id + MARKER_SUFFIX
    if _own_regular(fd, name) is None:
        handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            os.fchmod(handle, publish.FILE_MODE)
            os.fsync(handle)
        finally:
            os.close(handle)


def _unpublish(fd, report_id):
    """Marker first, then the file: the viewer answers 410, never 404, while this runs."""
    _mark(fd, report_id)
    if _own_regular(fd, report_id + ".json") is not None:
        os.unlink(report_id + ".json", dir_fd=fd)
        return True
    return False


def _trim_markers(fd, keep, known):
    """Remove markers of registered IDs that left the marker window. A marker the register does not
    know is never removed here: rebuild first records it."""
    removed = 0
    for name in os.listdir(fd):
        if name.endswith(MARKER_SUFFIX) and REPORT_ID.fullmatch(name[:-len(MARKER_SUFFIX)]):
            report_id = name[:-len(MARKER_SUFFIX)]
            if report_id in known and report_id not in keep and _own_regular(fd, name) is not None:
                os.unlink(name, dir_fd=fd)
                removed += 1
    return removed


def _listing(fd):
    published, markers = set(), set()
    for name in os.listdir(fd):
        if name.endswith(".json") and REPORT_ID.fullmatch(name[:-5]):
            published.add(name[:-5])
        elif name.endswith(MARKER_SUFFIX) and REPORT_ID.fullmatch(name[:-len(MARKER_SUFFIX)]):
            markers.add(name[:-len(MARKER_SUFFIX)])
    return published, markers


def withdraw(store, report_ids, now=None):
    """Retention hook: record and unpublish removed reports. Never raises; returns how many were unpublished.

    With a usable register the IDs are recorded there. Otherwise they are queued, and the
    damaged register is left exactly as it is for the operator.
    """
    ids = [x for x in report_ids if isinstance(x, str) and REPORT_ID.fullmatch(x)]
    if not ids:
        return 0
    now = now or _now()
    at = now.isoformat(timespec="seconds")
    entries = None
    try:
        entries = _merge_queue(store)
        for report_id in ids:
            entries.setdefault(report_id, at)
        _save_ledger(store, entries)
    except Exception as exc:  # noqa: BLE001 - housekeeping must not stop on publication
        entries = None
        LOG.warning("Removal register unusable (%s); the withdrawal is queued. See 'sakura publication status'.",
                    exc if isinstance(exc, RegisterDamaged) else type(exc).__name__)
        try:
            queued = queued_removals(store)
            for report_id in ids:
                queued.setdefault(report_id, at)
            _save_queue(store, queued)
        except Exception:  # noqa: BLE001
            LOG.error("Removed reports could not be recorded; their markers still answer 410")
    try:
        publish.drop_pending(store, ids)
    except Exception:  # noqa: BLE001
        pass
    try:
        directory = publish.configured_directory(store)
        if directory is None:
            return 0
        fd = publish._open_directory(directory)
        try:
            count = sum(_unpublish(fd, report_id) for report_id in ids)
            if entries is not None:
                _trim_markers(fd, marker_ids(entries, now), entries)
            return count
        finally:
            os.close(fd)
    except Exception:  # noqa: BLE001
        LOG.warning("Removed reports could not be withdrawn from publication; run 'sakura publication retry'")
        return 0


def _sources(store):
    """{report_id: (path, report)} of stored reports that can be read; and the count of unreadable ones."""
    import sakura_report_link as link
    out, unreadable = {}, 0
    for path in store.reports():
        try:
            report = store.load_report(path)
            report_id = link.report_id_of(report, path)
            if report_id is None:
                raise ValueError()
            out[report_id] = (path, report)
        except Exception:  # noqa: BLE001 - counted, never fatal
            unreadable += 1
    return out, unreadable


def _retention_candidates(store):
    import sakura_report_lifecycle as lifecycle
    try:
        cfg = store.config()
        rows, _ = lifecycle.report_rows(store)
        return {Path(p).stem for p in lifecycle.prune_candidates(cfg, rows, lifecycle.utcnow())}
    except Exception:  # noqa: BLE001 - an unusable policy withholds nothing extra
        return set()


def plan(store, now=None):
    """What rebuild would do, and the state ``status`` shows.

    Raises ValueError when publication is off, RegisterDamaged for an unusable register,
    and Refused for an unusable directory.
    """
    directory = publish.configured_directory(store)
    if directory is None:
        raise ValueError("Publication is off. Enable it with 'sakura publication enable DIRECTORY'.")
    now = now or _now()
    entries = ledger(store)
    queued = queued_removals(store)
    removed = {**queued, **entries}
    sources, unreadable = _sources(store)
    candidates = _retention_candidates(store)
    fd = publish._open_directory(directory)
    try:
        published, markers = _listing(fd)
    finally:
        os.close(fd)
    blocked = set(removed) | markers
    keep = marker_ids(removed, now)
    result = {"directory": str(directory), "sources": len(sources), "unreadable": unreadable,
              "current": [], "stale": [], "invalid": [], "missing": [], "withheld": [],
              "orphans": sorted(published - set(sources) - blocked),
              "withdraw": sorted(published & blocked),
              "markers": len(markers), "markers_missing": sorted(keep - markers),
              "markers_unrecorded": sorted(markers - set(removed)),
              "markers_expired": sorted((markers & set(removed)) - keep),
              "ledger": len(entries), "queued": len(queued)}
    for report_id, (_, report) in sorted(sources.items()):
        if report_id in blocked or report_id in candidates:
            result["withheld"].append(report_id)
        elif report_id not in published:
            result["missing"].append(report_id)
        elif publish.is_published(store, report, report_id):
            exact = _exact(store, directory, report, report_id)
            result["current" if exact else "stale"].append(report_id)
        else:
            result["invalid"].append(report_id)
    return result


def _exact(store, directory, report, report_id):
    fd = publish._open_directory(directory)
    try:
        data = publish._read_existing(fd, report_id + ".json")
    finally:
        os.close(fd)
    return data == publish.encode(publish.project(report, report_id))


def _refuse_damaged(action):
    def wrap(exc):
        return ValueError(f"{exc}. {action} refused: a damaged removal register could let removed reports be "
                          "published again. Restore it from a controller backup ('sakura backup'), or rebuild it "
                          "from the 410 markers with 'sakura publication repair-register --confirm REPAIR'. "
                          "Saving reports and e-mail are not affected.")
    return wrap


def _record(store, entries, ids, now):
    added = [x for x in ids if x not in entries]
    if added:
        at = now.isoformat(timespec="seconds")
        entries.update((x, at) for x in added)
        _save_ledger(store, entries)
    return len(added)


def rebuild(store, *, replace=False, now=None):
    """Bring the publication directory in line with the stored reports. Returns counts.

    Never publishes an ID in the register, its queue or with a marker; markers the register
    does not know (for example after the register was restored from an older backup) are
    recorded first.
    """
    now = now or _now()
    with store.lock():
        try:
            entries = _merge_queue(store)
            state = plan(store, now)
        except RegisterDamaged as exc:
            raise _refuse_damaged("Rebuild")(exc) from None
        directory = Path(state["directory"])
        sources, _ = _sources(store)
        counts = {"published": 0, "replaced": 0, "refused": 0, "withdrawn": 0, "recorded": 0, "markers_removed": 0}
        counts["recorded"] = _record(store, entries, state["markers_unrecorded"] + state["orphans"], now)
        fd = publish._open_directory(directory)
        try:
            for report_id in state["missing"] + (state["invalid"] + state["stale"] if replace else []):
                path, report = sources[report_id]
                if report_id not in state["missing"]:
                    if _own_regular(fd, report_id + ".json") is not None:
                        os.unlink(report_id + ".json", dir_fd=fd)
                        counts["replaced"] += 1
                try:
                    publish.publish(report, directory, report_id)
                    counts["published"] += 1
                except publish.Refused as exc:
                    LOG.warning("Report publication refused (%s) for %s", exc.code, report_id)
                    counts["refused"] += 1
            counts["withdrawn"], counts["markers_removed"] = _sync_markers(fd, entries, state, now)
        finally:
            os.close(fd)
        return counts


def _sync_markers(fd, entries, state, now):
    """Unpublish what the register removed, write the markers it keeps and trim the expired ones."""
    withdrawn = sum(int(_unpublish(fd, x)) for x in state["withdraw"] + state["orphans"])
    keep = marker_ids(entries, now)
    for report_id in keep:
        _mark(fd, report_id)
    return withdrawn, _trim_markers(fd, keep, entries)


def retry(store, now=None):
    """Queued publications (never a removed ID) and queued withdrawals. Returns (pending, withdrawn)."""
    now = now or _now()
    with store.lock():
        try:
            entries = _merge_queue(store)
        except RegisterDamaged as exc:
            raise _refuse_damaged("Retry")(exc) from None
        publish.drop_pending(store, set(entries))
        pending = publish.retry_pending(store)
        directory = publish.configured_directory(store)
        withdrawn = 0
        if directory is not None:
            state = plan(store, now)
            fd = publish._open_directory(directory)
            try:
                withdrawn, _ = _sync_markers(fd, entries, {**state, "orphans": []}, now)
            finally:
                os.close(fd)
        return pending, withdrawn


def repair_register(store, now=None):
    """Replace a damaged register by one built from the 410 markers and the queue. Returns (kept_aside, count)."""
    now = now or _now()
    with store.lock():
        path = Path(store.base) / LEDGER_NAME
        try:
            ledger(store)
            raise ValueError("The removal register is readable; nothing to repair.")
        except RegisterDamaged:
            pass
        directory = publish.configured_directory(store)
        if directory is None:
            raise ValueError("Publication is off: there are no markers to rebuild the register from. "
                             "Restore publication-removed.json from a controller backup instead.")
        entries = {}
        fd = publish._open_directory(directory)
        try:
            _, markers = _listing(fd)
            for report_id in markers:
                info = _own_regular(fd, report_id + MARKER_SUFFIX)
                if info is not None:
                    entries[report_id] = dt.datetime.fromtimestamp(info.st_mtime, dt.timezone.utc).isoformat(
                        timespec="seconds")
        finally:
            os.close(fd)
        try:
            entries.update(queued_removals(store))
        except RegisterDamaged:
            pass
        aside = path.with_name(path.name + ".damaged-" + now.strftime("%Y%m%dT%H%M%S"))
        os.replace(path, aside)
        _save_ledger(store, entries)
        _save_queue(store, {})
        return aside, len(entries)


# Opt-in files ---------------------------------------------------------------------------------

def enable(store, directory):
    directory = str(directory)
    config = {"version": 1, "directory": directory}
    path = Path(store.base) / publish.CONFIG_NAME
    previous = path.read_bytes() if path.exists() else None
    _private_write(path, config)
    try:
        publish.configured_directory(store)
        fd = publish._open_directory(Path(directory))
        os.close(fd)
    except publish.Refused as exc:
        if previous is None:
            path.unlink()
        else:
            path.write_bytes(previous)
        raise ValueError("Publication directory refused (" + exc.code + "). Nothing changed.") from None


def link_on(store, origin):
    try:
        normalised = report_link.normalise(origin)
    except report_link.Invalid as exc:
        raise ValueError("Viewer address refused (" + exc.code + "). Use https://host[:port] only.") from None
    _private_write(Path(store.base) / report_link.CONFIG_NAME, {"version": 1, "base_url": normalised})
    return normalised


def command(store, args):
    action = args.publication_action
    if action == "enable":
        enable(store, args.directory)
        print("Publication enabled: " + args.directory + ". New reports are published after they are saved.")
        return 0
    if action == "disable":
        path = Path(store.base) / publish.CONFIG_NAME
        path.unlink(missing_ok=True)
        print("Publication disabled. Published files were kept; e-mail links stop with it.")
        return 0
    if action == "link":
        if args.link_action == "on":
            print("E-mail link enabled: " + link_on(store, args.origin) + "/reports/<report ID>")
        elif args.link_action == "off":
            (Path(store.base) / report_link.CONFIG_NAME).unlink(missing_ok=True)
            print("E-mail link disabled. Messages are sent exactly as before.")
        else:
            try:
                origin = report_link.configured_origin(store)
                print("E-mail link: " + (origin + "/reports/<report ID>" if origin else "off"))
            except report_link.Invalid as exc:
                print("E-mail link: configuration refused (" + exc.code + "); messages are sent without it")
                return 1
        return 0
    if action == "retry":
        pending, withdrawn = retry(store)
        print(f"Queued publications still pending: {len(pending)}. Removed reports withdrawn now: {withdrawn}. "
              "No playbooks executed and no e-mail sent.")
        return int(bool(pending))
    if action == "repair-register":
        if args.confirm != "REPAIR":
            raise ValueError("Repairing the removal register requires --confirm REPAIR.")
        aside, count = repair_register(store)
        print(f"Removal register rebuilt from the 410 markers and the queue: {count} IDs. The damaged file was "
              f"kept as {aside.name}. IDs whose markers had already expired are not in it; restoring "
              "publication-removed.json from a controller backup recovers them.")
        return 0
    if action == "rebuild":
        if args.apply != (args.confirm == "REBUILD"):
            raise ValueError("Rebuilding requires --apply --confirm REBUILD.")
        if args.apply:
            counts = rebuild(store, replace=args.replace)
            print("Rebuilt: " + ", ".join(f"{k} {v}" for k, v in counts.items()) +
                  ". No playbooks executed and no e-mail sent.")
            return int(bool(counts["refused"]))
    try:
        state = plan(store)
    except RegisterDamaged as exc:
        print(f"Removal register: DAMAGED ({exc}).")
        print("Rebuild and retry refuse until it is restored from a controller backup ('sakura backup') or rebuilt "
              "from the 410 markers with 'sakura publication repair-register --confirm REPAIR'. New reports are "
              "still saved, published and sent.")
        return 1
    try:
        origin = report_link.configured_origin(store)
        link_state = origin or "off"
    except report_link.Invalid as exc:
        link_state = "configuration refused (" + exc.code + ")"
    status = publish._load_pending(store)
    print("Publication directory: " + state["directory"])
    print(f"Stored reports: {state['sources']} (unreadable {state['unreadable']})")
    print(f"Published and current: {len(state['current'])}; published by earlier rules: {len(state['stale'])}")
    print(f"Not published: {len(state['missing'])}; invalid or conflicting: {len(state['invalid'])}")
    print(f"Withheld (removed by retention or due for removal): {len(state['withheld'])}")
    print(f"Published without a stored report: {len(state['orphans'])}; still to withdraw: {len(state['withdraw'])}")
    print(f"Removal register: {state['ledger']} IDs of at most {MAX_REMOVED}; queued {state['queued']}")
    print(f"Removed markers (410): {state['markers']} of at most {MAX_MARKERS}, kept {MARKER_DAYS} days; "
          f"to write {len(state['markers_missing'])}, to record {len(state['markers_unrecorded'])}, "
          f"expired {len(state['markers_expired'])}")
    print("Queued publications: " + str(len(status)))
    print("E-mail link: " + link_state)
    if action == "rebuild":
        print("Preview only. Use --apply --confirm REBUILD to publish the missing reports"
              + (" and replace invalid ones." if args.replace else "."))
    return 0


def add_arguments(sub):
    publication = sub.add_parser("publication", help="publication for the report viewer: status, retry, rebuild")
    actions = publication.add_subparsers(dest="publication_action", required=True)
    actions.add_parser("status", help="compare stored and published reports")
    actions.add_parser("retry", help="retry queued publications and withdrawals; never runs playbooks")
    rebuild_parser = actions.add_parser("rebuild", help="publish stored reports again; never restores removed ones")
    rebuild_parser.add_argument("--apply", action="store_true")
    rebuild_parser.add_argument("--confirm")
    rebuild_parser.add_argument("--replace", action="store_true", help="also replace invalid or older publications")
    repair = actions.add_parser("repair-register", help="rebuild a damaged removal register from the 410 markers")
    repair.add_argument("--confirm")
    enable_parser = actions.add_parser("enable", help="publish new reports into DIRECTORY")
    enable_parser.add_argument("directory")
    actions.add_parser("disable", help="stop publishing; keeps published files")
    link = actions.add_parser("link", help="the View full report link in e-mail")
    link_actions = link.add_subparsers(dest="link_action", required=True)
    link_actions.add_parser("status")
    on = link_actions.add_parser("on")
    on.add_argument("origin", help="the viewer's HTTPS origin, for example https://reports.example.org")
    link_actions.add_parser("off")
