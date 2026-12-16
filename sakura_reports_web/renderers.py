"""Results by check and Visual summary extras for the report page (issue #41, stage 8).

Registry-driven: every check gets the generic renderer, which shows only the
fields the registry lets publication keep (``view.check_block`` rows). A
dedicated renderer, registered below by playbook name, may replace the generic
table for reports whose meaning is not a set of independent fields (plan,
"Dedicated renderers"). It receives the same allow-listed rows, so it cannot
show more than the generic one. A new registered playbook needs no change here
or in the templates.

Output is plain data for one set of template macros: parts (tables, notes,
host blocks) made of cells. Cell kinds are closed: text, code, tag, tags,
list, gauge, gauges, kv and muted. Every value reaches HTML through Jinja2
autoescaping; nothing here builds markup.
"""
import ipaddress
import re

import sakura_reports_view as view
from sakura_reports_web import charts

QUIET_MIN_HOSTS = view.QUIET_MIN_HOSTS  # fold OK hosts only in tables with more groups than this
QUIET_MIN_FOLD = 6
GENERIC_COLUMNS = 4  # up to this many fields become columns; more go into one key and value list

TAG_CLASS = {"OK": "ok", "WARNING": "warn", "ERROR": "err", "UNKNOWN": "unk", "NA": "na", "NOT_RUN": "notrun",
             "NOT_RECORDED": "na", "NOT_ASSESSED": "na", "NOT_CONFIGURED": "na", "NO_DATA": "na", "FAILED": "err",
             "SKIPPED": "na"}
TAG_ICON = {"ok": "ok", "warn": "warn", "err": "err", "unk": "unk", "na": "info", "notrun": "notrun"}


# ------------------------------------------------------------ cells

def text(value, cls=""):
    return {"t": "text", "v": "" if value is None else str(value), "cls": cls}


def num(value, cls=""):
    return {"t": "text", "v": "" if value is None else str(value), "cls": ("num " + cls).strip()}


def code(value, cls=""):
    return {"t": "code", "v": str(value), "cls": cls}


def muted(value):
    return {"t": "muted", "v": value}


def tag(state, label=None):
    cls = TAG_CLASS.get(state, "unk")
    return {"t": "tag", "cls": cls, "icon": TAG_ICON[cls],
            "v": label or view.STATUS.get(state, "Host failed or unreachable" if state == "FAILED" else "Unknown")}


def tags(items):
    return {"t": "tags", "items": items}


def items(values, flag=False):
    return {"t": "list", "items": [str(v) for v in values or []], "flag": flag}


def stack(*cells, sub=None):
    """A cell with a second, quieter line (``r-sub``)."""
    return {"t": "stack", "parts": [c for c in cells if c], "sub": sub}


def kv(pairs):
    return {"t": "kv", "items": [(k, v if isinstance(v, dict) else text(v)) for k, v in pairs]}


SEVERITY_CLASS = {"critical": "err", "high": "err", "medium": "warn"}


def gauge(value, label, levels=(), sev=None, maximum=100, text_value=None):
    """A value against fixed rule thresholds, drawn in SVG (no inline style, CSP)."""
    if not view._number(value):
        return muted("No data")
    top = maximum if maximum else max(value, 1)
    pct = lambda x: round(max(0.0, min(100.0, x * 100.0 / top)), 1)  # noqa: E731
    fill = pct(value)
    if value > 0 and fill < MIN_MARK:
        fill = MIN_MARK
    cls = SEVERITY_CLASS.get(sev, "")
    flat = [x for x in levels if view._number(x)]
    word = {"err": "above high threshold", "warn": "above warning threshold"}.get(
        cls, "below thresholds" if flat else "no thresholds")
    shown = text_value or view.value_text("percent", value)
    return {"t": "gauge", "pct": fill, "ticks": [pct(x) for x in flat], "cls": cls,
            "v": shown, "label": f"{label}: {shown}, {word}"}


def flagged(cell):
    if cell.get("t") in ("gauge",) and cell.get("cls"):
        return True
    if cell.get("t") == "gauges":
        return any(g["gauge"].get("cls") for g in cell["items"])
    if cell.get("t") == "stack":
        return any(flagged(c) for c in cell["parts"])
    if cell.get("t") == "tags":
        return any(c["cls"] in ("err", "warn", "unk") for c in cell["items"])
    if cell.get("t") == "list":
        return cell["flag"] and bool(cell["items"])
    return "flag" in cell.get("cls", "")


# ------------------------------------------------------------ rows and tables

def measured(row):
    """A row whose operation result can be shown (not NA, not failed, not missing)."""
    return bool(row["values"]) and row["status"] not in (None, "NA") and not row["not_run"]


def status_cell(row):
    if row["execution"] == "failed":
        return tag("ERROR", "Host failed")
    if row["measurement"] == "NOT_ASSESSED":
        return tag("NOT_ASSESSED", "Recorded")
    return tag(row["measurement"] if row["measurement"] in view.STATUS else "UNKNOWN")


LONG_HOST = 16  # longer host labels may wrap in a narrow sticky column; shorter ones never break


def host_cell(row):
    return {"t": "host", "v": row["label"], "id": row["anchor"], "long": len(row["label"]) > LONG_HOST}


def value(row, key):
    v = row["values"].get(key)
    return v["value"] if v else None


def head(*labels, nums=()):
    return [{"v": label, "num": i in nums, "code": False} for i, label in enumerate(labels)]


def table(head_cells, groups, caption=None, ctx=None, fold=True):
    """``groups``: one list of row-cell lists per host, the first row carrying the host cell.

    With more than 12 host groups, groups whose first row is OK, with no finding
    and no flagged cell, fold behind a disclosure (prototype ``foldQuietRows``).
    """
    rows = []
    for group in groups:
        anchor = group["anchor"]
        quiet = (group.get("ok") and anchor not in (ctx or {}).get("finding_anchors", ())
                 and not any(flagged(c) for r in group["rows"] for c in r))
        for i, cells in enumerate(group["rows"]):
            rows.append({"cells": cells, "quiet": quiet, "first": i == 0})
    quiet_groups = sum(1 for r in rows if r["quiet"] and r["first"])
    folded = fold and len(groups) > QUIET_MIN_HOSTS and quiet_groups >= QUIET_MIN_FOLD
    return {"kind": "table", "caption": caption, "head": head_cells,
            "rows": [r for r in rows if not (folded and r["quiet"])],
            "quiet": [r for r in rows if folded and r["quiet"]], "quiet_hosts": quiet_groups if folded else 0}


def group(row, cells_rows):
    if isinstance(row["values"], Seen):
        row["values"].output.append(cells_rows)
    return {"anchor": row["anchor"], "ok": row["measurement"] == "OK" and row["execution"] != "failed",
            "rows": cells_rows}


def note(value, cls="note"):
    return {"kind": "note", "v": value, "cls": cls}


def missing_part(check):
    """Hosts without a usable measurement are listed, never dropped (prototype ``missing``)."""
    rows = [r for r in check["rows"] if not measured(r) and r["status"] != "NA" and not r["records"]]
    if not rows:
        return []
    groups = []
    for r in rows:
        if r["not_run"]:
            state, reason = tag("NOT_RUN"), r["note"] or "The check did not run."
        elif r["unreachable"]:
            state, reason = tag("ERROR", "Unreachable"), "Host did not respond to Ansible."
        elif r["failed"] or r["execution"] == "failed":
            state, reason = tag("ERROR", "Host failed"), "A task failed on this host, so no result was recorded."
        elif r["withheld"]:
            state, reason = tag("UNKNOWN", "Withheld"), "Not valid for the registered contract, so not published."
        elif r["ambiguous"]:
            state, reason = tag("UNKNOWN", "Ambiguous"), "More than one result was recorded, so none is shown."
        else:
            state, reason = tag("UNKNOWN", "No measurement"), "No result was recorded for this host."
        groups.append({"anchor": r["anchor"], "ok": False, "rows": [[host_cell(r), state, text(reason)]]})
    return [{"kind": "subhead", "v": "Hosts without a measurement"},
            {**table(head("Host", "State", "Recorded reason"), groups, fold=False),
             "label": f"Hosts without a measurement: {check['name']}"}]


