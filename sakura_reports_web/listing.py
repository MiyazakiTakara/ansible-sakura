"""The report list (issue #41, stage 7): an in-memory index of published reports.

Where the data comes from
    Only from ``ReportStore``: the publication directory checked at start,
    each file opened without following links and fully validated
    (re-projected) before it is summarised. Nothing else on the controller is
    read. A summary keeps only what the list shows and searches: the title,
    kind, finish time, target, host and check names and counts, the stored run
    status and the saved assessment's severity counts. No measurement value,
    output or path.

How it stays fast with thousands of reports
    The directory listing is read again at most every ``REFRESH_SECONDS``.
    A file is validated and summarised once and kept while its inode, size,
    modification and change times stay the same, so a refresh costs one
    ``stat`` per report plus the work for new or changed files. Filtering,
    sorting and paging run over the in-memory summaries. The first build
    runs in a background thread at start; until it finishes, the list page
    shows a loading state that refreshes itself.

What is not listed
    Files that fail validation (counted and shown as "could not be read"),
    reports removed by retention (``.removed`` markers) and any other file.
"""
from dataclasses import dataclass
import errno
import logging
import os
import re
import stat
import threading
import time

import sakura_reports_view as view
from sakura_report_model import REPORT_ID

from .store import OK, REMOVED, MISSING, UNAVAILABLE, UnsafeDirectory

LOG = logging.getLogger("sakura.reports.web")
LOG.addHandler(logging.NullHandler())

PAGE_SIZE = 25
REFRESH_SECONDS = 5
MAX_REPORTS = 100_000
MAX_QUERY = 120
FILE = re.compile(r"(" + REPORT_ID.pattern + r")\.json")

LEVELS = view.LEVELS
SEVERITY_FILTER = (*LEVELS, "none", "unassessed")
SEVERITY_RANK = {level: i for i, level in enumerate(SEVERITY_FILTER)}
STATUS_FILTER = (("OK", "OK"), ("WARNING", "Warning"), ("ERROR", "Error"))
STATUS_LABEL = {"OK": "OK", "WARNING": "Warning", "ERROR": "Error", "UNKNOWN": "Unknown"}
# Built-in profiles: those the view model names (tests/test_reports_web_isolation.py
# keeps that list equal to the controller's profile registry). Any other profile ID
# is one an administrator defined (custom-...), listed as "Custom profile".
BUILT_IN_PROFILES = tuple(k for k in view.PROFILE_KIND if k not in ("check", "maintenance", "legacy"))
KINDS = ("comprehensive", "health", "security", "applications", "backup", "updates", "routine", "custom", "check",
         "maintenance", "legacy")
assert set(BUILT_IN_PROFILES) <= set(KINDS), "a new built-in profile needs a list filter"
KIND_LABEL = {**view.PROFILE_KIND, "custom": "Custom profile"}
ORDERS = (("newest", "Newest first"), ("oldest", "Oldest first"), ("severity", "Highest finding first"))


@dataclass(frozen=True)
class Entry:
    report_id: str
    title: str
    kind: str              # one of KINDS
    kind_label: str
    finished: float        # seconds since the epoch, for sorting; -inf when unknown
    when: dict             # Europe/Warsaw date, weekday and time (view.when)
    target: str | None
    hosts: int
    checks: int
    status: str            # OK, WARNING, ERROR or UNKNOWN: the stored run status
    highest: str           # critical .. info, none, unassessed: from the saved assessment
    counts: tuple          # ((level, count), ...) for levels with findings
    historical: bool       # saved before report format 2 (a legacy report)
    partial: bool          # a planned check did not run, or a host failed or was unreachable
    unassessed: bool
    text: str              # lower-case search text: titles, ID, target, hosts, checks and their names


def _kind(m):
    profile = m["profile"]
    if profile:
        return profile.get("id") if profile.get("id") in BUILT_IN_PROFILES else "custom"
    if m["legacy"]:
        return "legacy"
    if m["report"].get("application_checks"):
        return "maintenance"
    if any((view.registry.CHECKS.get(run["file"]) or view.registry.Check("", "")).controlled for run in m["runs"]):
        return "maintenance"
    return "check"


def _timestamp(iso):
    moment = view._moment(iso)
    return moment.timestamp() if moment is not None else float("-inf")


