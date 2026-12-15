"""Read-only access to published reports. Nothing else on disk is ever read.

The viewer reads ``<publication_dir>/<report id>.json`` written by
``sakura_report_publish`` and nothing else. The ID is validated before any
path is built, and every request checks the directory and the file again:

- the directory is the one checked at start (same device and inode), reached
  through a path without links, owned by the publishing account and the
  configured group, with no group write and no access for others; its parents
  cannot be changed by anyone but root or the publishing account;
- the viewer account must not own the directory, write to it or run as root;
- the file is opened relative to the directory without following links and
  must be a regular file with one link, owned by the publishing account and
  the configured group, with publication's mode 0640 and at most
  ``MAX_OUTPUT_BYTES``. It must not change while it is read, and the name
  must still point to it afterwards;
- UTF-8 JSON with no duplicate keys and no NaN or Infinity,
  ``publication_version`` and ``report_id`` as written, and a ``withheld``
  record with exactly the keys of publication format 1;
- re-projecting the file with ``sakura_report_publish.project`` (in its
  ``published`` mode, which accepts its own withheld-metrics markers) gives
  the same data and counts no more withheld values than the file declares.

Publication links a complete temporary file to the final name and then
removes the temporary name, so for a moment the file has two links. The
viewer waits for that window to close instead of calling the file invalid.

Retention (stage 11) replaces a removed report by an empty marker
``<report id>.removed``; the viewer answers 410 for it.

Log entries name the report ID and a fixed reason, never file content or
exception text.
"""
import json
import logging
import os
import stat
import time

import sakura_report_publish as publish
from sakura_report_model import REPORT_ID

LOG = logging.getLogger("sakura.reports.web")
LOG.addHandler(logging.NullHandler())

OK, MISSING, REMOVED, INVALID, UNAVAILABLE = "ok", "missing", "removed", "invalid", "unavailable"
REMOVED_SUFFIX = ".removed"
LINK_WAIT_STEPS = 50       # x LINK_WAIT_SECONDS: how long a second link may last
LINK_WAIT_SECONDS = 0.02
READ_ATTEMPTS = 3
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC


class UnsafeDirectory(Exception):
    """The publication directory is unusable; the viewer refuses to start or to serve."""


class _Retry(Exception):
    """The file changed while it was read."""


def valid_id(value):
    return isinstance(value, str) and REPORT_ID.fullmatch(value) is not None


def _reject_constant(name):
    raise ValueError(name)


def _no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _check_parents(path, owner, strict):
    """No parent may be replaceable by anyone but root or the publishing account."""
    parent = os.path.dirname(path)
    while True:
        try:
            info = os.lstat(parent)
        except OSError:
            raise UnsafeDirectory("a parent of publication_dir cannot be checked") from None
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, owner):
            raise UnsafeDirectory("every parent of publication_dir must be owned by root or the publishing account")
        sticky = bool(info.st_mode & stat.S_ISVTX)
        if info.st_mode & 0o022 and not sticky:
            raise UnsafeDirectory("a parent of publication_dir is writable by group or others")
        if strict and not sticky and info.st_uid != 0 and os.access(parent, os.W_OK):
            raise UnsafeDirectory("the viewer account can change a parent of publication_dir")
        if parent == "/":
            return
        parent = os.path.dirname(parent)


def check_directory(path, owner, group, strict=True):
    """Check the publication directory; return its (device, inode). Raises UnsafeDirectory.

    ``owner`` and ``group`` are the numeric IDs of the publishing account and
    the group the viewer reads through. ``strict=False`` exists for tests that
    run as the publishing account; production always uses ``strict=True``.
    """
    path = os.fspath(path)
    if not os.path.isabs(path) or os.path.realpath(path) != path or os.path.normpath(path) != path:
        raise UnsafeDirectory("publication_dir must be a real absolute path without links")
    if strict:
        if os.geteuid() == 0:
            raise UnsafeDirectory("the viewer must not run as root")
        if os.geteuid() == owner:
            raise UnsafeDirectory("the viewer must not run as the publishing account")
        if group != os.getegid() and group not in os.getgroups():
            raise UnsafeDirectory("the viewer account is not in the publication group")
    _check_parents(path, owner, strict)
    try:
        fd = os.open(path, DIR_FLAGS)
    except OSError as error:
        raise UnsafeDirectory(f"publication_dir cannot be opened: {error.strerror}") from None
    try:
        return _check_open_directory(fd, path, owner, group, strict)
    finally:
        os.close(fd)


def _check_open_directory(fd, path, owner, group, strict):
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode):
        raise UnsafeDirectory("publication_dir is not a directory")
    if info.st_uid != owner:
        raise UnsafeDirectory("publication_dir is not owned by the publishing account")
    if info.st_gid != group:
        raise UnsafeDirectory("publication_dir does not belong to the publication group")
    if info.st_mode & 0o027:
        raise UnsafeDirectory("publication_dir must have no group write and no access for others")
    if info.st_mode & 0o050 != 0o050:
        raise UnsafeDirectory("publication_dir must be readable and searchable by the publication group")
    if strict and os.access(path, os.W_OK):
        raise UnsafeDirectory("publication_dir is writable by the viewer account; it needs read access only")
    return info.st_dev, info.st_ino