def na_part(check):
    """Not applicable and skipped hosts in one sentence each. A not-applicable host keeps its
    measurement anchor here, so links from findings and the hosts matrix still land on it."""
    out = []
    na = [{"v": r["label"], "id": r["anchor"]} for r in check["rows"] if r["status"] == "NA" and not measured(r)]
    if na:
        out.append({"lead": "Reported as not applicable on ", "hosts": na})
    by_reason = {}
    for s in check["skipped"]:
        by_reason.setdefault(s["reason"], []).append({"v": s["host"], "id": None})
    for reason, hosts in by_reason.items():
        out.append({"lead": f"Skipped by the profile, {reason[0].lower() + reason[1:]}: ", "hosts": hosts})
    return [{"kind": "hostlist", "items": out}] if out else []


def tail(check):
    return na_part(check) + missing_part(check)


# ------------------------------------------------------------ generic renderer

def generic(check, ctx):
    rows = [r for r in check["rows"] if measured(r)]
    fields = {}
    for r in rows:
        for key, v in r["values"].items():
            fields.setdefault(key, v)
    registered = [k for k, _ in getattr(view.registry.CHECKS.get(check["file"]), "fields", ()) or ()]
    order = sorted(fields, key=lambda k: (registered.index(k) if k in registered else len(registered), k))
    parts = []
    if order and len(order) <= GENERIC_COLUMNS:
        hd = head("Host", "Status", *[fields[k]["label"] for k in order],
                  nums=tuple(i + 2 for i, k in enumerate(order) if fields[k].get("kind") in view.NUMERIC))
        groups = [group(r, [[host_cell(r), status_cell(r)] + [field_cell(r, k) for k in order]]) for r in rows]
        parts.append(table(hd, groups, ctx=ctx))
    elif order:
        groups = [group(r, [[host_cell(r), status_cell(r), kv([(r["values"][k]["label"], field_cell(r, k))
                                                                for k in order if k in r["values"]])]])
                  for r in rows]
        parts.append(table(head("Host", "Status", "Recorded values"), groups, ctx=ctx))
    if not check["registered"]:
        parts.insert(0, note("This check is not registered for display. Only its execution state, hosts and counts "
                             "are shown."))
    return parts + tail(check)


def field_cell(row, key):
    v = row["values"].get(key)
    if v is None:
        return muted("Not recorded")
    if isinstance(v["value"], list):
        return items(v["value"])
    cls = {"err": "flag", "warn": "flag-warn"}.get(SEVERITY_CLASS.get(v.get("severity")), "")
    if v.get("kind") in view.NUMERIC:
        return num(v["text"], cls)
    if v.get("unit") in ("mono", "path", "endpoint") or v.get("kind") in ("ip", "version", "ports"):
        return code(v["text"], cls)
    return text(v["text"], cls)


# ------------------------------------------------------------ dedicated renderers

DEDICATED = {}


def dedicated(*files):
    def register(fn):
        for f in files:
            DEDICATED[f] = fn
        return fn
    return register


def gauge_of(row, key, label):
    v = row["values"].get(key)
    if not v:
        return muted("No data")
    return gauge(v["value"], label, v["levels"], v["severity"], text_value=v["text"])


def matching(row, prefix):
    return sorted(k for k in row["values"] if k.startswith(prefix))


def thresholds_caption(ctx, *pairs):
    if not ctx["assessed"]:
        return "Thresholds are not shown: this report has no assessment."
    marks = []
    for label, levels in pairs:
        if levels:
            marks.append(f"{label} " + " and ".join(view.value_text("percent", x) for x in levels[:2]))
    return ("Vertical marks show the rule thresholds: " + "; ".join(marks) + "." if marks
            else "No rule thresholds apply to these values.")


def swap_state(row):
    """("none" | "missing" | "used", used, total). No recorded total is not "no swap": only a total of
    zero says that the host has no swap space."""
    used, total = row["values"].get("Swap used MiB"), row["values"].get("Swap total MiB")
    if total is None or not view._number(total["value"]):
        return "missing", used, total
    if total["value"] == 0:
        return "none", used, total
    if used is None or not view._number(used["value"]):
        return "missing", used, total
    return "used", used, total


def swap_cell(row):
    state, used, total = swap_state(row)
    if state == "none":
        mark(row, *[k for k in ("Swap used MiB", "Swap total MiB") if k in row["values"]])
        return num("No swap configured", "nowrap")
    if state == "missing":
        return stack(muted("Not recorded"), sub=f"Total {total['text']}" if total else None)
    return num(f"{used['text']} of {total['text']}", "nowrap")


@dedicated("diagnostyka-rozszerzona.yml")
def extended_diagnostics(check, ctx):
    rows = [r for r in check["rows"] if measured(r)]
    groups = []
    levels = {}
    for r in rows:
        disks = matching(r, "Disk percent ")
        inodes = matching(r, "Inode percent ")
        for k in ("Memory used percent",) + tuple(disks[:1]) + tuple(inodes[:1]):
            if k in r["values"]:
                levels.setdefault(k.split(" ")[0], r["values"][k]["levels"])
        total = r["values"].get("Memory total MiB")
        groups.append(group(r, [[
            host_cell(r), status_cell(r),
            num(r["values"]["CPU busy percent"]["text"] if "CPU busy percent" in r["values"] else "No data"),
            stack(gauge_of(r, "Memory used percent", "Memory used"),
                  sub=f"of {total['text']}" if total else None),
            swap_cell(r),
            {"t": "gauges", "items": [{"name": k[len("Disk percent "):], "gauge": gauge_of(r, k, "Disk " + k[13:])}
                                      for k in disks]} if disks else muted("No data"),
            {"t": "gauges", "items": [{"name": k[len("Inode percent "):], "gauge": gauge_of(r, k, "Inodes " + k[14:])}
                                      for k in inodes]} if inodes else muted("No data"),
            text(r["values"]["Uptime seconds"]["text"] if "Uptime seconds" in r["values"] else "No data", "nowrap"),
        ]]))
    caption = thresholds_caption(ctx, ("memory", levels.get("Memory")), ("disk", levels.get("Disk")),
                                 ("inodes", levels.get("Inode")))
    if ctx["assessed"]:
        caption += " A single CPU reading is not assessed."
    parts = [table(head("Host", "Status", "CPU busy", "Memory used", "Swap used", "Disk usage by mount",
                        "Inode use by mount", "Uptime", nums=(2, 4)), groups, caption, ctx)] if groups else []
    return parts + tail(check)


@dedicated("diagnostyka.yml")
def base_diagnostics(check, ctx):
    rows = [r for r in check["rows"] if "health" in r["records"]]
    groups = []
    for r in rows:
        h = r["records"]["health"]
        services = []
        for s in r["records"].get("services", []):
            name, _, state = s.partition(": ")
            services.append(tag("OK" if state == "active" else "ERROR", f"{name}: {state}"))
        groups.append(group(r, [[host_cell(r), status_cell(r),
                                 gauge(h["root"], "Root filesystem", h["levels"], h["severity"]),
                                 tags(services) if services else muted("Not recorded")]]))
    caption = ("Base diagnostics record root filesystem use and three base services. The playbook does not report "
               "its own status, so measurements show as Not recorded." if ctx["assessed"]
               else "Recorded root filesystem use and base service states.")
    return ([table(head("Host", "Status", "Root filesystem", "Base services"), groups, caption, ctx)] if groups
            else []) + missing_part(check)


@dedicated("systemd-audyt.yml")
def systemd(check, ctx):
    groups = []
    for r in (r for r in check["rows"] if measured(r)):
        units = [k for k in r["values"] if k.startswith("Service ")]
        groups.append(group(r, [[host_cell(r), status_cell(r), items(value(r, "Failed services"), flag=True),
                                 num(r["values"].get("Expected timers configured", {}).get("text", "")),
                                 tags([tag("OK" if value(r, k) == "active" else "ERROR", f"{k[8:]}: {value(r, k)}")
                                       for k in sorted(units)]) if units else muted("None configured")]]))
    return ([table(head("Host", "Status", "Failed units", "Timers configured", "Watched units", nums=(3,)), groups,
                   ctx=ctx)] if groups else []) + tail(check)


