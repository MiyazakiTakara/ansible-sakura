"""Keyboard-driven fleet report; original measurements remain in history."""
import curses

from sakura_report_html import (
    collect, duration, local_time, number, ordered_hosts, row_issues,
    summary_value, TASK_NAMES, display_status, display_title, display_delivery,
    RECAP_COLUMNS, recap_value, MAINTENANCE_TASKS, maintenance_lines,
    OPERATIONS_TASKS, operations_lines,
)


def short(value, width):
    value = "".join(c if c.isprintable() else " " for c in str(value))
    return value if len(value) <= width else value[:max(0, width - 1)] + "…"


def disk_value(row, meter=False):
    health = row.get("health", {})
    value = health.get("root")
    if type(value) is not int or not 0 <= value <= 100:
        return "?"
    result = f'{value}%' + ("!" if health.get("warning") else "")
    if meter:
        filled = (value + 5) // 10
        if 0 < value < 100:
            filled = max(1, min(9, filled))
        result = result.ljust(5) + " " + "■" * filled + "□" * (10 - filled)
    return result


def services_value(row):
    services = dict(s.split(": ", 1) for s in row.get("services", []) if ": " in s)
    if not services:
        return "?"
    return f'{sum(s == "active" for s in services.values())}/{max(3, len(services))}'


def restart_value(row):
    value = row.get("audit", {}).get("restart")
    return "YES" if value is True else "No" if value is False else "?"


def table_columns(tasks, width):
    # At narrow widths retain host selection and show metrics in its detail view.
    if width < 68:
        return [("State", 5), ("Host", width - 6)]
    columns = [("State", 5), ("Host", 13)]
    if "health" in tasks:
        columns += [("Disk /", 16 if width >= 92 else 6), ("Services", 8)]
    if "audit" in tasks:
        columns += [("APT", 9), ("Security", 8), ("HOLD", 5), ("Reboot", 7)]
    if tasks - TASK_NAMES.keys():
        columns += [(label, max(7, len(label))) for label, _ in RECAP_COLUMNS]
    used = sum(n for _, n in columns) + len(columns) - 1
    if used > width:
        return [("State", 5), ("Host", width - 6)]
    columns[1] = ("Host", columns[1][1] + width - used)
    return columns


def format_line(values, columns):
    return " ".join(short(value, size).ljust(size) for value, (_, size) in zip(values, columns))


def host_line(host, row, tasks, columns):
    rank, _ = row_issues(row, tasks)
    audit = row.get("audit", {})
    values = {"State": ("ERROR", "WARN", "OK")[rank], "Host": host,
              "Disk /": disk_value(row, dict(columns).get("Disk /", 0) >= 16),
              "Services": services_value(row),
              "APT": (number(audit.get("symulacja_upgrade")) + "/" +
                      number(audit.get("kandydaci"))) if audit else "?",
              "Security": number(audit.get("ubuntu_security")),
              "HOLD": number(audit.get("held_candidates")),
              "Reboot": restart_value(row)}
    values.update({label: recap_value(row, tasks, key) for label, key in RECAP_COLUMNS})
    return format_line([values[label] for label, _ in columns], columns)


def host_detail(host, row, tasks):
    rank, issues = row_issues(row, tasks)
    lines = [host + " | " + ("ERROR", "WARNING", "OK")[rank]]
    if issues:
        lines += [""] + issues
    if "health" in tasks:
        lines += ["", "Disk /: " + disk_value(row), "Base services: " + services_value(row)]
        lines.extend(sorted(set(row.get("services", []))))
    if "audit" in tasks:
        a = row.get("audit", {})
        lines += ["", "Updates",
                  "APT candidates: " + number(a.get("kandydaci")),
                  "Simulated upgrades: " + number(a.get("symulacja_upgrade")),
                  "Ubuntu security: " + number(a.get("ubuntu_security")),
                  "All held packages: " + number(a.get("hold")),
                  "Held candidates: " + number(a.get("held_candidates")),
                  "Reboot: " + restart_value(row)]
    maintenance = maintenance_lines(row, tasks) + operations_lines(row, tasks)
    if maintenance:
        lines += ["", "Execution details" if tasks & OPERATIONS_TASKS else "Maintenance details"] + maintenance
    for task, stats in sorted(row.get("stats", {}).items()):
        lines += ["", TASK_NAMES.get(task, task)]
        lines.append(" · ".join(f"{label}: {number(stats.get(key))}" for key, label in
                     (("ok", "OK"), ("changed", "Changed"), ("failures", "Failed"),
                      ("unreachable", "Unreachable"), ("ignored", "Ignored"),
                      ("rescued", "Rescued"), ("skipped", "Skipped"))))
    return "\n".join(lines)