def summarise(report_id, report):
    """The list entry of one validated report."""
    m = view.model(report)
    a = m["a"]
    title = view.report_title(report.get("title")) or report_id
    kind = _kind(m)
    cov = view.coverage(m)
    troubled = any(e.get("type") in ("failure", "unreachable") for run in m["runs"] for e in run["events"])
    not_run = any(run.get("not_run") for run in m["runs"])
    # Execution only: an UNKNOWN measurement is the producer's outcome, shown by the report itself.
    partial = bool(troubled or not_run or (cov and (cov["counts"]["NOT_RUN"] or cov["counts"]["FAILED"])))
    checks = sorted(m["checks"])
    words = [report.get("title") or "", title, report_id, report.get("target") or "", *m["hosts"], *checks,
             *(view.check_name(c) for c in checks), KIND_LABEL.get(kind, ""),
             (m["profile"] or {}).get("id") or "", (m["profile"] or {}).get("title") or ""]
    return Entry(
        report_id=report_id, title=title, kind=kind, kind_label=view.report_kind(m), finished=_timestamp(
            report.get("finished")), when=view.when(report.get("finished")), target=report.get("target"),
        hosts=len(m["hosts"]), checks=len(checks),
        status=view.REPORT_STATUS.get(report.get("status"), "UNKNOWN"), highest=view.highest(a),
        counts=tuple((level, a["severity_counts"][level]) for level in LEVELS if a and a["severity_counts"].get(level)),
        historical=m["legacy"], partial=partial, unassessed=not a,
        text="\n".join(str(w) for w in words).lower())


@dataclass(frozen=True)
class Snapshot:
    entries: tuple          # newest first
    unreadable: int         # files that failed validation
    built_at: float


class Unavailable(Exception):
    """The publication directory cannot be listed (fail-closed: no list is shown).

    ``reason`` names the step, safe to log: no path, report data or error text.
    """

    def __init__(self, reason="index"):
        super().__init__(reason)
        self.reason = reason


class ReportIndex:
    def __init__(self, store, clock=time.monotonic, refresh_seconds=REFRESH_SECONDS):
        self.store = store
        self.clock = clock
        self.refresh_seconds = refresh_seconds
        self._cache = {}           # report_id -> (file key, Entry or None)
        self._snapshot = None
        self._error = False
        self._thread = None
        self._lock = threading.Lock()

    # Building ----------------------------------------------------------

    def _files(self):
        """[(report_id, key)] of the publication directory. Raises Unavailable."""
        try:
            fd = self.store._open_dir()
        except UnsafeDirectory as error:
            LOG.error("Publication directory refused: %s", error)
            raise Unavailable("publication directory refused") from None
        files = []
        try:
            with os.scandir(fd) as entries:
                for item in entries:
                    match = FILE.fullmatch(item.name)
                    if not match:
                        continue
                    try:
                        info = item.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    files.append((match.group(1), (stat.S_IFMT(info.st_mode), info.st_ino, info.st_size,
                                                   info.st_mtime_ns, info.st_ctime_ns)))
                    if len(files) > MAX_REPORTS:
                        LOG.error("Publication directory holds more than %d reports; the list is refused",
                                  MAX_REPORTS)
                        raise Unavailable("too many reports")
        except OSError as error:
            raise Unavailable("publication directory unreadable: " + errno.errorcode.get(error.errno, "OSError")) \
                from None
        finally:
            os.close(fd)
        return files

    def refresh(self):
        """Read the directory again and summarise new or changed files. Raises Unavailable."""
        with self._lock:
            return self._refresh_locked()

    def _refresh_locked(self):
        try:
            snapshot = self._rebuild()
        except Unavailable:
            self._error = True
            raise
        except Exception:
            self._error = True
            raise
        self._snapshot = snapshot
        self._error = False
        return snapshot

    def _rebuild(self):
        cache, entries, unreadable = {}, [], 0
        for report_id, key in self._files():
            cached = self._cache.get(report_id)
            if cached is not None and cached[0] == key:
                entry = cached[1]
            else:
                entry = self._load(report_id)
                if entry is False:
                    continue  # gone or removed meanwhile; seen again next time
            cache[report_id] = (key, entry)
            if entry is None:
                unreadable += 1
            else:
                entries.append(entry)
        entries.sort(key=lambda e: (e.finished, e.report_id), reverse=True)
        self._cache = cache
        return Snapshot(tuple(entries), unreadable, self.clock())

    def _load(self, report_id):
        """The Entry, None when the file fails validation, False when it went away meanwhile."""
        state, projection = self.store.get(report_id)
        if state in (MISSING, REMOVED):
            return False
        if state == UNAVAILABLE:
            raise Unavailable("report store unavailable")
        if state != OK:
            return None
        try:
            return summarise(report_id, projection)
        except Exception as error:  # noqa: BLE001 - its text could quote report data
            LOG.error("List entry failed for report %s: %s", report_id, type(error).__name__)
            return None

    def build_in_background(self):
        """Start the first build at start-up, so the first visitor does not wait for it."""
        def work():
            try:
                self.refresh()
            except Unavailable:
                pass
            except Exception as error:  # noqa: BLE001 - the list shows its error state
                LOG.error("Report index build failed: %s", type(error).__name__)
                self._error = True
        self._thread = threading.Thread(target=work, name="sakura-reports-index", daemon=True)
        self._thread.start()
        return self._thread

    # Reading -----------------------------------------------------------

    def check_directory(self):
        """The publication directory's checks, as for every report request. Raises Unavailable."""
        try:
            fd = self.store._open_dir()
        except UnsafeDirectory as error:
            LOG.error("Publication directory refused: %s", error)
            self._error = True
            raise Unavailable("publication directory refused") from None
        os.close(fd)

    def snapshot(self, wait=2.0):
        """The current snapshot, refreshed when older than ``refresh_seconds``.

        - The directory is checked first, on every call: an unsafe or missing
          directory raises Unavailable even when a fresh snapshot is cached,
          so an older list is never shown for it.
        - None while the first build is still running after ``wait`` seconds
          (the page shows its loading state and reloads).
        - The request that takes the lock refreshes while holding it (no gap
          between the check and the refresh). Others do not wait: they use the
          previous snapshot, unless the last attempt failed.
        """
        self.check_directory()
        thread = self._thread
        if self._snapshot is None and thread is not None and thread.is_alive():
            thread.join(wait)
            if thread.is_alive():
                return None
        snapshot = self._snapshot
        if snapshot is not None and not self._error and self.clock() - snapshot.built_at < self.refresh_seconds:
            return snapshot
        if self._lock.acquire(blocking=False):
            try:
                return self._refresh_locked()
            finally:
                self._lock.release()
        # Another request is refreshing.
        if self._error:
            raise Unavailable("the last refresh failed; another request is refreshing")
        return self._snapshot


