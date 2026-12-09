"""Compact, email-safe presentation for stored Sakura Ansible reports."""
import datetime as dt
from html import escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def local_time(value):
    try:
        stamp = dt.datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            return value + " (strefa nieznana)"
        try:
            tz = ZoneInfo("Europe/Warsaw")
        except ZoneInfoNotFoundError:
            tz = dt.timezone.utc
        return stamp.astimezone(tz).strftime("%d.%m.%Y %H:%M:%S %Z")
    except (ValueError, TypeError):
        return "Brak danych"


def duration(report):
    try:
        seconds = int((dt.datetime.fromisoformat(report["finished"]) -
                       dt.datetime.fromisoformat(report["started"])).total_seconds())
        if seconds < 0:
            return "Brak danych"
        minutes, seconds = divmod(seconds, 60)
        return f"{minutes} min {seconds} s" if minutes else f"{seconds} s"
    except (ValueError, TypeError, KeyError):
        return "Brak danych"


def e(value):
    return escape(str(value), quote=True)


def number(value):
    return str(value) if type(value) is int and value >= 0 else "?"


TASK_NAMES = {"health": "Diagnostyka", "audit": "Audyt aktualizacji"}


def collect(report):
    hosts = {}
    tasks = set()
    for run in report["runs"]:
        task = run["task"]
        tasks.add(task)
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
            if kind in ("health", "audit"):
                row[kind] = event
            elif kind == "service":
                row.setdefault("services", []).append(event["status"])
            elif kind in ("failure", "unreachable"):
                label = TASK_NAMES.get(task, task)
                error = "niedostępny" if kind == "unreachable" else "błąd zadania"
                row.setdefault("errors", []).append(label + ": " + error)
    return hosts, tasks


def summary_value(hosts, field, key):
    values = [row.get(field, {}).get(key) for row in hosts.values()]
    if not values or any(type(v) is not int or v < 0 for v in values):
        return "?"
    return str(sum(values))


def disk_cell(health):
    if not health:
        return "Brak danych"
    value = health.get("root")
    if type(value) is not int or not 0 <= value <= 100:
        return "Brak danych"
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
        bad.append("brak pomiaru")
    return detail + ("<br>" + "<br>".join(e(value) for value in bad) if bad else "")


def audit_warning(audit):
    candidates = audit.get("kandydaci", 0)
    held = audit.get("held_candidates")
    # Unknown historical HOLD counts cannot prove that all candidates are held.
    all_held = type(held) is int and held == candidates
    return bool(audit.get("restart") or audit.get("ubuntu_security") or
                audit.get("symulacja_upgrade") or (candidates and not all_held))


def row_issues(row, tasks):
    errors = set(row.get("errors", []))
    for task, stats in row.get("stats", {}).items():
        for key, label in (("failures", "błędy"), ("unreachable", "niedostępny"),
                           ("ignored", "ignorowane błędy"), ("rescued", "zadania ratunkowe")):
            if stats.get(key):
                errors.add(TASK_NAMES.get(task, task) + ": " + label)
    missing = []
    for task in sorted(tasks):
        if task in TASK_NAMES and task not in row:
            missing.append(TASK_NAMES[task] + ": brak pomiaru")
    health = row.get("health", {})
    audit = row.get("audit", {})
    service_warning = ("health" in tasks and
                       (len({s.partition(": ")[0] for s in row.get("services", [])}) != 3 or
                        any(not s.endswith(": active") for s in row.get("services", []))))
    warning = bool(missing or health.get("warning") or service_warning or audit_warning(audit))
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
    return "<strong>TAK</strong>" if value is True else "Nie" if value is False else "?"


def fleet_table(hosts, tasks):
    columns = [("Serwer", 25)]
    if "health" in tasks:
        columns += [("Dysk /", 20), ("Usługi", 10)]
    if "audit" in tasks:
        columns += [("APT", 12), ("Security", 12), ("HOLD", 10), ("Restart", 11)]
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
            label = '<strong>BŁĄD · ' + label + '</strong>'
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


