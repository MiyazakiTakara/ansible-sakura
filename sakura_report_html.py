"""Compact, email-safe presentation for stored Sakura Ansible reports."""
import datetime as dt
from html import escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from sakura_report_model import operation_runs


def local_time(value):
    try:
        stamp = dt.datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            return value + " (unknown time zone)"
        try:
            tz = ZoneInfo("Europe/Warsaw")
        except ZoneInfoNotFoundError:
            tz = dt.timezone.utc
        return stamp.astimezone(tz).strftime("%d.%m.%Y %H:%M:%S %Z")
    except (ValueError, TypeError):
        return "No data"


def duration(report):
    try:
        seconds = int((dt.datetime.fromisoformat(report["finished"]) -
                       dt.datetime.fromisoformat(report["started"])).total_seconds())
        if seconds < 0:
            return "No data"
        minutes, seconds = divmod(seconds, 60)
        return f"{minutes} min {seconds} s" if minutes else f"{seconds} s"
    except (ValueError, TypeError, KeyError):
        return "No data"


def e(value):
    return escape(str(value), quote=True)


def number(value):
    return str(value) if type(value) is int and value >= 0 else "?"


TASK_NAMES = {"health": "Diagnostics", "audit": "Update audit"}
PACKAGE_TASKS = {"aktualizacje-instalacja.yml", "aktualizacje-pakiety.yml",
                 "aktualizacje-security-kontrolowane.yml"}
MAINTENANCE_TASKS = PACKAGE_TASKS | {"restart-kontrolowany.yml"}
from sakura_report_registry import OPERATIONS_READ_ONLY, OPERATIONS_CONTROLLED
OPERATIONS_TASKS = OPERATIONS_READ_ONLY | OPERATIONS_CONTROLLED


def operations_lines(row, tasks):
    tasks = row.get("scoped_tasks", tasks)
    if not tasks & OPERATIONS_TASKS:
        return []
    entries = row.get("operation_runs")
    if entries is None:
        entries = [{"task": "", "measurements": [row["operations"]] if "operations" in row else []}]
    lines = []
    for entry in entries:
        if len(entries) > 1:
            lines.append(entry["task"] + " | " + entry["run_id"])
        measurements = entry["measurements"]
        if len(measurements) != 1:
            lines.append("Operations measurements: " + ("not recorded" if not measurements else "ambiguous"))
            continue
        data = measurements[0]
        state = {"NA": "Not applicable", "UNKNOWN": "Unknown / incomplete"}.get(data["status"], data["status"])
        lines.append("Check result: " + state)
        for key, value in data["metrics"].items():
            if isinstance(value, list):
                lines.append(f"{key}: {len(value)}")
                lines.extend("  " + str(item) for item in value)
            else:
                lines.append(f"{key}: {value}")
    return lines


def application_lines(row):
    lines = []
    for check in row.get("application_checks", []):
        lines.append(check["phase"] + " | " + check["playbook"] + ": " + check["status"])
        if check.get("note"):
            lines.append("  " + check["note"])
        for key, value in check.get("metrics", {}).items():
            if isinstance(value, list):
                lines.append(f"  {key}: {len(value)}")
                lines.extend("    " + str(item) for item in value)
            else:
                lines.append(f"  {key}: {value}")
    return lines



def maintenance_lines(row, tasks):
    lines = application_lines(row)
    if not tasks & MAINTENANCE_TASKS:
        return lines
    delta = row.get("package_delta")
    if tasks & PACKAGE_TASKS:
        def versions(label, values):
            if values is None:
                return [label + ": not available"]
            return [f"{label}: {len(values)}"] + [
                f'  {item["name"]}: {item["old"] or "(not installed)"} -> {item["new"] or "(removed)"}'
                for item in values]
        if delta is None:
            lines.append("Package version measurements: not recorded")
        else:
            if delta.get("preview") is True:
                lines += versions("Planned package changes", delta.get("planned"))
            lines += versions("Observed package changes during run", delta.get("actual"))
    info = row.get("maintenance")
    if info is None:
        return lines + ["Reboot and service measurements: not recorded"]

    def yesno(value):
        return "Yes" if value is True else "No" if value is False else "Not recorded"

    if info.get("rebooted") is not None:
        lines += ["Reboot required before: " + yesno(info.get("reboot_required_before")),
                  "Reboot performed: " + yesno(info.get("rebooted"))]
        if info.get("rebooted"):
            lines.append("Reboot duration: " + number(info.get("reboot_seconds")) + " s")
    lines.append("Reboot required at end: " + yesno(info.get("reboot_required")))
    checked = info.get("services_checked")
    if checked is None:
        lines.append("Post-operation service checks: not recorded / not performed")
    else:
        lines.append(f"Services verified active: {len(checked)}")
        lines.extend("  " + unit for unit in checked)
    for label, key in (("Failed services before", "failed_before"),
                       ("Failed services after", "failed_after")):
        units = info.get(key)
        if units is not None:
            lines.append(f"{label}: {len(units)}")
            lines.extend("  " + unit for unit in units)
    return lines




