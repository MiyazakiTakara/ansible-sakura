"""Read-only access to published reports. Nothing else on disk is ever read.

The viewer reads ``<publication_dir>/<report id>.json`` written by
``sakura_report_publish`` and nothing else: the ID is validated before any
path is built, files are opened relative to the directory without following
links, and every file is checked again before use:

- a regular file with one link, at most ``MAX_OUTPUT_BYTES``, not writable by
  group or others;
- UTF-8 JSON with no duplicate keys and no NaN or Infinity;
- ``publication_version`` and ``report_id`` as written by publication;
- re-projecting the file with ``sakura_report_publish.project`` gives the same
  data. Publication is idempotent, so any edited, truncated or foreign file
  fails this and is shown as invalid, never rendered.

Retention (stage 11) replaces a removed report by an empty marker
``<report id>.removed``; the viewer answers 410 for it.
"""
import errno
import json
import logging
import os
import stat

import sakura_report_publish as publish
from sakura_report_model import REPORT_ID

LOG = logging.getLogger("sakura.reports.web")
LOG.addHandler(logging.NullHandler())

OK, MISSING, REMOVED, INVALID = "ok", "missing", "removed", "invalid"
REMOVED_SUFFIX = ".removed"


class UnsafeDirectory(Exception):
    """The publication directory is unusable; the viewer refuses to start or to serve."""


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


def check_directory(path, require_read_only=True):
    """The directory must be absolute, real (no link), a directory and not writable by others.

    In production the viewer account may read it but not write it: its group
    has read access only (``publish._open_directory`` enforces the writer side).
    """
    path = os.fspath(path)
    if not os.path.isabs(path) or os.path.realpath(path) != path:
        raise UnsafeDirectory("publication_dir must be a real absolute path without links")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        raise UnsafeDirectory(f"publication_dir cannot be opened: {error.strerror}") from None
    try:
        info = os.fstat(fd)
        if info.st_mode & 0o002:
            raise UnsafeDirectory("publication_dir is writable by others")
        if require_read_only and os.access(path, os.W_OK):
            raise UnsafeDirectory("publication_dir is writable by the viewer account; it needs read access only")
    finally:
        os.close(fd)


class ReportStore:
    def __init__(self, directory, require_read_only=True):
        self.directory = os.fspath(directory)
        check_directory(self.directory, require_read_only)

    def _open_dir(self):
        try:
            return os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            raise UnsafeDirectory("publication_dir cannot be opened") from None

    def get(self, report_id):
        """(state, projection or None). The ID must already be valid."""
        if not valid_id(report_id):
            return MISSING, None
        fd = self._open_dir()
        try:
            try:
                handle = os.open(report_id + ".json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            except FileNotFoundError:
                return (REMOVED if self._removed(fd, report_id) else MISSING), None
            except OSError as error:
                LOG.warning("Published report %s refused: %s", report_id,
                            "link" if error.errno == errno.ELOOP else "unreadable")
                return INVALID, None
            with os.fdopen(handle, "rb") as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o022
                        or info.st_size > publish.MAX_OUTPUT_BYTES):
                    LOG.warning("Published report %s refused: file properties", report_id)
                    return INVALID, None
                data = stream.read(publish.MAX_OUTPUT_BYTES + 1)
        finally:
            os.close(fd)
        projection = self.validate(report_id, data)
        return (OK, projection) if projection is not None else (INVALID, None)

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
            if (not isinstance(withheld, dict) or len(withheld) > 64
                    or not all(isinstance(k, str) and type(v) is int and v >= 0 for k, v in withheld.items())):
                raise ValueError("withheld")
            source = {k: v for k, v in value.items() if k not in ("publication_version", "report_id", "withheld")}
            again = publish.project(source, report_id)
            again.pop("withheld")
            if again != {k: v for k, v in value.items() if k != "withheld"}:
                raise ValueError("not a publication")
        except (ValueError, UnicodeDecodeError, RecursionError, publish.Refused, TypeError, KeyError) as error:
            LOG.warning("Published report %s failed validation: %s", report_id, type(error).__name__)
            return None
        return value