def report_html(report):
    hosts, tasks = collect(report)
    status = report["status"]
    color, bg = {"OK": ("#205b43", "#edf6ef"),
                 "OSTRZEŻENIE": ("#805000", "#fff4dd"),
                 "BŁĄD": ("#942c3d", "#fae9ed")}.get(status, ("#633047", "#f4eaf0"))
    sections = [
        '<!doctype html><html lang="pl"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1"></head>'
        '<body style="margin:0;padding:8px;background:#f3eef2;color:#29232a;'
        'font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:1.4">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tr><td align="center">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
        'style="max-width:820px;background:#ffffff;color:#29232a"><tr><td style="padding:12px">'
        '<p style="font-weight:bold;color:#8b3457;margin:0 0 4px">Sakura Ansible</p>'
        '<h1 style="font-size:22px;line-height:1.2;margin:0 0 4px">' + e(report["title"]) + '</h1>'
        '<p style="font-size:0.85em;color:#625661;margin:0 0 8px">' + e(local_time(report["finished"])) + '</p>'
        f'<p style="padding:6px 8px;background:{bg};color:{color};font-weight:bold;margin:0 0 8px">'
        + e(status) + ' · ' + e(duration(report)) + '</p>'
    ]
    completed = sum(run["rc"] == 0 and any(x["type"] == "stats" and x["hosts"] for x in run["events"])
                    for run in report["runs"])
    errors = sum(row_issues(row, tasks)[0] == 0 for row in hosts.values())
    warnings = sum(row_issues(row, tasks)[0] == 1 for row in hosts.values())
    sections.append('<p style="margin:0 0 5px"><strong>Hosty w wynikach: ' + str(len(hosts)) +
                    '</strong> · Błędy: ' + str(errors) + ' · Ostrzeżenia: ' + str(warnings) +
                    ' · Playbooki z kodem 0 i podsumowaniem: ' +
                    f'{completed}/{len(report["runs"])}</p>')
    if "audit" in tasks:
        restarts = [row.get("audit", {}).get("restart") for row in hosts.values()]
        required = str(sum(restarts)) if restarts and all(type(v) is bool for v in restarts) else "?"
        sections.append('<p style="margin:0 0 8px">APT: <strong>' +
                        summary_value(hosts, "audit", "symulacja_upgrade") +
                        '</strong> w symulacji / ' + summary_value(hosts, "audit", "kandydaci") +
                        ' kandydatów · Security: ' + summary_value(hosts, "audit", "ubuntu_security") +
                        ' · HOLD kandydatów: ' + summary_value(hosts, "audit", "held_candidates") +
                        ' · Restarty: ' + required + '</p>')
    if status == "BŁĄD":
        sections.append('<p style="margin:4px 0"><strong>Raport może być niepełny.</strong> '
                        'Liczba hostów dotyczy tylko zebranych wyników.</p>')
    for run in report["runs"]:
        if run["rc"] or run.get("note") or not any(x["type"] == "stats" and x["hosts"] for x in run["events"]):
            sections.append('<p style="margin:4px 0"><strong>' + e(TASK_NAMES.get(run["task"], run["task"])) +
                            ':</strong> kod ' + e(run["rc"]) + ' · ' +
                            e(run.get("note") or ("Brak podsumowania" if not any(
                                x["type"] == "stats" and x["hosts"] for x in run["events"]) else "Błąd wykonania")) +
                            '</p>')
    sections.append('<h2 style="font-size:16px;margin:12px 0 5px;color:#71344f">Serwery</h2>')
    sections.append(fleet_table(hosts, tasks) if hosts else '<p>Brak pomiarów.</p>')
    legend = ["! = ostrzeżenie; ? = brak danych."]
    if "health" in tasks:
        legend.append("Usługi: aktywne/sprawdzane (SSH, cron, journald), nie test aplikacji.")
    if "audit" in tasks:
        legend.append("APT: plan symulacji/kandydaci. Security: Ubuntu -security. HOLD: zablokowani kandydaci.")
    sections.append('<p style="font-size:0.82em;color:#625661;margin:9px 0 0">' +
                    e(" ".join(legend)) + '</p>'
                    '<p style="font-size:0.82em;color:#625661;margin:5px 0 0">'
                    'Szczegóły zadań i pomiarów: Historia raportów w Sakura Ansible. '
                    'Start: ' + e(local_time(report["started"])) + '</p>'
                    '</td></tr></table></td></tr></table></body></html>')
    return "".join(sections)