def display_status(value):
    return {"BŁĄD": "ERROR", "OSTRZEŻENIE": "WARNING", "OK": "OK"}.get(value, value)


def display_title(value):
    return {"Raport dzienny": "Daily report", "Diagnostyka": "Diagnostics",
            "Audyt aktualizacji": "Update audit"}.get(value, value)


def display_delivery(value):
    if value.startswith("Błąd wysyłki: "):
        return "Delivery failed: " + value.split(": ", 1)[1]
    return {"Wysłano": "Sent", "Nie wysłano": "Not sent"}.get(value, value)


def collect(report):
    hosts = {}
    tasks = set()
    for run in report["runs"]:
        task = run["task"]
        tasks.add(task)
        for host in run.get("expected_hosts", []):
            hosts.setdefault(host, {})
        for event in run["events"]:
            kind = event["type"]
            if kind == "stats":
                for host, result in event["hosts"].items():
                    hosts.setdefault(host, {}).setdefault("stats", {})[task] = result
                continue
            host = event.get("host")
            if host is None:
                continue
            row = hosts.setdefault(host, {})
            if kind in ("health", "audit", "package_delta", "maintenance", "operations"):
                row[kind] = event
            elif kind == "service":
                row.setdefault("services", []).append(event["status"])
            elif kind in ("failure", "unreachable"):
                label = TASK_NAMES.get(task, task)
                error = "unreachable" if kind == "unreachable" else "task failed"
                row.setdefault("errors", []).append(label + ": " + error)
    for check in report.get("application_checks", []):
        hosts.setdefault(check["host"], {}).setdefault("application_checks", []).append(check)
    for host, entry in operation_runs(report, set(hosts), OPERATIONS_TASKS):
        hosts.setdefault(host, {}).setdefault("operation_runs", []).append(entry)
    # Scope is explicit for new multi-check reports. Historical reports keep the
    # previous fleet-wide interpretation when any execution lacks scope.
    profile = report.get("profile")
    if profile:
        for host in profile["uncovered_hosts"]:
            hosts.setdefault(host, {})["profile_no_checks"] = True
    if profile or (report["runs"] and all("expected_hosts" in run for run in report["runs"])):
        for host, row in hosts.items():
            if profile:
                row["profile_mode"] = True
            row["scoped_tasks"] = {run["task"] for run in report["runs"]
                                   if host in run["expected_hosts"] or
                                   run["task"] in row.get("stats", {})}
    return hosts, tasks



RECAP_COLUMNS = (("OK", "ok"), ("Changed", "changed"), ("Failed", "failures"),
                 ("Unreachable", "unreachable"))


def recap_value(row, tasks, key):
    tasks = row.get("scoped_tasks", tasks)
    values = [row.get("stats", {}).get(task, {}).get(key)
              for task in tasks - TASK_NAMES.keys()]
    if not values or any(type(v) is not int or v < 0 for v in values):
        return "?"
    return str(sum(values))

def summary_value(hosts, field, key):
    values = [row.get(field, {}).get(key) for row in hosts.values()
              if field not in TASK_NAMES or field in row.get("scoped_tasks", {field})]
    if not values or any(type(v) is not int or v < 0 for v in values):
        return "?"
    return str(sum(values))


def disk_cell(health):
    if not health:
        return "No data"
    value = health.get("root")
    if type(value) is not int or not 0 <= value <= 100:
        return "No data"
    warn = health.get("warning") is True
    filled = (value + 5) // 10
    if 0 < value < 100:
        filled = max(1, min(9, filled))
    meter = "■" * filled + "□" * (10 - filled)
    label = f"<strong>{value}% !</strong>" if warn else f"{value}%"
    return (label + ' <span aria-hidden="true" style="font-family:monospace;'
            'font-size:0.72em;letter-spacing:0">' + meter + '</span>')


