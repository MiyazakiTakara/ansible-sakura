"""Publication lifecycle on the controller (issue #41, stage 11).

    sakura publication status
    sakura publication retry
    sakura publication rebuild [--apply --confirm REBUILD] [--replace]
    sakura publication enable DIRECTORY
    sakura publication disable
    sakura publication link status | on HTTPS-ORIGIN | off

Everything here runs as the controller account, which owns the stored reports, the
publication directory and the two opt-in files (``publish.json``, ``report-link.json``).
The viewer and its service account never run this code.

Retention. When ``housekeeping`` removes a stored report, ``withdraw`` records its ID in
``.sakura-automation/publication-removed.json`` (the ledger, mode 0600, part of controller
backups), writes an empty ``<id>.removed`` marker and then deletes ``<id>.json`` from the
publication directory, so the viewer answers 410 and never 404 in between. The ledger
keeps an ID for ``MARKER_DAYS`` and at most ``MAX_MARKERS`` IDs; markers follow the ledger,
so their number stays bounded. An older ID answers 404 afterwards.

Rebuild publishes every stored report that is neither in the ledger nor a current
retention candidate, re-creates the markers and withdraws published files that have no
stored report. A report removed by retention is therefore never published again, even
into an empty directory or after a restore from an older backup.

Nothing here raises into report saving, e-mail or housekeeping: ``withdraw`` logs and
returns. The CLI commands raise ValueError with a message for the operator.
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

LEDGER_NAME = "publication-removed.json"
MARKER_SUFFIX = ".removed"
MARKER_DAYS = 365
MAX_MARKERS = 5000
LOG = logging.getLogger("sakura.reports.publish")


def _now():
    return dt.datetime.now(dt.timezone.utc)


def _private_write(path, value):
    temp = path.parent / ("." + path.name + "." + secrets.token_hex(8))
    handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=1, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.lexists(temp):
            os.unlink(temp)


# The ledger ------------------------------------------------------------------------------

def ledger(store):
    """{report_id: ISO time} of reports withdrawn by retention. A damaged ledger reads as empty."""
    path = Path(store.base) / LEDGER_NAME
    try:
        value = publish._private_json(path)
    except FileNotFoundError:
        return {}
    except (OSError, publish.Refused, ValueError):
        LOG.warning("Publication ledger unreadable; treated as empty")
        return {}
    removed = value.get("removed") if isinstance(value, dict) and value.get("version") == 1 else None
    if not isinstance(removed, dict):
        return {}
    out = {}
    for report_id, at in removed.items():
        if REPORT_ID.fullmatch(str(report_id)) and isinstance(at, str):
            try:
                dt.datetime.fromisoformat(at)
            except ValueError:
                continue
            out[report_id] = at
    return out


def _bounded(entries, now):
    cutoff = now - dt.timedelta(days=MARKER_DAYS)
    kept = {k: v for k, v in entries.items() if dt.datetime.fromisoformat(v) >= cutoff}
    newest = sorted(kept.items(), key=lambda item: (item[1], item[0]), reverse=True)[:MAX_MARKERS]
    return dict(sorted(newest))


def _save_ledger(store, entries):
    _private_write(Path(store.base) / LEDGER_NAME, {"version": 1, "removed": entries})


def validate_ledger_file(path):
    """For restore: the ledger must have the exact shape this module writes. Raises ValueError."""
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if (not isinstance(value, dict) or set(value) != {"version", "removed"} or value["version"] != 1
            or not isinstance(value["removed"], dict) or len(value["removed"]) > MAX_MARKERS
            or not all(REPORT_ID.fullmatch(str(k)) and isinstance(v, str) for k, v in value["removed"].items())):
        raise ValueError("Invalid publication ledger.")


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


def _trim_markers(fd, keep):
    removed = 0
    for name in os.listdir(fd):
        if name.endswith(MARKER_SUFFIX) and REPORT_ID.fullmatch(name[:-len(MARKER_SUFFIX)]):
            if name[:-len(MARKER_SUFFIX)] not in keep and _own_regular(fd, name) is not None:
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
    """Retention hook: record and unpublish removed reports. Never raises; returns how many were unpublished."""
    ids = [x for x in report_ids if isinstance(x, str) and REPORT_ID.fullmatch(x)]
    if not ids:
        return 0
    now = now or _now()
    try:
        entries = ledger(store)
        at = now.isoformat(timespec="seconds")
        entries.update((report_id, at) for report_id in ids)
        entries = _bounded(entries, now)
        _save_ledger(store, entries)
    except Exception:  # noqa: BLE001 - housekeeping must not stop on publication
        LOG.warning("Publication ledger could not be written")
        entries = None
    try:
        directory = publish.configured_directory(store)
        if directory is None:
            return 0
        fd = publish._open_directory(directory)
        try:
            count = sum(_unpublish(fd, report_id) for report_id in ids)
            if entries is not None:
                _trim_markers(fd, entries)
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


def plan(store):
    """What rebuild would do, and the state ``status`` shows. Raises Refused for an unusable directory."""
    directory = publish.configured_directory(store)
    if directory is None:
        raise ValueError("Publication is off. Enable it with 'sakura publication enable DIRECTORY'.")
    sources, unreadable = _sources(store)
    entries = ledger(store)
    candidates = _retention_candidates(store)
    fd = publish._open_directory(directory)
    try:
        published, markers = _listing(fd)
    finally:
        os.close(fd)
    result = {"directory": str(directory), "sources": len(sources), "unreadable": unreadable,
              "current": [], "stale": [], "invalid": [], "missing": [], "withheld": [],
              "orphans": sorted(published - set(sources) - set(entries)),
              "withdraw": sorted(published & set(entries)),
              "markers": len(markers), "markers_missing": sorted(set(entries) - markers),
              "markers_extra": sorted(markers - set(entries)), "ledger": len(entries)}
    for report_id, (_, report) in sorted(sources.items()):
        if report_id in entries or report_id in candidates:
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


def rebuild(store, *, replace=False):
    """Bring the publication directory in line with the stored reports. Returns counts."""
    with store.lock():
        state = plan(store)
        directory = Path(state["directory"])
        sources, _ = _sources(store)
        entries = ledger(store)
        counts = {"published": 0, "replaced": 0, "refused": 0, "withdrawn": 0, "markers_removed": 0}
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
            for report_id in state["withdraw"] + state["orphans"]:
                counts["withdrawn"] += int(_unpublish(fd, report_id))
            if state["orphans"]:
                now = _now()
                entries.update((x, now.isoformat(timespec="seconds")) for x in state["orphans"])
                entries = _bounded(entries, now)
                _save_ledger(store, entries)
            for report_id in entries:
                _mark(fd, report_id)
            counts["markers_removed"] = _trim_markers(fd, entries)
        finally:
            os.close(fd)
        return counts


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
        with store.lock():
            pending = publish.retry_pending(store)
            withdrawn = withdraw(store, list(ledger(store)))
        print(f"Queued publications still pending: {len(pending)}. Removed reports withdrawn now: {withdrawn}. "
              "No playbooks executed and no e-mail sent.")
        return int(bool(pending))
    if action == "rebuild":
        if args.apply != (args.confirm == "REBUILD"):
            raise ValueError("Rebuilding requires --apply --confirm REBUILD.")
        if args.apply:
            counts = rebuild(store, replace=args.replace)
            print("Rebuilt: " + ", ".join(f"{k} {v}" for k, v in counts.items()) +
                  ". No playbooks executed and no e-mail sent.")
            return int(bool(counts["refused"]))
    state = plan(store)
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
    print(f"Removed markers (410): {state['markers']} of at most {MAX_MARKERS}, kept {MARKER_DAYS} days")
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
    enable_parser = actions.add_parser("enable", help="publish new reports into DIRECTORY")
    enable_parser.add_argument("directory")
    actions.add_parser("disable", help="stop publishing; keeps published files")
    link = actions.add_parser("link", help="the View full report link in e-mail")
    link_actions = link.add_subparsers(dest="link_action", required=True)
    link_actions.add_parser("status")
    on = link_actions.add_parser("on")
    on.add_argument("origin", help="the viewer's HTTPS origin, for example https://reports.example.org")
    link_actions.add_parser("off")