def path_states(check, ctx, good, caption=None, label="Path"):
    groups = []
    for r in (r for r in check["rows"] if measured(r)):
        keys = sorted(k for k in r["values"] if k.startswith("/"))
        cells = []
        for i, k in enumerate(keys):
            state = value(r, k)
            cells.append([host_cell(r) if i == 0 else text(""), status_cell(r) if i == 0 else text(""), code(k),
                          text(state, "" if state == good else "flag")])
        if cells:
            groups.append(group(r, cells))
    return ([table(head("Host", "Status", label, "State"), groups, caption, ctx)] if groups else []) + tail(check)


@dedicated("mount-audyt.yml")
def mounts(check, ctx):
    return path_states(check, ctx, "Accessible", label="Mount point")


@dedicated("konfiguracja-integralnosc.yml")
def integrity(check, ctx):
    return path_states(check, ctx, "Unchanged", "Files compared with their approved checksums. A change is not "
                       "necessarily unauthorised; confirm it against the change record.", "File")


SSH_KEYS = ("permitrootlogin", "passwordauthentication", "pubkeyauthentication", "kbdinteractiveauthentication",
            "permitemptypasswords", "x11forwarding")
SSH_RISK = {"permitrootlogin": "yes", "passwordauthentication": "yes", "permitemptypasswords": "yes",
            "x11forwarding": "yes"}


@dedicated("ssh-audyt.yml")
def ssh(check, ctx):
    rows = [r for r in check["rows"] if measured(r)]
    groups = []
    for r in rows:
        cells = [host_cell(r), status_cell(r)]
        for k in SSH_KEYS:
            v = value(r, k)
            risky = v is not None and SSH_RISK.get(k) == v
            cells.append(code(v if v is not None else "Not recorded",
                              ("flag-warn" if k == "x11forwarding" else "flag") if risky else ""))
        groups.append(group(r, [cells]))
    scope = sorted({value(r, "Scope") for r in rows if value(r, "Scope")})
    for r in rows:
        if value(r, "Scope"):
            mark(r, "Scope")  # named once, in the table caption
    caption = "Effective sshd settings. Highlighted values are the ones the rules flag." + (
        " Scope: " + ", ".join(scope) + "." if scope else "")
    hd = head("Host", "Status") + [{"v": k, "num": False, "code": True}
                                                                        for k in SSH_KEYS]
    return ([table(hd, groups, caption, ctx)] if groups else []) + tail(check)


EXPOSURE = {"any": "All interfaces", "address": "Specific address", "loopback": "Loopback only",
            "unknown": "Not classified"}


def exposure(address):
    """Where a socket listens: "any" (every interface), "loopback", "address" (one specific address)
    or "unknown" (not an address this can read). From the bind address alone, as ss reports it."""
    text_ = (address or "").strip()
    if text_.startswith("[") and text_.endswith("]"):
        text_ = text_[1:-1]
    text_ = text_.split("%", 1)[0]  # a zone or interface suffix (fe80::1%eth0, 127.0.0.53%lo)
    if text_ in ("*", "0.0.0.0", "::", ""):
        return "any" if text_ else "unknown"
    if text_.lower() == "localhost":
        return "loopback"
    try:
        ip = ipaddress.ip_address(text_)
    except ValueError:
        return "unknown"
    mapped = getattr(ip, "ipv4_mapped", None)
    ip = mapped or ip
    if ip.is_unspecified:
        return "any"
    return "loopback" if ip.is_loopback else "address"


def listener(entry):
    proto, _, rest = entry.partition(" ")
    endpoint, _, process = rest.partition(" ")
    address, _, port = endpoint.rpartition(":")
    return proto, address or endpoint, port, process


@dedicated("porty-audyt.yml")
def ports(check, ctx):
    groups = []
    for r in (r for r in check["rows"] if measured(r)):
        cells = []
        if "Listeners" in r["values"]:
            mark(r, "Listeners")  # each entry is split into protocol, address, port and process
        for i, entry in enumerate(value(r, "Listeners") or []):
            proto, address, port, process = listener(entry)
            cells.append([host_cell(r) if i == 0 else text(""),
                          num(r["values"]["Listening sockets"]["text"] if i == 0 and "Listening sockets" in r["values"]
                              else ""),
                          text(proto), code(address), num(port),
                          text(EXPOSURE[exposure(address)], "flag-warn" if exposure(address) == "unknown" else ""),
                          code(process or "Unknown")])
        if not cells:
            cells = [[host_cell(r), num(r["values"].get("Listening sockets", {}).get("text", "")), muted("None"),
                      text(""), text(""), text(""), text("")]]
        groups.append(group(r, cells))
    return ([table(head("Host", "Sockets", "Protocol", "Address", "Port", "Exposure", "Process", nums=(1, 4)), groups,
                   "Listening sockets as reported by ss. The rules do not judge which ports are expected; review "
                   "against the intended service list.", ctx)] if groups else []) + tail(check)


def packages(row):
    found = [f"{who} {value(row, key)}" for key, who in (("Agent package", "agent"), ("Manager package", "manager"))
             if value(row, key) is not None]
    return "Packages: " + ", ".join(found) if found else None


@dedicated("wazuh-agent-audyt.yml")
def wazuh_agent(check, ctx):
    groups = []
    for r in (r for r in check["rows"] if measured(r)):
        units = sorted(k for k in r["values"] if k.startswith("Service "))
        conn = value(r, "Manager connection")
        groups.append(group(r, [[host_cell(r), status_cell(r), text(value(r, "Role") or ""),
                                 stack(code(value(r, "Agent version") or value(r, "Manager version") or "Not recorded"),
                                       sub=packages(r)),
                                 text(conn or value(r, "Agent audit") or "Not recorded",
                                      "flag" if conn in ("disconnected", "pending") else ""),
                                 tags([tag("OK" if value(r, k) == "active" else "ERROR", f"{k[8:]}: {value(r, k)}")
                                       for k in units]) if units else muted("Not recorded")]]))
    return ([table(head("Host", "Status", "Role", "Version", "Manager connection", "Service"), groups, ctx=ctx)]
            if groups else []) + tail(check)


DAYS = " days remaining"


@dedicated("certyfikaty-audyt.yml")
def certificates(check, ctx):
    groups = []
    levels = None
    for r in (r for r in check["rows"] if measured(r)):
        endpoints = sorted(k for k in r["values"] if not k.endswith(DAYS) and not k.startswith("Service "))
        cells = []
        for i, k in enumerate(endpoints):
            days = r["values"].get(k + DAYS)
            if days and days["levels"]:
                levels = days["levels"]
            if days is None or not view._number(days["value"]):
                shown, cls = text("Not available", "num flag"), "flag"
            else:
                cls = {"err": "flag", "warn": "flag-warn"}.get(SEVERITY_CLASS.get(days["severity"]), "")
                if days["value"] < 0:
                    cls = "flag"
                shown = num(f"Expired {-days['value']} d ago" if days["value"] < 0 else days["text"], cls)
                if days["value"] < 0:
                    mark(r, k + DAYS)
            cells.append([host_cell(r) if i == 0 else text(""), status_cell(r) if i == 0 else text(""), code(k),
                          shown, text(value(r, k), "flag" if days is None or not view._number(days["value"]) else "")])
        if cells:
            groups.append(group(r, cells))
    if not ctx["assessed"]:
        caption = "No thresholds shown: this report has no assessment."
    elif levels:
        caption = (f"Rule thresholds: {levels[0]} days (medium) and {levels[1]} days (high); an expired certificate "
                   "is critical." if len(levels) > 1 else f"Rule threshold: {levels[0]} days.")
    else:
        caption = None
    return ([table(head("Host", "Status", "Endpoint", "Days remaining", "Probe result", nums=(3,)), groups, caption,
                   ctx)] if groups else []) + tail(check)


HEARTBEAT = re.compile(r"^(.+) heartbeat age seconds$")


