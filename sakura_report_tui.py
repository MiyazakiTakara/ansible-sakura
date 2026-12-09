"""Keyboard-driven fleet report; original measurements remain in history."""
import curses

from sakura_report_html import (
    collect, duration, local_time, number, ordered_hosts, row_issues,
    summary_value, TASK_NAMES,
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
    return "TAK" if value is True else "Nie" if value is False else "?"


def table_columns(tasks, width):
    # At narrow widths retain host selection and show metrics in its detail view.
    if width < 68:
        return [("Stan", 5), ("Serwer", width - 6)]
    columns = [("Stan", 5), ("Serwer", 14)]
    if "health" in tasks:
        columns += [("Dysk /", 16 if width >= 92 else 6), ("Usługi", 7)]
    if "audit" in tasks:
        columns += [("APT", 9), ("Security", 8), ("HOLD", 5), ("Restart", 7)]
    used = sum(n for _, n in columns) + len(columns) - 1
    if used > width:
        return [("Stan", 5), ("Serwer", width - 6)]
    columns[1] = ("Serwer", columns[1][1] + width - used)
    return columns


def format_line(values, columns):
    return " ".join(short(value, size).ljust(size) for value, (_, size) in zip(values, columns))


def host_line(host, row, tasks, columns):
    rank, _ = row_issues(row, tasks)
    audit = row.get("audit", {})
    values = {"Stan": ("BŁĄD", "UWAGA", "OK")[rank], "Serwer": host,
              "Dysk /": disk_value(row, dict(columns).get("Dysk /", 0) >= 16),
              "Usługi": services_value(row),
              "APT": (number(audit.get("symulacja_upgrade")) + "/" +
                      number(audit.get("kandydaci"))) if audit else "?",
              "Security": number(audit.get("ubuntu_security")),
              "HOLD": number(audit.get("held_candidates")),
              "Restart": restart_value(row)}
    return format_line([values[label] for label, _ in columns], columns)


def host_detail(host, row, tasks):
    rank, issues = row_issues(row, tasks)
    lines = [host + " | " + ("BŁĄD", "OSTRZEŻENIE", "OK")[rank]]
    if issues:
        lines += [""] + issues
    if "health" in tasks:
        lines += ["", "Dysk /: " + disk_value(row), "Usługi podstawowe: " + services_value(row)]
        lines.extend(sorted(set(row.get("services", []))))
    if "audit" in tasks:
        a = row.get("audit", {})
        lines += ["", "Aktualizacje",
                  "Kandydaci APT: " + number(a.get("kandydaci")),
                  "Plan symulacji: " + number(a.get("symulacja_upgrade")),
                  "Ubuntu security: " + number(a.get("ubuntu_security")),
                  "Wszystkie blokady HOLD: " + number(a.get("hold")),
                  "Kandydaci objęci HOLD: " + number(a.get("held_candidates")),
                  "Restart: " + restart_value(row)]
    for task, stats in sorted(row.get("stats", {}).items()):
        lines += ["", TASK_NAMES.get(task, task)]
        lines.append(" · ".join(f"{label}: {number(stats.get(key))}" for key, label in
                     (("ok", "OK"), ("changed", "Zmiany"), ("failures", "Błędy"),
                      ("unreachable", "Niedostępne"), ("ignored", "Ignorowane"),
                      ("rescued", "Ratunkowe"), ("skipped", "Pominięte"))))
    return "\n".join(lines)


def report_view(ui, report, render_details):
    hosts, tasks = collect(report)
    ordered = ordered_hosts(hosts, tasks)
    errors = sum(row_issues(row, tasks)[0] == 0 for row in hosts.values())
    warnings = sum(row_issues(row, tasks)[0] == 1 for row in hosts.values())
    selected = 0
    while True:
        h, w = ui.frame(report["title"], "↑↓ PgUp/PgDn: wybór  Enter: serwer  D: pełne dane  Esc: wróć")
        if h < 13 or w < 32:
            ui.put(4, 2, "Powiększ okno terminala.")
            ui.s.refresh()
            if ui.key() == "\x1b":
                return
            continue
        width = w - 5
        ui.put(3, 2, report["status"] + " | " + duration(report) + " | " + local_time(report["finished"]))
        ui.put(4, 2, f"Serwery w wynikach: {len(hosts)} | Błędy: {errors} | Ostrzeżenia: {warnings}")
        if "audit" in tasks:
            ui.put(5, 2, "APT: " + summary_value(hosts, "audit", "symulacja_upgrade") +
                   "/" + summary_value(hosts, "audit", "kandydaci") +
                   " | Security: " + summary_value(hosts, "audit", "ubuntu_security") +
                   " | HOLD: " + summary_value(hosts, "audit", "held_candidates"))
        else:
            ui.put(5, 2, "Usługi podstawowe i dyski")
        columns = table_columns(tasks, width)
        ui.put(6, 2, "Poczta: " + report.get("delivery", {}).get("status", "Nie wysłano"))
        ui.put(7, 2, format_line([label for label, _ in columns], columns), ui.accent)
        first = 8
        count = max(1, h - first - 3)
        offset = min(max(0, selected - count + 1), max(0, len(ordered) - count))
        for index in range(offset, min(len(ordered), offset + count)):
            host, row = ordered[index]
            ui.put(first + index - offset, 2, host_line(host, row, tasks, columns),
                   ui.focus if index == selected else 0)
        if not ordered:
            ui.put(first, 2, "Brak wyników. D: szczegóły wykonania.")
        ui.put(h - 3, 2, (f"{selected + 1}/{len(ordered)} | ! = uwaga; ? = brak danych"
                         if ordered else "0 serwerów") +
               (" | Enter: pełne metryki" if width < 68 else ""))
        ui.s.refresh()
        key = ui.key()
        if key == "\x1b":
            return
        if key in ("d", "D"):
            ui.message("Szczegóły raportu", render_details(report))
        elif key in ("\n", "\r", curses.KEY_ENTER) and ordered:
            host, row = ordered[selected]
            ui.message("Szczegóły serwera", host_detail(host, row, tasks))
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