def service_cell(row):
    # The diagnostic playbook checks three base services on each host.
    services = {}
    for value in row.get("services", []):
        name, sep, state = value.partition(": ")
        if sep:
            services[name] = state
    active = sum(state == "active" for state in services.values())
    if not services:
        return "?"
    detail = f"{active}/{max(3, len(services))}"
    bad = [name + ": " + state for name, state in sorted(services.items()) if state != "active"]
    if len(services) < 3:
        bad.append("missing measurement")
    return detail + ("<br>" + "<br>".join(e(value) for value in bad) if bad else "")


def audit_warning(audit):
    candidates = audit.get("kandydaci", 0)
    held = audit.get("held_candidates")
    # Unknown historical HOLD counts cannot prove that all candidates are held.
    all_held = type(held) is int and held == candidates
    return bool(audit.get("restart") or audit.get("ubuntu_security") or
                audit.get("symulacja_upgrade") or (candidates and not all_held))


def row_issues(row, tasks):
    tasks = row.get("scoped_tasks", tasks)
    errors = set(row.get("errors", []))
    for task, stats in row.get("stats", {}).items():
        for key, label in (("failures", "errors"), ("unreachable", "unreachable"),
                           ("ignored", "ignored errors"), ("rescued", "rescued tasks")):
            if stats.get(key):
                errors.add(TASK_NAMES.get(task, task) + ": " + label)
    for task in tasks - TASK_NAMES.keys():
        if not row.get("stats", {}).get(task, {}).get("ok"):
            errors.add(task + ": no successful task recorded")
    missing = ["No applicable profile checks"] if row.get("profile_no_checks") else []
    for task in sorted(tasks):
        if task in TASK_NAMES and task not in row:
            missing.append(TASK_NAMES[task] + ": missing measurement")
    health = row.get("health", {})
    audit = row.get("audit", {})
    service_warning = ("health" in tasks and
                       (len({s.partition(": ")[0] for s in row.get("services", [])}) != 3 or
                        any(not s.endswith(": active") for s in row.get("services", []))))
    delta = row.get("package_delta", {})
    maintenance = row.get("maintenance", {})
    if delta.get("preview") is True and delta.get("actual"):
        errors.add("Package state changed during preview")
    warning = bool(missing or health.get("warning") or service_warning or audit_warning(audit)
                   or maintenance.get("reboot_required") is True)
    if maintenance.get("reboot_required") is True:
        missing.append("Reboot required")
    if tasks & OPERATIONS_TASKS:
        entries = row.get("operation_runs")
        if entries is None:
            entries = [{"task": "", "measurements": [row["operations"]] if "operations" in row else []}]
        for entry in entries:
            prefix = entry["task"] + ": " if len(entries) > 1 else ""
            measurements = entry["measurements"]
            if len(measurements) != 1:
                errors.add(prefix + ("Operations measurements missing" if not measurements else "Operations measurements ambiguous"))
                continue
            operation = measurements[0]
            if operation["status"] == "ERROR":
                errors.add(prefix + "Operations check failed")
            elif operation["status"] == "NA" and row.get("profile_mode"):
                continue
            elif operation["status"] != "OK":
                warning = True
                missing.append(prefix + {"NA": "Not applicable", "UNKNOWN": "Incomplete measurement",
                                        "WARNING": "Operations warning"}[operation["status"]])
    for check in row.get("application_checks", []):
        if check["status"] != "OK":
            errors.add(check["phase"] + " " + check["playbook"] + ": " + check["status"])
    rank = 0 if errors else 1 if warning else 2
    return rank, sorted(errors) + missing


def ordered_hosts(hosts, tasks):
    return sorted(hosts.items(), key=lambda item: (row_issues(item[1], tasks)[0], item[0].casefold()))


def apt_cell(audit):
    if not audit:
        return "?"
    return number(audit.get("symulacja_upgrade")) + "/" + number(audit.get("kandydaci"))


def restart_cell(audit):
    value = audit.get("restart")
    return "<strong>YES</strong>" if value is True else "No" if value is False else "?"


