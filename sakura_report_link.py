"""The "View full report" link in report e-mail (issue #41, stage 10).

Off unless ``<base>/report-link.json`` exists (``<base>`` is the controller's
``.sakura-automation`` directory), with mode 600 and exactly this content::

    {"version": 1, "base_url": "https://reports.example.org"}

``base_url`` is the viewer's public HTTPS origin: a host name or address and an
optional port, nothing else. A path, query, fragment, user name or password is
refused, so a link can never carry a token or a credential; the link alone
grants nothing, the viewer asks for sign-in and then returns to the report.

A link is added only when the configuration is valid and the report was
published: ``<report_id>.json`` is in the publication directory. Everything here
fails closed and quietly. A missing viewer, an invalid configuration or a failed
publication means a message without the link, never a message not sent. The
configured address is never logged.
"""
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

import sakura_report_publish as publish
from sakura_report_model import REPORT_ID

CONFIG_NAME = "report-link.json"
MAX_URL = 200
LABEL = "View full report"
LOG = logging.getLogger("sakura.reports.link")
DNS_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


class Invalid(ValueError):
    """The configuration exists but cannot be used. ``code`` names why, never the value."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _read(path):
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise Invalid("unreadable") from None
    with os.fdopen(handle, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 4096):
            raise Invalid("unsafe_file")
        try:
            return json.loads(stream.read(4097).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            raise Invalid("malformed") from None


def _host(host):
    if host.startswith("["):
        if not host.endswith("]"):
            return False
        try:
            return ipaddress.ip_address(host[1:-1]).version == 6
        except ValueError:
            return False
    if len(host) > 253 or host.endswith("."):
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    labels = host.split(".")
    return all(DNS_LABEL.fullmatch(label) for label in labels) and not labels[-1].isdigit()


def normalise(value):
    """The validated origin ``https://host[:port]``, or Invalid."""
    if not isinstance(value, str) or not value or len(value) > MAX_URL:
        raise Invalid("not_a_url")
    if not value.isascii() or any(not c.isprintable() or c.isspace() for c in value):
        raise Invalid("not_a_url")
    if any(c in value for c in "?#@%\\"):
        raise Invalid("not_an_origin")  # no query, fragment, credentials or encoded characters
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 - raises on a malformed port or bracketed host
    except ValueError:
        raise Invalid("bad_host" if "[" in value or "]" in value else "bad_port") from None
    if parts.scheme != "https":
        raise Invalid("not_https")
    if parts.path not in ("", "/") or parts.query or parts.fragment or parts.username or parts.password:
        raise Invalid("not_an_origin")
    netloc = parts.netloc
    host, port = netloc, None
    if netloc.startswith("["):
        end = netloc.find("]")
        host, rest = netloc[:end + 1], netloc[end + 1:]
        if rest:
            if not rest.startswith(":"):
                raise Invalid("not_an_origin")
            port = rest[1:]
    elif ":" in netloc:
        host, port = netloc.rsplit(":", 1)
    if not host or not _host(host):
        raise Invalid("bad_host")
    if port is not None and not (port.isdigit() and len(port) <= 5 and 1 <= int(port) <= 65535):
        raise Invalid("bad_port")
    return "https://" + host.lower() + (":" + str(int(port)) if port is not None and int(port) != 443 else "")


def configured_origin(store):
    """The viewer origin, or None when the integration is off. Raises Invalid when it cannot be used."""
    path = Path(store.base) / CONFIG_NAME
    try:
        os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise Invalid("unreadable") from None
    config = _read(path)
    if not isinstance(config, dict) or set(config) != {"version", "base_url"} or config["version"] != 1:
        raise Invalid("malformed")
    return normalise(config["base_url"])


def report_id_of(report, path=None):
    """The report's ID, or for a report saved before IDs were stored in it, its history file name.

    Publication names a legacy report the same way (sakura_report_publish.publish_file).
    """
    report_id = report.get("report_id") if isinstance(report, dict) else None
    if report_id is None and path is not None and Path(path).suffix == ".json":
        report_id = Path(path).stem
    return report_id if isinstance(report_id, str) and REPORT_ID.fullmatch(report_id) else None


def report_url(store, report, path=None):
    """The link for one report, or None. Never raises; a refusal is logged without the address."""
    try:
        try:
            origin = configured_origin(store)
        except Invalid as exc:
            LOG.warning("Report link left out of e-mail: link configuration refused (%s)", exc.code)
            return None
        if origin is None:
            return None
        report_id = report_id_of(report, path)
        if report_id is None:
            return None  # no ID and no ID-shaped file name: there is no page to link to
        if not publish.is_published(store, report, report_id):
            LOG.info("Report link left out of e-mail: %s is not published", report_id)
            return None
        return origin + "/reports/" + report_id
    except Exception:  # noqa: BLE001 - the link must never stop a message
        return None