class ReportStore:
    def __init__(self, directory, owner, group, strict=True):
        self.directory = os.fspath(directory)
        self.owner, self.group, self.strict = owner, group, strict
        self.identity = check_directory(self.directory, owner, group, strict)

    def _open_dir(self):
        """The directory checked at start, checked again. Raises UnsafeDirectory."""
        if os.path.realpath(self.directory) != self.directory:
            raise UnsafeDirectory("publication_dir path changed")
        _check_parents(self.directory, self.owner, self.strict)
        try:
            fd = os.open(self.directory, DIR_FLAGS)
        except OSError:
            raise UnsafeDirectory("publication_dir cannot be opened") from None
        try:
            identity = _check_open_directory(fd, self.directory, self.owner, self.group, self.strict)
            if identity != self.identity:
                raise UnsafeDirectory("publication_dir was replaced")
        except BaseException:
            os.close(fd)
            raise
        return fd

    def get(self, report_id):
        """(state, projection or None)."""
        if not valid_id(report_id):
            return MISSING, None
        try:
            fd = self._open_dir()
        except UnsafeDirectory as error:
            LOG.error("Publication directory refused: %s", error)
            return UNAVAILABLE, None
        try:
            for _ in range(READ_ATTEMPTS):
                try:
                    result = self._read(fd, report_id)
                except _Retry:
                    continue
                if isinstance(result, str):
                    return result, None
                projection = self.validate(report_id, result)
                return (OK, projection) if projection is not None else (INVALID, None)
            LOG.warning("Published report %s refused: changed while read", report_id)
            return INVALID, None
        finally:
            os.close(fd)

    def _refuse(self, report_id, reason):
        LOG.warning("Published report %s refused: %s", report_id, reason)
        return INVALID

    def _read(self, fd, report_id):
        """The file's bytes, or a state. Raises _Retry when the file changed meanwhile."""
        name = report_id + ".json"
        for _ in range(LINK_WAIT_STEPS):
            try:
                handle = os.open(name, FILE_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                return REMOVED if self._removed(fd, report_id) else MISSING
            except OSError:
                return self._refuse(report_id, "link or unreadable")
            with os.fdopen(handle, "rb") as stream:
                before = os.fstat(stream.fileno())
                if not stat.S_ISREG(before.st_mode):
                    return self._refuse(report_id, "not a regular file")
                if before.st_uid != self.owner or before.st_gid != self.group:
                    return self._refuse(report_id, "owner or group")
                if stat.S_IMODE(before.st_mode) != publish.FILE_MODE:
                    return self._refuse(report_id, "mode")
                if before.st_size > publish.MAX_OUTPUT_BYTES:
                    return self._refuse(report_id, "size")
                if before.st_nlink == 2:
                    # Publication's link window: the temporary name goes next.
                    time.sleep(LINK_WAIT_SECONDS)
                    continue
                if before.st_nlink != 1:
                    return self._refuse(report_id, "links")
                data = stream.read(publish.MAX_OUTPUT_BYTES + 1)
                after = os.fstat(stream.fileno())
            if _changed(before, after) or len(data) != before.st_size:
                raise _Retry()
            try:
                entry = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                raise _Retry() from None
            if (entry.st_dev, entry.st_ino) != (before.st_dev, before.st_ino):
                raise _Retry()
            return data
        return self._refuse(report_id, "second link did not go away")

    @staticmethod
    def _removed(fd, report_id):
        try:
            info = os.stat(report_id + REMOVED_SUFFIX, dir_fd=fd, follow_symlinks=False)
        except OSError:
            return False
        return stat.S_ISREG(info.st_mode)

    @staticmethod
    def validate(report_id, data):
        """The projection, or None when the bytes are not exactly what publication writes."""
        try:
            if len(data) > publish.MAX_OUTPUT_BYTES:
                raise ValueError("too large")
            value = json.loads(data.decode("utf-8"), parse_constant=_reject_constant,
                               object_pairs_hook=_no_duplicates)
            if (not isinstance(value, dict) or value.get("publication_version") != publish.FORMAT_VERSION
                    or value.get("report_id") != report_id):
                raise ValueError("envelope")
            withheld = value.get("withheld")
            if (not isinstance(withheld, dict) or set(withheld) != set(publish.WITHHELD_KEYS)
                    or not all(type(v) is int and 0 <= v <= 10**9 for v in withheld.values())):
                raise ValueError("withheld")
            source = {k: v for k, v in value.items() if k not in ("publication_version", "report_id", "withheld")}
            again = publish.project(source, report_id, published=True)
            counted = again.pop("withheld")
            if again != {k: v for k, v in value.items() if k != "withheld"}:
                raise ValueError("not a publication")
            # Every marker in the file was counted when it was written.
            if any(counted[key] > withheld[key] for key in publish.WITHHELD_KEYS):
                raise ValueError("withheld counts")
        except (ValueError, UnicodeDecodeError, RecursionError, publish.Refused, TypeError, KeyError,
                AttributeError):
            LOG.warning("Published report %s failed validation", report_id)
            return None
        return value


def _changed(before, after):
    return ((before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
            != (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns) or after.st_nlink != 1)