def fleet_table(hosts, tasks):
    columns = [("Host", 25)]
    if "health" in tasks:
        columns += [("Disk /", 20), ("Services", 10)]
    if "audit" in tasks:
        columns += [("APT", 12), ("Security", 12), ("HOLD", 10), ("Reboot", 11)]
    if tasks - TASK_NAMES.keys():
        columns += [(label, 15) for label, _ in RECAP_COLUMNS]
    total = sum(width for _, width in columns)
    parts = ['<table id="fleet" width="100%" cellpadding="0" cellspacing="0" '
             'style="border-collapse:collapse;table-layout:fixed;font-size:0.9em;line-height:1.35">'
             '<thead><tr>']
    for label, width in columns:
        parts.append(f'<th scope="col" width="{width * 100 // total}%" '
                     'style="text-align:left;background:#f4eaf0;color:#633047;'
                     'padding:5px 4px;border-bottom:1px solid #d5bdca;overflow-wrap:anywhere">'
                     + e(label) + '</th>')
    parts.append('</tr></thead><tbody>')
    ordered = ordered_hosts(hosts, tasks)
    for host, row in ordered:
        rank, issues = row_issues(row, tasks)
        label = e(host)
        if rank == 0:
            label = '<strong>ERROR · ' + label + '</strong>'
        elif rank == 1:
            label = '<strong>! ' + label + '</strong>'
        if issues:
            label += '<br>' + '<br>'.join(e(issue) for issue in issues)
        cells = [label]
        if "health" in tasks:
            cells += [disk_cell(row.get("health")), service_cell(row)]
        if "audit" in tasks:
            audit = row.get("audit", {})
            cells += [apt_cell(audit), number(audit.get("ubuntu_security")),
                      number(audit.get("held_candidates")), restart_cell(audit)]
        if tasks - TASK_NAMES.keys():
            cells += [recap_value(row, tasks, key) for _, key in RECAP_COLUMNS]
        parts.append('<tr style="break-inside:avoid;page-break-inside:avoid">')
        for index, cell in enumerate(cells):
            tag = "th" if index == 0 else "td"
            scope = ' scope="row"' if index == 0 else ""
            parts.append(f'<{tag}{scope} style="text-align:left;font-weight:normal;vertical-align:top;'
                         'padding:5px 4px;border-bottom:1px solid #ded5db;'
                         'overflow-wrap:anywhere;word-break:break-word">' + cell + f'</{tag}>')
        parts.append('</tr>')
    parts.append('</tbody></table>')
    return "".join(parts)