def service_tags(row):
    keys = sorted(k for k in row["values"] if k.startswith("Service ") and k != "Service checks")
    source = value(row, "Service checks")
    if not keys:
        return muted(source or "None")
    return stack(tags([tag("OK" if value(row, k) == "active" else "UNKNOWN" if value(row, k) == "unknown" else "ERROR",
                           f"{k[8:]}: {value(row, k)}") for k in keys]), sub=source)


@dedicated(*[a + "-diagnostyka.yml" for a in ("nginx", "apache", "mysql", "postgresql", "wazuh", "moodle", "keycloak",
                                               "librenms", "glpi", "stalwart", "semaphore", "php")], "cron-audyt.yml")
def application(check, ctx):
    groups = []
    for r in (r for r in check["rows"] if measured(r)):
        hb = next((k for k in r["values"] if HEARTBEAT.match(k)), None)
        limit_key = hb.replace("age seconds", "maximum age seconds") if hb else None
        known = {"HTTP status", "HTTP check", "Service checks", hb, limit_key} | {
            k for k in r["values"] if k.startswith("Service ")}
        rest = sorted((k for k in r["values"] if k not in known), key=lambda k: r["values"][k]["label"].lower())
        http = r["values"].get("HTTP status")
        if hb and view._number(value(r, hb)) and view._number(value(r, limit_key)):
            age, limit = value(r, hb), value(r, limit_key)
            beat = stack(gauge(age, hb, [limit], "high" if age > limit else None, maximum=max(age, limit) * 1.15,
                               text_value=r["values"][hb]["text"]), sub="Limit " + r["values"][limit_key]["text"])
        else:
            beat = muted("Not recorded")
        groups.append(group(r, [[
            host_cell(r), status_cell(r),
            stack(num(http["text"]) if http else muted("Not recorded"),
                  sub=value(r, "HTTP check") if "HTTP check" in r["values"] else None),
            service_tags(r), beat,
            kv([(r["values"][k]["label"], field_cell(r, k)) for k in rest]) if rest else text(""),
        ]]))
    return ([table(head("Host", "Status", "HTTP", "Services", "Heartbeat", "Other results", nums=(2,)), groups,
                   ctx=ctx)] if groups else []) + tail(check)


@dedicated("docker-diagnostyka.yml")
def docker(check, ctx):
    parts = []
    for r in (r for r in check["rows"] if measured(r)):
        if "Container states" in r["values"]:
            mark(r, "Container states")  # each entry is split into name, state and health
        bad = set(value(r, "Unhealthy or dead containers") or []) | set(value(r, "Expected containers not running")
                                                                         or [])
        rows = []
        for entry in value(r, "Container states") or []:
            name, state, health = (entry.split(" ") + ["", "", ""])[:3]
            rows.append({"anchor": "", "ok": False, "rows": [[
                code(name), text(state, "flag" if state != "running" and name in bad else ""),
                text("No health check" if health == "none" else health, "flag" if name in bad else "")]]})
        missing = value(r, "Expected containers missing") or []
        block = [table(head("Container", "State", "Health"), rows, fold=False)] if rows else [
            note("No containers recorded.", "na-list")]
        if missing:
            block.append(note("Expected but missing: " + ", ".join(missing) + ".", "flag"))
        facts = [(label, text(value(r, key), "" if value(r, key) in ok else "flag"))
                 for key, label, ok in (("Service docker", "Docker service", ("active",)),
                                        ("Containers", "Container query", ("Local Docker query OK",)),
                                        ("Expected containers", "Expected containers", ()))
                 if value(r, key) is not None]
        if facts:
            block.append({"kind": "kv", "items": [(k, {**v, "cls": ""} if k == "Expected containers" else v)
                                                  for k, v in facts]})
        running, total = value(r, "Running count"), value(r, "Container count")
        parts.append(host_block(r, {"kind": "host", "title": r["label"], "id": r["anchor"], "tag": status_cell(r),
                                    "sub": f"{running} of {total} running" if running is not None and total is not None
                                    else "", "parts": block}))
    return parts + tail(check)


@dedicated("backup-weryfikacja.yml")
def backup(check, ctx):
    groups = []
    for r in (r for r in check["rows"] if measured(r)):
        sha = value(r, "SHA256 verification")
        groups.append(group(r, [[host_cell(r), status_cell(r),
                                 stack(code(value(r, "Archive") or "Not recorded"), sub=value(r, "Result")),
                                 num(r["values"]["Archive bytes"]["text"] if "Archive bytes" in r["values"]
                                     else "Not recorded", "nowrap"),
                                 text(sha or "Not recorded", "" if sha == "OK" else "flag"),
                                 text(value(r, "Archive structure") or "Not recorded"),
                                 text(value(r, "Restore test") or "Not recorded"),
                                 text(value(r, "Mode") or "Not recorded")]]))
    return ([table(head("Host", "Status", "Archive", "Size", "SHA256", "Structure", "Restore test", "Mode",
                        nums=(3,)),
                   groups, "Checksum and structure checks confirm the archive is intact; they do not prove it can be "
                           "restored.", ctx)] if groups else []) + tail(check)


def count(value_, cls=""):
    return num("Not recorded" if value_ is None else value_, cls)


@dedicated("aktualizacje-audyt-szczegolowy.yml")
def updates_audit(check, ctx):
    groups = []
    for r in (r for r in check["rows"] if "audit" in r["records"]):
        a = r["records"]["audit"]
        groups.append(group(r, [[host_cell(r), status_cell(r), count(a["kandydaci"]),
                                 count(a["ubuntu_security"], "flag" if a["ubuntu_security"] else ""),
                                 count(a["symulacja_upgrade"]), count(a["symulacja_nieaktualizowane"]),
                                 count(a["held_candidates"]),
                                 text("Yes", "flag-warn") if a["restart"] else text("No")]]))
    return ([table(head("Host", "Status", "Candidates", "Ubuntu security", "Simulated upgrade", "Not upgraded", "Held",
                        "Reboot required", nums=(2, 3, 4, 5, 6)), groups,
                   "Security and held are subsets of all candidates and can overlap, so they are not added together. "
                   "Nothing was installed.", ctx)] if groups else []) + na_part(check) + missing_part(check)


def yes_no(v, yes="Yes", cls=""):
    return muted("Not recorded") if v is None else text(yes, cls) if v else text("No")


def unit_list(v):
    return muted("Not recorded") if v is None else items(v) if v else text("None")


@dedicated("aktualizacje-pakiety.yml", "aktualizacje-instalacja.yml", "aktualizacje-security-kontrolowane.yml",
           "restart-kontrolowany.yml")
def maintenance(check, ctx):
    parts = []
    for r in (r for r in check["rows"] if r["records"].get("package_delta") or r["records"].get("maintenance")):
        d, mt = r["records"].get("package_delta"), r["records"].get("maintenance")
        block = []
        if d:
            planned = {p.get("name"): p for p in d["planned"] or []}
            rows = []
            for p in d["actual"] or []:
                plan = planned.get(p.get("name"))
                rows.append({"anchor": "", "ok": False, "rows": [[
                    code(p.get("name")), code(p.get("old") if p.get("old") is not None else "not installed"),
                    code(p.get("new") if p.get("new") is not None else "removed"),
                    muted("No plan recorded") if d["planned"] is None else text("As planned")
                    if plan and plan.get("new") == p.get("new") else text("Not in plan", "flag")]]})
            block.append(table(head("Package", "Before", "After", "Planned"), rows,
                               view.plural(len(d["actual"] or []), "package") + " changed.", fold=False) if rows
                         else note("No package changes recorded.", "na-list"))
        if mt:
            pairs = [("Reboot required", text("Yes, not performed automatically", "flag-warn")
                      if mt["reboot_required"] else text("No"))]
            if mt["rebooted"] is not None:
                pairs.append(("Rebooted", text(f"Yes, {mt['reboot_seconds']} s" if mt["rebooted"] and
                                               mt["reboot_seconds"] is not None else "Yes" if mt["rebooted"] else "No")))
            pairs += [("Services checked", unit_list(mt["services_checked"])),
                      ("Failed units before", unit_list(mt["failed_before"])),
                      ("Failed units after", unit_list(mt["failed_after"]))]
            block.append({"kind": "kv", "items": kv(pairs)["items"]})
        mode = (mt or d or {}).get("preview")
        parts.append(host_block(r, {"kind": "host", "title": r["label"], "id": r["anchor"], "tag": status_cell(r),
                                    "sub": "Preview only, nothing changed" if mode else "Changes applied"
                                    if mode is False else "", "parts": block}))
    return parts + missing_part(check)