# ------------------------------------------------------------ query

@dataclass(frozen=True)
class Query:
    q: str = ""
    status: str = ""
    severity: str = ""
    kind: str = ""
    order: str = "newest"
    page: int = 1

    @property
    def active(self):
        return sum(1 for v in (self.q, self.status, self.severity, self.kind) if v)

    def params(self, **changes):
        """The query string for a link, without defaults."""
        values = {"q": self.q, "status": self.status, "severity": self.severity, "type": self.kind,
                  "order": "" if self.order == "newest" else self.order, "page": self.page}
        values.update(changes)
        if values["page"] in (1, "1", None):
            values["page"] = ""
        return [(k, str(v)) for k, v in values.items() if v not in ("", None)]


def parse_query(params):
    """A Query from request parameters. Unknown or malformed values fall back to defaults; nothing raises."""
    def one(name):
        values = params.getlist(name) if hasattr(params, "getlist") else [params.get(name)]
        value = values[0] if len(values) == 1 and isinstance(values[0], str) else ""
        return value
    q = "".join(ch if ch.isprintable() else " " for ch in one("q"))
    q = " ".join(q.split())[:MAX_QUERY].strip()
    status = one("status") if one("status") in dict(STATUS_FILTER) else ""
    severity = one("severity") if one("severity") in SEVERITY_FILTER else ""
    kind = one("type") if one("type") in KINDS else ""
    order = one("order") if one("order") in dict(ORDERS) else "newest"
    page = one("page")
    page = int(page) if page.isascii() and page.isdigit() and 0 < len(page) <= 6 else 1
    return Query(q, status, severity, kind, order, max(page, 1))


def select(entries, query):
    """(matching entries in the requested order, total pages, the page shown, the entries on it)."""
    terms = query.q.lower().split()
    rows = [e for e in entries
            if (not query.status or e.status == query.status)
            and (not query.severity or e.highest == query.severity)
            and (not query.kind or e.kind == query.kind)
            and all(t in e.text for t in terms)]
    if query.order == "oldest":
        rows.reverse()
    elif query.order == "severity":
        rows.sort(key=lambda e: SEVERITY_RANK[e.highest])  # stable: newest first within a level
    pages = max(1, -(-len(rows) // PAGE_SIZE))
    page = min(query.page, pages)
    return rows, pages, page, rows[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]


def page_links(page, pages):
    """Page numbers to show, with None for a gap: first, last, and two either side of the current one."""
    shown = sorted({1, pages, *range(max(1, page - 2), min(pages, page + 2) + 1)})
    out, last = [], 0
    for n in shown:
        if n - last > 1:
            out.append(None)
        out.append(n)
        last = n
    return out