def report_html(report, link=None):
    hosts, tasks = collect(report)
    status = report["status"]
    color, bg = {"OK": ("#205b43", "#edf6ef"),
                 "OSTRZEŻENIE": ("#805000", "#fff4dd"),
                 "BŁĄD": ("#942c3d", "#fae9ed")}.get(status, ("#633047", "#f4eaf0"))
    sections = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1"></head>'
        '<body style="margin:0;padding:8px;background:#f3eef2;color:#29232a;'
        'font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:1.4">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tr><td align="center">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
        'style="max-width:820px;background:#ffffff;color:#29232a"><tr><td style="padding:12px">'
        '<p style="font-weight:bold;color:#8b3457;margin:0 0 4px">Sakura Ansible</p>'
        '<h1 style="font-size:22px;line-height:1.2;margin:0 0 4px">' + e(display_title(report["title"])) + '</h1>'
        '<p style="font-size:0.85em;color:#625661;margin:0 0 8px">' + e(local_time(report["finished"])) + '</p>'
        f'<p style="padding:6px 8px;background:{bg};color:{color};font-weight:bold;margin:0 0 8px">'
        + e(display_status(status)) + ' · ' + e(duration(report)) + '</p>'
    ]
    if report.get("target"):
        sections.append('<p style="margin:0 0 5px">Target: ' + e(report["target"]) + '</p>')
    if link:  # stage 10: only for a published report; the address is validated HTTPS
        sections.append('<p style="margin:0 0 8px"><a href="' + e(link) + '" style="color:#8b3457;'
                        'font-weight:bold">View full report</a></p>')
    profile = report.get("profile")
    if profile:
        sections.append('<p style="margin:0 0 5px">Profile: ' + e(profile["id"]) +
                        ' · Skipped host/check pairs: ' + str(len(profile["skipped"])) + '</p>')
        if profile["uncovered_hosts"]:
            sections.append('<p style="margin:0 0 5px">No applicable checks: ' +
                            e(", ".join(profile["uncovered_hosts"])) + '</p>')
        if profile["refreshes_apt_metadata"]:
            sections.append('<p style="margin:0 0 5px">APT metadata refresh only; no package installation.</p>')
    if "maintenance_attempted" in report:
        sections.append('<p style="margin:0 0 5px">Maintenance attempted: ' +
                        ("Yes" if report["maintenance_attempted"] else "No") + '</p>')
    completed = sum(run["rc"] == 0 and any(x["type"] == "stats" and x["hosts"] for x in run["events"])
                    for run in report["runs"])
    errors = sum(row_issues(row, tasks)[0] == 0 for row in hosts.values())
    warnings = sum(row_issues(row, tasks)[0] == 1 for row in hosts.values())
    sections.append('<p style="margin:0 0 5px"><strong>' +
                    ("Selected hosts: " if profile else "Hosts reported: ") + str(len(hosts)) +
                    '</strong> · Errors: ' + str(errors) + ' · Warnings: ' + str(warnings) +
                    ' · Completed playbooks: ' +
                    f'{completed}/{len(report["runs"])}</p>')
    if "audit" in tasks:
        restarts = [row.get("audit", {}).get("restart") for row in hosts.values()
                    if "audit" in row.get("scoped_tasks", {"audit"})]
        required = str(sum(restarts)) if restarts and all(type(v) is bool for v in restarts) else "?"
        sections.append('<p style="margin:0 0 8px">APT: <strong>' +
                        summary_value(hosts, "audit", "symulacja_upgrade") +
                        '</strong> planned / ' + summary_value(hosts, "audit", "kandydaci") +
                        ' candidates · Security: ' + summary_value(hosts, "audit", "ubuntu_security") +
                        ' · Held candidates: ' + summary_value(hosts, "audit", "held_candidates") +
                        ' · Reboots: ' + required + '</p>')
    if status == "BŁĄD":
        sections.append('<p style="margin:4px 0"><strong>Report may be incomplete.</strong> '
                        + ("Review planned, completed and skipped checks in history." if profile else
                           "Host count reflects collected results only.") + '</p>')
    for run in report["runs"]:
        if run["rc"] or run.get("note") or not any(x["type"] == "stats" and x["hosts"] for x in run["events"]):
            sections.append('<p style="margin:4px 0"><strong>' + e(TASK_NAMES.get(run["task"], run["task"])) +
                            ':</strong> exit code ' + e(run["rc"]) + ' · ' +
                            e(run.get("note") or ("No execution summary" if not any(
                                x["type"] == "stats" and x["hosts"] for x in run["events"]) else "Execution failed")) +
                            '</p>')
    sections.append('<h2 style="font-size:16px;margin:12px 0 5px;color:#71344f">Hosts</h2>')
    sections.append(fleet_table(hosts, tasks) if hosts else '<p>No measurements.</p>')
    if not profile and tasks & (MAINTENANCE_TASKS | OPERATIONS_TASKS):
        sections.append('<h2 style="font-size:16px;margin:12px 0 5px;color:#71344f">Execution details</h2>')
        for host, row in ordered_hosts(hosts, tasks):
            details = maintenance_lines(row, tasks) + operations_lines(row, tasks)
            sections.append('<p style="font-weight:bold;margin:8px 0 3px">' + e(host) + '</p>')
            sections.append('<div style="font-size:0.9em;overflow-wrap:anywhere;word-break:break-word">' +
                            '<br>'.join(e(line) for line in details) + '</div>')
    legend = ["! = warning; ? = no data."] 
    if profile:
        legend.append("Full per-check measurements and skipped checks are in local report history.")
    if "health" in tasks:
        legend.append("Services: active/checked (SSH, cron, journald), not application readiness.")
    if "audit" in tasks:
        legend.append("APT: simulated upgrades/candidates. Security: Ubuntu -security. HOLD: held candidates.")
    if tasks - TASK_NAMES.keys():
        legend.append("Recap columns count Ansible tasks, not packages or service restarts.")
    sections.append('<p style="font-size:0.82em;color:#625661;margin:9px 0 0">' +
                    e(" ".join(legend)) + '</p>'
                    '<p style="font-size:0.82em;color:#625661;margin:5px 0 0">'
                    'Details: Report history in Sakura Ansible. '
                    'Start: ' + e(local_time(report["started"])) + '</p>'
                    '</td></tr></table></td></tr></table></body></html>')
    return "".join(sections)