def report_view(ui, report, render_details):
    hosts, tasks = collect(report)
    ordered = ordered_hosts(hosts, tasks)
    errors = sum(row_issues(row, tasks)[0] == 0 for row in hosts.values())
    warnings = sum(row_issues(row, tasks)[0] == 1 for row in hosts.values())
    selected = 0
    title = display_title(report["title"])
    if report.get("target"):
        title += " | Target: " + report["target"]
    while True:
        h, w = ui.frame(title, "↑↓ PgUp/PgDn: select  Enter: host  D: details  Esc: back")
        if h < 13 or w < 32:
            ui.put(4, 2, "Enlarge the terminal.")
            ui.s.refresh()
            if ui.key() == "\x1b":
                return
            continue
        width = w - 5
        ui.put(3, 2, display_status(report["status"]) + " | " + duration(report) + " | " + local_time(report["finished"]))
        ui.put(4, 2, f"Hosts reported: {len(hosts)} | Errors: {errors} | Warnings: {warnings}")
        if "audit" in tasks:
            ui.put(5, 2, "APT: " + summary_value(hosts, "audit", "symulacja_upgrade") +
                   "/" + summary_value(hosts, "audit", "kandydaci") +
                   " | Security: " + summary_value(hosts, "audit", "ubuntu_security") +
                   " | HOLD: " + summary_value(hosts, "audit", "held_candidates"))
        elif "health" in tasks:
            ui.put(5, 2, "Base services and disks")
        else:
            ui.put(5, 2, "Enter: execution details" if tasks & (MAINTENANCE_TASKS | OPERATIONS_TASKS)
                   else "Ansible task recap (not package counts)")
        columns = table_columns(tasks, width)
        ui.put(6, 2, "Mail: " + display_delivery(report.get("delivery", {}).get("status", "Nie wysłano")))
        ui.put(7, 2, format_line([label for label, _ in columns], columns), ui.accent)
        first = 8
        count = max(1, h - first - 3)
        offset = min(max(0, selected - count + 1), max(0, len(ordered) - count))
        for index in range(offset, min(len(ordered), offset + count)):
            host, row = ordered[index]
            ui.put(first + index - offset, 2, host_line(host, row, tasks, columns),
                   ui.focus if index == selected else 0)
        if not ordered:
            ui.put(first, 2, "No results. D: execution details.")
        ui.put(h - 3, 2, (f"{selected + 1}/{len(ordered)} | ! = warning; ? = no data"
                         if ordered else "0 hosts") +
               (" | Enter: full metrics" if width < 68 else ""))
        ui.s.refresh()
        key = ui.key()
        if key == "\x1b":
            return
        if key in ("d", "D"):
            ui.message("Report details", render_details(report))
        elif key in ("\n", "\r", curses.KEY_ENTER) and ordered:
            host, row = ordered[selected]
            ui.message("Host details", host_detail(host, row, tasks))
        elif ordered:
            if key in (curses.KEY_UP, curses.KEY_BTAB):
                selected = max(0, selected - 1)
            elif key in (curses.KEY_DOWN, "\t"):
                selected = min(len(ordered) - 1, selected + 1)
            elif key == curses.KEY_PPAGE:
                selected = max(0, selected - count)
            elif key == curses.KEY_NPAGE:
                selected = min(len(ordered) - 1, selected + count)
            elif key == curses.KEY_HOME:
                selected = 0
            elif key == curses.KEY_END:
                selected = len(ordered) - 1