class Seen(dict):
    """Row values that record what a dedicated renderer puts on the page for the host.

    ``output`` collects the cells and blocks rendered for the host (``group``
    and ``host_block`` add them). ``shown_as`` names values a renderer shows
    in another form (a parsed listener, an expiry in words). Reading a value
    is not showing it: ``displayed`` checks the rendered text.
    """

    def __init__(self, values):
        super().__init__(values)
        self.output = []
        self.shown_as = set()

    def shown(self, *keys):
        self.shown_as.update(keys)


SKIP_KEYS = frozenset(("t", "cls", "icon", "href", "id", "kind", "anchor", "pct", "ticks", "num", "code"))


def rendered_text(obj, out=None):
    """Every visible string in rendered cells, parts and blocks (not classes, icons or links)."""
    out = [] if out is None else out
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k not in SKIP_KEYS:
                rendered_text(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            rendered_text(v, out)
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        out.append(str(obj))
    return out


def _appears(needle, haystack):
    """``needle`` as a whole: "0" is not found in "10 GiB", "active" is found in "nginx: active"."""
    needle = str(needle).strip()
    if not needle:
        return True
    return re.search(r"(?<![\w.])" + re.escape(needle) + r"(?![\w.])", haystack) is not None


def displayed(values, key):
    """True when the value of ``key`` is visible in the host's rendered output (or shown in another form)."""
    if key in values.shown_as:
        return True
    v = dict.__getitem__(values, key)
    blob = "\n".join(rendered_text(values.output))
    if isinstance(v["value"], list):
        return all(_appears(x, blob) for x in v["value"])
    return _appears(v["text"], blob) or _appears(v["value"], blob)


def mark(row, *keys):
    """The renderer shows these values in another form (see ``Seen.shown``)."""
    if isinstance(row["values"], Seen):
        row["values"].shown(*keys)


def host_block(row, block):
    """A per-host block (``kind: host``); its content counts as shown for the host."""
    if isinstance(row["values"], Seen):
        row["values"].output.append(block)
    return block


def leftovers(rows, name):
    """Registered values a dedicated renderer did not put on the page: listed per host, labelled from the
    registry, so a value is never dropped because a renderer only read it or does not know it."""
    groups = []
    for r in rows:
        rest = [k for k in r["values"] if not displayed(r["values"], k)]
        if rest:
            groups.append(group(r, [[{**host_cell(r), "id": None}, kv([(dict.__getitem__(r["values"], k)["label"],
                                                         field_cell({"values": dict(r["values"])}, k))
                                                        for k in rest])]]))
    if not groups:
        return []
    return [table(head("Host", "Other recorded values"), groups, f"Other values recorded for {name}.")]


def render_check(check, ctx):
    renderer = DEDICATED.get(check["file"])
    if renderer is None:
        return withheld_note(check, generic(check, ctx))
    tracked = {**check, "rows": [{**r, "values": Seen(r["values"])} for r in check["rows"]]}
    parts = renderer(tracked, ctx)
    extra = leftovers([r for r in tracked["rows"] if measured(r)], check["name"])
    if extra:
        at = next((i for i, p in enumerate(parts) if p.get("v") == "Hosts without a measurement"), len(parts))
        parts[at:at] = extra
    return withheld_note(check, parts)


def withheld_note(check, parts):
    withheld = sum(check["withheld"].values()) if check["withheld"] else 0
    if withheld:
        parts.insert(0, note(view.plural(withheld, "measurement") + " withheld: not valid for the registered "
                             "contract. No keys or values are shown.", "note"))
    return parts


# ------------------------------------------------------------ Visual summary extras

def all_rows(model, files):
    return [(c, r) for section in model["results"] for c in section["checks"] if c["file"] in files
            for r in c["rows"]]


def link(label, anchor):
    return {"t": "link", "v": label, "href": "#" + anchor} if anchor else text(label)


def figure(title, sub, head_cells, rows, note_=None, visual=None, chart=None):
    return {"type": "table", "title": title, "sub": sub, "head": head_cells, "rows": rows, "note": note_,
            "visual": visual, "chart": charts.safe(chart)}


def stacked_visual(items, legend):
    """``items``: (label, anchor, [(css class, count)]); ``legend``: [(css class, name)]. Same scale for all rows."""
    totals = [sum(n for _, n in parts if view._number(n)) for _, _, parts in items]
    top = max(totals or [0]) or 1
    rows = []
    for (label, anchor, parts), total in zip(items, totals):
        rows.append({"label": label, "goto": anchor, "segs": segments(parts, 100.0 * total / top),
                     "text": str(total)})
    return {"kind": "stacked", "rows": rows, "legend": [{"cls": c, "name": n} for c, n in legend]}


def _levels_of(rows, pick):
    """The stored threshold levels of the first value that has them (one policy per field and report)."""
    for _, r in rows:
        for v in pick(r):
            if v and v.get("levels"):
                return [x for x in v["levels"] if view._number(x)]
    return []


def _refs(levels):
    return [{"value": v, "short": view.value_text("percent", v),
             "label": f"{charts.LEVEL_NAME.get(i, 'Level')} {view.value_text('percent', v)}"}
            for i, v in enumerate(levels[:2])]


def resources_extra(model):
    rows = [(c, r) for c, r in all_rows(model, {"diagnostyka-rozszerzona.yml"}) if measured(r)]
    if not rows:
        return None
    util, scatter = [], []
    cells, points, hosts = [], [], []
    for y, (_, r) in enumerate(rows):
        disks = [(k[13:], r["values"][k]) for k in matching(r, "Disk percent ")]
        inodes = [(k[14:], r["values"][k]) for k in matching(r, "Inode percent ")]
        top = max(disks, key=lambda d: d[1]["value"], default=None)
        top_inode = max(inodes, key=lambda d: d[1]["value"], default=None)
        state, used, total = swap_state(r)
        swap = {"none": "No swap configured", "missing": "Not recorded"}.get(state) or view.value_text(
            "percent", 100.0 * used["value"] / total["value"])
        mem = r["values"].get("Memory used percent")
        util.append([link(r["label"], r["anchor"]),
                     num(r["values"]["CPU busy percent"]["text"] if "CPU busy percent" in r["values"] else "No data"),
                     num(mem["text"] if mem else "No data"), num(swap),
                     num(f"{top[1]['text']} {top[0]}" if top else "No data"),
                     num(f"{top_inode[1]['text']} {top_inode[0]}" if top_inode else "No data")])
        cpu = r["values"].get("CPU busy percent")
        hosts.append((r["label"], r["host"], r["anchor"]))
        swap_value = 100.0 * used["value"] / total["value"] if state == "used" else None
        for x, (v, t) in enumerate((
                (cpu["value"] if cpu else None, cpu["text"] if cpu else "No data"),
                (mem["value"] if mem else None, mem["text"] if mem else "No data"),
                (swap_value, swap),
                (top[1]["value"] if top else None, f"{top[1]['text']} {top[0]}" if top else "No data"),
                (top_inode[1]["value"] if top_inode else None,
                 f"{top_inode[1]['text']} {top_inode[0]}" if top_inode else "No data"))):
            cells.append((x, y, v, t, None))
        if top and mem:
            scatter.append([link(r["label"], r["anchor"]), num(mem["text"]), num(top[1]["text"]), code(top[0])])
            points.append({"name": r["label"], "host": r["host"], "goto": r["anchor"], "x": mem["value"],
                           "y": top[1]["value"], "xtext": mem["text"], "ytext": f"{top[1]['text']} {top[0]}"})
    figs = [figure("How loaded is each host?", "Recorded utilisation per host. Highest disk and inode values are the "
                   "fullest mount on the host. A single CPU reading is not assessed.",
                   head("Host", "CPU busy", "Memory", "Swap", "Highest disk", "Highest inode", nums=(1, 2, 3, 4, 5)),
                   util, chart=charts.heatmap("How loaded is each host?", ["CPU busy", "Memory", "Swap",
                                                                           "Highest disk", "Highest inode"],
                                              hosts, cells, [h for _, h, _ in hosts]))]
    if scatter:
        levels = {"memory": _levels_of(rows, lambda r: [r["values"].get("Memory used percent")]),
                  "disk": _levels_of(rows, lambda r: [r["values"][k] for k in matching(r, "Disk percent ")])}
        figs.append(figure("Which hosts stand out on memory and disk?", "Memory used against the fullest mount of "
                           "each host.", head("Host", "Memory used", "Fullest disk", "Mount", nums=(1, 2)), scatter,
                           chart=charts.scatter("Which hosts stand out on memory and disk?", points,
                                                {"name": "Memory used", "refs": _refs(levels["memory"]), "max": 100},
                                                {"name": "Fullest disk", "refs": _refs(levels["disk"]), "max": 100})))
    return {"id": "resources", "figures": figs, "tiles": []}


def security_extra(model):
    rows = [(c, r) for c, r in all_rows(model, {"porty-audyt.yml"}) if measured(r) and value(r, "Listeners")]
    if not rows:
        return None
    out, bars, per_host = [], [], []
    kinds = [("any", "c0"), ("address", "c1"), ("loopback", "c2"), ("unknown", "c3")]
    for _, r in rows:
        found = [exposure(listener(e)[1]) for e in value(r, "Listeners")]
        counts = {k: found.count(k) for k, _ in kinds}
        per_host.append([counts[k] for k, _ in kinds])
        out.append([link(r["label"], r["anchor"])] + [num(counts[k]) for k, _ in kinds] + [num(len(found))])
        bars.append((r["label"], r["anchor"], [(cls, counts[k]) for k, cls in kinds]))
    shown = [(k, cls) for k, cls in kinds if k != "unknown" or any(row[4]["v"] != "0" for row in out)]
    keep = [i for i, (k, _) in enumerate(kinds) if (k, dict(kinds)[k]) in shown]
    out = [[row[0]] + [row[1 + i] for i in keep] + [row[-1]] for row in out]
    return {"id": "security", "tiles": [], "figures": [figure(
        "Where do the hosts listen?", "Listening sockets by bind address: every interface, one specific address, "
        "or loopback only. Each socket is counted once. The rules do not judge which ports are expected.",
        head("Host", *[EXPOSURE[k] for k, _ in shown], "Total", nums=tuple(range(1, len(shown) + 2))), out,
        visual=stacked_visual(bars, [(cls, EXPOSURE[k]) for k, cls in shown]),
        chart=charts.stacked_rows("Where do the hosts listen?", [
            (r["label"], r["host"], r["anchor"], [c for kind, c in zip(kinds, counts_) if kind in shown])
            for (_, r), counts_ in zip(rows, per_host)], [(EXPOSURE[k], cls) for k, cls in shown], what="sockets"))]}


def updates_extra(model):
    rows = [r for _, r in all_rows(model, {"aktualizacje-audyt-szczegolowy.yml"}) if "audit" in r["records"]]
    if not rows:
        return None
    a = lambda r: r["records"]["audit"]  # noqa: E731
    split = [[link(r["label"], r["anchor"]), num(a(r)["ubuntu_security"]),
              num(a(r)["kandydaci"] - a(r)["ubuntu_security"]), num(a(r)["kandydaci"])] for r in rows]
    sim = [[link(r["label"], r["anchor"]), num(a(r)["kandydaci"]), num(a(r)["symulacja_upgrade"]),
            num(a(r)["symulacja_nieaktualizowane"])] for r in rows]
    figs = [figure("How many updates wait on each host?", "Candidates split into Ubuntu security and other. Held "
                   "packages are a separate count: a held package can be either kind, so it is not added.",
                   head("Host", "Ubuntu security", "Other", "All candidates", nums=(1, 2, 3)), split,
                   visual=stacked_visual([(r["label"], r["anchor"], [("c0", a(r)["ubuntu_security"]),
                                                                      ("c2", a(r)["kandydaci"] - a(r)["ubuntu_security"])])
                                          for r in rows], [("c0", "Ubuntu security"), ("c2", "Other candidates")]),
                   chart=charts.stacked_rows("How many updates wait on each host?", [
                       (r["label"], r["host"], r["anchor"], [a(r)["ubuntu_security"],
                                                             a(r)["kandydaci"] - a(r)["ubuntu_security"]])
                       for r in rows], [("Ubuntu security", "c0"), ("Other candidates", "c2")], what="packages")),
            figure("Does the simulated upgrade cover every candidate?", "Candidates against packages the APT "
                   "simulation would upgrade. A gap means packages the simulation keeps back.",
                   head("Host", "Candidates", "Simulated upgrade", "Not upgraded", nums=(1, 2, 3)), sim,
                   chart=charts.pairs("Does the simulated upgrade cover every candidate?",
                                      [(r["label"], r["host"], r["anchor"], a(r)["kandydaci"],
                                        a(r)["symulacja_upgrade"]) for r in rows],
                                      ("Candidates", "Simulated upgrade"), "count"))]
    held = [r for r in rows if a(r)["held_candidates"] is not None]
    if held:
        figs.append(figure("Are any candidates held?", "Held candidates per host. Holds are reported, never removed "
                           "automatically.", head("Host", "Held candidates", nums=(1,)),
                           [[link(r["label"], r["anchor"]), num(a(r)["held_candidates"])] for r in held],
                           visual=stacked_visual([(r["label"], r["anchor"], [("c3", a(r)["held_candidates"])])
                                                  for r in held], [("c3", "Held candidates")]),
                           chart=charts.ranking("Are any candidates held?",
                                                [(r["label"], r["host"], r["anchor"], a(r)["held_candidates"])
                                                 for r in held], "count")))
    reboot = [r["label"] for r in rows if a(r)["restart"]]
    tiles = [{"label": "Reboot required", "text": f"{len(reboot)} of {len(rows)}",
              "sub": ", ".join(reboot) if reboot else "No host"},
             {"label": "Hosts with security candidates",
              "text": f"{sum(1 for r in rows if a(r)['ubuntu_security'])} of {len(rows)}",
              "sub": "Ubuntu security pocket"},
             {"label": "Hosts with held candidates",
              "text": f"{sum(1 for r in held if a(r)['held_candidates'])} of {len(rows)}",
              "sub": "Not recorded on every host" if len(held) < len(rows) else "Package holds"}]
    return {"id": "updates", "title": "Updates", "tiles": tiles, "figures": figs}


MAINTENANCE_FILES = {"aktualizacje-pakiety.yml", "aktualizacje-instalacja.yml",
                     "aktualizacje-security-kontrolowane.yml", "restart-kontrolowany.yml"}


def maintenance_extra(model):
    rows = [r for _, r in all_rows(model, MAINTENANCE_FILES)
            if r["records"].get("package_delta") or r["records"].get("maintenance")]
    if not rows:
        return None
    figs = []
    deltas = [r for r in rows if r["records"].get("package_delta")]
    if len({r["host"] for r in deltas}) >= 2:
        out, bars, chart_rows = [], [], []
        for r in deltas:
            d = r["records"]["package_delta"]
            planned = {p.get("name"): p.get("new") for p in d["planned"] or []}
            ok = sum(1 for p in d["actual"] or [] if p.get("name") in planned and planned[p.get("name")] == p.get("new"))
            changed = len(d["actual"] or [])
            out.append([link(r["label"], r["anchor"]),
                        num("No plan recorded" if d["planned"] is None else ok),
                        num("No plan recorded" if d["planned"] is None else changed - ok,
                            "flag" if d["planned"] is not None and changed - ok else ""), num(changed)])
            if d["planned"] is not None:
                bars.append((r["label"], r["anchor"], [("ok", ok), ("err", changed - ok)]))
                chart_rows.append((r["label"], r["host"], r["anchor"], [ok, changed - ok]))
        figs.append(figure("Did package changes match the plan?", "Packages changed per host, compared with the plan "
                           "recorded before the change.", head("Host", "As planned", "Not in plan", "Changed",
                                                                nums=(1, 2, 3)), out,
                           visual=stacked_visual(bars, [("ok", "As planned"), ("err", "Not in plan")]) if bars
                           else None,
                           chart=charts.stacked_rows("Did package changes match the plan?", chart_rows,
                                                     [("As planned", "ok"), ("Not in plan", "err")], what="packages")
                           if chart_rows else None))
    mts = [r for r in rows if r["records"].get("maintenance")]
    units = [r for r in mts if isinstance(r["records"]["maintenance"]["failed_before"], list)
             and isinstance(r["records"]["maintenance"]["failed_after"], list)]
    if any(r["records"]["maintenance"]["failed_before"] or r["records"]["maintenance"]["failed_after"] for r in units):
        figs.append(figure("Did failed units change?", "Failed systemd units recorded before and after the change.",
                           head("Host", "Before", "After", "Units after", nums=(1, 2)),
                           [[link(r["label"], r["anchor"]), num(len(r["records"]["maintenance"]["failed_before"])),
                             num(len(r["records"]["maintenance"]["failed_after"])),
                             text(", ".join(r["records"]["maintenance"]["failed_after"]) or "None")] for r in units],
                           chart=charts.pairs("Did failed units change?", [
                               (r["label"], r["host"], r["anchor"], len(r["records"]["maintenance"]["failed_before"]),
                                len(r["records"]["maintenance"]["failed_after"])) for r in units],
                               ("Before", "After"), "count")))
    tiles = []
    if mts:
        tiles.append({"label": "Reboot required",
                      "text": f"{sum(1 for r in mts if r['records']['maintenance']['reboot_required'])} of {len(mts)}",
                      "sub": "Never performed automatically"})
        tiles.append({"label": "Packages changed",
                      "text": str(sum(len(r["records"]["package_delta"]["actual"] or []) for r in deltas)),
                      "sub": "From the recorded package delta"})
        if units:
            before = sum(len(r["records"]["maintenance"]["failed_before"]) for r in units)
            after = sum(len(r["records"]["maintenance"]["failed_after"]) for r in units)
            tiles.append({"label": "Failed units", "text": f"{before} before, {after} after",
                          "sub": "Recorded by the maintenance run"})
    if not figs and not tiles:
        return None
    return {"id": "maintenance", "title": "Maintenance", "tiles": tiles, "figures": figs}


BACKUP_GOOD = {"OK", "Readable", "Archive verified", "Passed"}
BACKUP_BAD = {"Mismatch", "Checksum mismatch", "Failed"}


def backup_extra(model):
    rows = [r for _, r in all_rows(model, {"backup-weryfikacja.yml"}) if measured(r)]
    if not rows:
        return None
    cols = ("SHA256 verification", "Archive structure", "Restore test")
    out, grid = [], []
    for y, r in enumerate(rows):
        cells = [link(r["label"], r["anchor"])]
        for x, k in enumerate(cols):
            v = value(r, k)
            cells.append(tag("OK", v) if v in BACKUP_GOOD else tag("ERROR", v) if v in BACKUP_BAD
                         else tag("NA", v or "Not recorded"))
            grid.append((x, y, None, str(v) if v else "Not recorded",
                         "ok" if v in BACKUP_GOOD else "err" if v in BACKUP_BAD else "na"))
        out.append(cells)
    return {"id": "backup", "tiles": [], "figures": [figure(
        "Did each archive pass verification?", "Recorded result of each verification step. A checksum and structure "
        "check do not prove that a restore works.", head("Host", *cols), out,
        chart=charts.heatmap("Did each archive pass verification?", list(cols),
                             [(r["label"], r["host"], r["anchor"]) for r in rows], grid, [r["host"] for r in rows]))]}


EXTRAS = (resources_extra, security_extra, updates_extra, maintenance_extra, backup_extra)
GROUP_TITLES = dict(view.GROUPS)


def summary(model):
    """The view model's chart groups plus the dedicated renderers' figures and tiles, in the fixed group order."""
    groups = {g["id"]: {**g, "figures": list(g["figures"]), "extra": [], "extra_tiles": []}
              for g in model["summary"]["groups"]}
    primary = primary_group(model)
    for extra in EXTRAS:
        add = extra(model)
        if not add:
            continue
        g = groups.setdefault(add["id"], {"id": add["id"], "title": add.get("title") or GROUP_TITLES.get(add["id"],
                                                                                                         add["id"]),
                                          "figures": [], "tiles": [], "open": add["id"] in ("findings", primary),
                                          "extra": [], "extra_tiles": []})
        g["extra"].extend(add["figures"])
        g["extra_tiles"].extend(add["tiles"])
    order = [gid for gid, _ in view.GROUPS]
    out = sorted(groups.values(), key=lambda g: order.index(g["id"]) if g["id"] in order else len(order))
    out = [g for g in out if g["figures"] or g["extra"] or g["tiles"] or g["extra_tiles"]]
    if out and not any(g["open"] for g in out):
        out[0]["open"] = True
    for g in out:
        g["count"] = len(g["figures"]) + len(g["extra"])
    return out


def primary_group(model):
    profile = (model["coverage"] or {}).get("profile")
    if profile:
        return view.PRIMARY.get(profile.get("id"), "results")
    if model["before_after"]["pairs"]:
        return "maintenance"
    first = next((c["category"] for s in model["results"] for c in s["checks"]), None)
    return view.CAT_GROUP.get(first, "results")


# ------------------------------------------------------------ page preparation

SEV_CLASS = {level: level for level in view.LEVELS}
STATE_BAR = {"OK": "ok", "WARNING": "warn", "ERROR": "err", "UNKNOWN": "unk", "FAILED": "unk", "NA": "na",
             "NOT_RECORDED": "notrec", "NOT_RUN": "notrun", "SKIPPED": "na", "NOT_ASSESSED": "notrec"}
GAP = 0.8      # gap between stacked segments, in viewBox units (100 wide)
MIN_MARK = 0.6  # the narrowest drawn mark: a value above zero never disappears, zero draws nothing


def _widths(counts, usable):
    """Widths proportional to ``counts`` (all above zero) that add up to ``usable``, none below MIN_MARK.

    A segment raised to MIN_MARK takes its width from the others in proportion,
    so the row never grows past its length however extreme the proportions.
    """
    fixed = set()
    while True:
        rest = sum(c for i, c in enumerate(counts) if i not in fixed)
        free = usable - MIN_MARK * len(fixed)
        widths = [MIN_MARK if i in fixed else free * c / rest for i, c in enumerate(counts)]
        small = {i for i, w in enumerate(widths) if i not in fixed and w < MIN_MARK}
        if not small:
            return widths
        fixed |= small
        if len(fixed) == len(counts):
            return [usable / len(counts)] * len(counts)


def segments(parts, length=100.0):
    """Stacked bar geometry in an SVG 100 units wide: [(css class, count)] -> rects within ``length``.

    Zero and missing counts draw nothing; the counts are never added to anything
    but their own row. The row is at least wide enough to show every segment
    and the gaps between them.
    """
    parts = [(cls, n) for cls, n in parts if view._number(n) and n > 0]
    if not parts:
        return []
    length = min(100.0, max(length, MIN_MARK * len(parts) + GAP * (len(parts) - 1)))
    widths = _widths([n for _, n in parts], length - GAP * (len(parts) - 1))
    out, x = [], 0.0
    for (cls, n), w in zip(parts, widths):
        out.append({"cls": cls, "x": round(x, 2), "w": round(w, 2), "n": n})
        x += w + GAP
    return out


def _scale(values, extra=()):
    nums = [v for v in list(values) + list(extra) if view._number(v)]
    low = min([0] + nums)
    high = max([0] + nums)
    return low, (high if high > low else low + 1)


def _pos(v, low, high):
    """Position on a 0 to 100 axis; values outside the axis are drawn at its end."""
    return round(max(0.0, min(100.0, (v - low) * 100.0 / (high - low))), 2)


def _bar(start, end, value):
    """(x, width): no mark for zero, at least MIN_MARK for any other value."""
    if value == 0:
        return start, 0.0
    w = round(end - start, 2)
    if w >= MIN_MARK:
        return start, w
    if end >= 100.0:  # a tiny bar at the end of the axis grows backwards, inside the drawing
        return round(100.0 - MIN_MARK, 2), MIN_MARK
    return start, MIN_MARK


def bar_list(fig):
    """Rows of a bar, bullet or histogram figure as horizontal bars (stage 9 draws them with ECharts)."""
    if fig["type"] == "histogram":
        rows = [{"label": b["text"], "value": b["count"], "text": str(b["count"]), "goto": None, "severity": None}
                for b in fig["bins"]]
        bands = []
    else:
        rows = fig["rows"][:fig.get("shown") or len(fig["rows"])]  # the cap note names what is left to the table
        bands = [x for b in fig.get("bands") or [] for x in (b if isinstance(b, list) else [b])]
    if not rows:
        return None
    if fig.get("axis") and fig["axis"].get("unit") == "%" and fig["type"] != "histogram":
        low, high = 0, 100
    else:
        low, high = _scale([r["value"] for r in rows], bands)
    zero = _pos(0, low, high)
    out = []
    for r in rows:
        v = r["value"]
        if not view._number(v):
            continue  # a missing value is listed under the chart, never drawn
        start, end = sorted((zero, _pos(v, low, high)))
        x, w = _bar(start, end, v)
        out.append({"label": r["label"], "goto": r.get("goto"), "text": r["text"], "x": x, "w": w,
                    "cls": SEVERITY_CLASS.get(r.get("severity"), "")})
    return {"rows": out, "ticks": [_pos(b, low, high) for b in bands if low <= b <= high],
            "zero": zero if low < 0 else None}


def stacked_list(fig):
    keys = [s.get("level") or s.get("key") or s["name"] for s in fig["series"]]
    words = {"Unreachable": "notrun", "Task failure": "unk"}
    cls = [SEV_CLASS.get(k) or STATE_BAR.get(k) or words.get(k, "c%d" % (i % 4)) for i, k in enumerate(keys)]
    totals = [sum(s["data"][i] for s in fig["series"] if view._number(s["data"][i]))
              for i in range(len(fig["categories"]))]
    top = max(totals or [0]) or 1
    rows = []
    for i, name in enumerate(fig["categories"]):
        parts = [(cls[j], fig["series"][j]["data"][i]) for j in range(len(keys))]
        rows.append({"label": name, "segs": segments(parts, 100.0 * totals[i] / top), "text": str(totals[i]),
                     "goto": (fig.get("anchors") or [None] * len(fig["categories"]))[i]})
    return {"rows": rows, "legend": [{"cls": c, "name": s["name"]} for c, s in zip(cls, fig["series"])]}


def timeline_list(fig):
    """Each run's own start, finish, name and duration: nothing is matched up by position."""
    rows = [(r, view._moment(r.get("start")), view._moment(r.get("end"))) for r in fig["rows"]]
    rows = [(r, a, b) for r, a, b in rows if a is not None and b is not None and b >= a]
    if not rows:
        return None
    t0 = min(a for _, a, _ in rows)
    span = (max(b for _, _, b in rows) - t0).total_seconds() or 1
    out = []
    for r, a, b in rows:
        start, end = (a - t0).total_seconds() * 100 / span, (b - t0).total_seconds() * 100 / span
        x, w = _bar(round(start, 2), round(end, 2), (b - a).total_seconds())
        if w == 0:  # an execution of no measurable length still gets its mark on the axis
            x, w = (min(x, 100.0 - MIN_MARK), MIN_MARK)
        rc = r.get("rc")
        out.append({"label": r["name"], "goto": r.get("goto"), "x": x, "w": w, "cls": "err" if rc else "",
                    "text": view.duration_between(r["start"], r["end"]) + (f", exit code {rc}" if rc else "")})
    return {"rows": out, "ticks": [], "zero": None}


def category_list(fig):
    """A chart of category values (status, bool, text): how many hosts or items hold each value.

    One row per value, in the declared order, each against all rows with a
    value; the values exclude each other, so nothing is counted twice. No
    colour: the value's name is on the row, and no value is ranked as better.
    """
    total = sum(c["count"] for c in fig["categories"])
    if not total:
        return None
    what = fig.get("what") or "hosts"
    out = []
    for c in fig["categories"]:
        x, w = _bar(0.0, _pos(c["count"], 0, total), c["count"])
        out.append({"label": c["label"], "goto": None, "x": x, "w": w, "cls": "",
                    "text": f"{c['count']} of {total} {what}"})
    return {"rows": out, "ticks": [], "zero": None}


def categorical_figure(fig):
    return bool(fig.get("categories")) and isinstance(fig["categories"][0], dict)


def visual(fig):
    if categorical_figure(fig):
        return {"kind": "bars", **(category_list(fig) or {"rows": []})}
    if fig["type"] == "timeline":
        return {"kind": "bars", **(timeline_list(fig) or {"rows": []})}
    if fig["type"] in ("bar", "bullet", "histogram"):
        return {"kind": "bars", **(bar_list(fig) or {"rows": []})}
    if fig["type"] == "stacked":
        return {"kind": "stacked", **stacked_list(fig)}
    return None


def prepare(model):
    """Everything the report template needs beyond the view model."""
    anchors = {i["goto"] for g in model["findings"]["groups"] for i in g["items"] if i.get("goto")}
    ctx = {"assessed": model["assessed"], "finding_anchors": anchors}
    checks = {c["file"]: render_check(c, ctx) for s in model["results"] for c in s["checks"]}
    verdict = model["verdict"]
    groups = summary(model)
    for g in groups:
        for fig in g["figures"]:
            fig["visual"] = visual(fig)
            fig["chart"] = charts.safe(charts.from_figure(fig))
    if model["execution"]["timeline"]:
        model["execution"]["timeline"]["visual"] = visual(model["execution"]["timeline"])
        model["execution"]["timeline"]["chart"] = charts.safe(charts.from_figure(model["execution"]["timeline"]))
    skipped, first = [], set()
    for group in model["coverage"]["skipped"]:
        by_check = {}
        for item in group["items"]:
            by_check.setdefault(item["check"], {"check": item["check"], "name": item["name"], "hosts": [],
                                                "id": None})
            by_check[item["check"]]["hosts"].append(item["host"])
        for x in by_check.values():
            if x["check"] not in first and x["check"] not in checks:
                first.add(x["check"])
                x["id"] = "skip-" + view.check_anchor(x["check"])
        skipped.append({"reason": group["reason"], "count": len(group["items"]), "rows": list(by_check.values())})
    matrix_groups = []
    for row in model["matrix"]["rows"]:
        # A check skipped on every host has no result block; its row opens the skipped pairs instead.
        row["anchor"] = view.check_anchor(row["file"]) if row["file"] in checks else (
            "skip-" + view.check_anchor(row["file"]) if row["file"] in first else None)
        if not matrix_groups or matrix_groups[-1][0] != view.CATEGORY.get(row["category"], row["category"]):
            matrix_groups.append((view.CATEGORY.get(row["category"], row["category"]), []))
        matrix_groups[-1][1].append(row)
    in_charts = {h for g in groups for f in g["figures"] + g["extra"] if f.get("chart")
                 for h in charts.hosts_of(f["chart"])}
    in_findings = {i["host"] for g in model["findings"]["groups"] for i in g["items"] if i.get("host")}
    return {
        "chart_hosts": [h for h in model["hosts"] if h in in_charts] + sorted(in_charts - set(model["hosts"])),
        "finding_hosts": [h for h in model["hosts"] if h in in_findings] + sorted(in_findings - set(model["hosts"])),
        "parts": checks, "summary": groups, "matrix_groups": matrix_groups, "skipped": skipped,
        "skipped_total": sum(g["count"] for g in skipped),
        "summary_count": sum(g["count"] for g in groups),
        "sevbar": segments([(level, n) for level, n in verdict["severity_counts"]]),
        "covbar": segments([(p["kind"], p["count"]) for p in verdict["coverage_parts"]]),
    }
