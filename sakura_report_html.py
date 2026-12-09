"""Email-safe HTML presentation for stored Sakura Ansible reports."""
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
    return str(value) if type(value) is int and value >= 0 else "Brak danych"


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
                row.setdefault("errors", []).append(
                    task + ": " + ("niedostępny" if kind == "unreachable" else "błąd zadania"))
    return hosts, tasks


def summary_value(hosts, field, key):
    # A missing measurement must not be presented as a zero.
    values = [row.get(field, {}).get(key) for row in hosts.values()]
    if not values or any(type(v) is not int or v < 0 for v in values):
        return "Brak pełnych danych"
    return str(sum(values))


def table(headers, rows):
    return ('<table width="100%" cellpadding="0" cellspacing="0" '
            'style="border-collapse:collapse;table-layout:fixed;font-size:14px;line-height:1.5">'
            '<thead><tr>' + ''.join(
                '<th scope="col" style="text-align:left;background:#f4eaf0;color:#633047;'
                'padding:9px 10px;border-bottom:1px solid #d5bdca;overflow-wrap:anywhere">'
                + e(h) + '</th>' for h in headers) +
            '</tr></thead><tbody>' + ''.join(
                '<tr>' + ''.join('<td style="vertical-align:top;padding:9px 10px;'
                                  'border-bottom:1px solid #ded5db;overflow-wrap:anywhere">'
                                  + cell + '</td>' for cell in row) + '</tr>' for row in rows) +
            '</tbody></table>')


def heading(title):
    return '<h2 style="font-size:17px;margin:26px 0 10px;color:#71344f">' + e(title) + '</h2>'


def disk_cell(health):
    if not health:
        return "Brak danych"
    value = health.get("root")
    if type(value) is not int or not 0 <= value <= 100:
        return "Brak danych"
    warn = health.get("warning") is True
    color = "#9a5700" if warn else "#8b3457"
    return (f'<strong style="color:{color}">{value}%'
            + (" · ostrzeżenie" if warn else "") + '</strong>'
            + '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
              'style="margin-top:5px;background:#eee6eb"><tr>'
            + (f'<td width="{value}%" height="6" bgcolor="{color}" style="font-size:1px">&nbsp;</td>' if value else "")
            + (f'<td width="{100-value}%" height="6" style="font-size:1px">&nbsp;</td>' if value < 100 else "")
            + '</tr></table>')


def report_html(report):
    hosts, tasks = collect(report)
    # A single-column layout with small tables works without media queries.
    status = report["status"]
    color, bg = {"OK": ("#205b43", "#edf6ef"),
                 "OSTRZEŻENIE": ("#805000", "#fff4dd"),
                 "BŁĄD": ("#942c3d", "#fae9ed")}.get(status, ("#633047", "#f4eaf0"))
    sections = [
        '<!doctype html><html lang="pl"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1"></head>'
        '<body style="margin:0;padding:12px;background:#f3eef2;color:#29232a;'
        'font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:1.5">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tr><td align="center">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
        'style="max-width:680px;background:#ffffff;color:#29232a"><tr><td style="padding:20px">'
        '<p style="font-size:14px;font-weight:bold;color:#8b3457;margin:0 0 12px">Sakura Ansible</p>'
        '<h1 style="font-size:25px;line-height:1.2;margin:0 0 8px">' + e(report["title"]) + '</h1>'
        '<p style="font-size:13px;color:#625661;margin:0 0 16px">' + e(local_time(report["finished"])) + '</p>'
        f'<p style="padding:12px;background:{bg};color:{color};font-weight:bold;margin:0 0 16px">'
        + e(status) + ' &nbsp;|&nbsp; ' + e(duration(report)) + '</p>'
    ]
    completed = sum(run["rc"] == 0 and any(x["type"] == "stats" for x in run["events"])
                    for run in report["runs"])
    summary = [("Hosty w wynikach", str(len(hosts))),
               ("Playbooki z kodem 0 i podsumowaniem", f'{completed}/{len(report["runs"])}')]
    if "audit" in tasks:
        summary += [("Kandydaci APT", summary_value(hosts, "audit", "kandydaci")),
                    ("Ubuntu security", summary_value(hosts, "audit", "ubuntu_security")),
                    ("Kandydaci objęci HOLD", summary_value(hosts, "audit", "held_candidates")),
                    ("Aktualizowane w symulacji", summary_value(hosts, "audit", "symulacja_upgrade"))]
        restarts = [row.get("audit", {}).get("restart") for row in hosts.values()]
        summary.append(("Wymagane restarty", str(sum(restarts)) if restarts and
                        all(type(v) is bool for v in restarts) else "Brak pełnych danych"))
    if report["status"] == "BŁĄD":
        sections.append('<p style="color:#942c3d"><strong>Raport może być niepełny.</strong> '
                        'Poniższe wartości dotyczą zebranych wyników.</p>')
    sections.append(table(["Podsumowanie", "Wynik"], [(e(k), e(v)) for k, v in summary]))

    notes = []
    for host, row in sorted(hosts.items()):
        health, audit = row.get("health", {}), row.get("audit", {})
        for error in row.get("errors", []):
            notes.append(f"{host}: {error}")
        if health.get("warning"):
            notes.append(f'{host}: ostrzeżenie o zajętości dysku ({health["root"]}%).')
        if audit.get("restart") is True:
            notes.append(f"{host}: wymagany restart systemu.")
        if audit.get("symulacja_upgrade", 0):
            notes.append(f'{host}: symulacja przewiduje {audit["symulacja_upgrade"]} aktualizacji.')
        if audit.get("ubuntu_security", 0):
            notes.append(f'{host}: kandydaci Ubuntu security: {audit["ubuntu_security"]}.')
        if audit.get("kandydaci", 0) and not audit.get("symulacja_upgrade", 0):
            notes.append(f'{host}: {audit["kandydaci"]} kandydatów APT, 0 aktualizacji w symulacji; sprawdź blokady lub odroczenia.')
        for service in row.get("services", []):
            if not service.endswith(": active"):
                notes.append(f"{host}: {service}")
        for task in sorted(tasks - set(row)):
            if task in ("health", "audit"):
                notes.append(f"{host}: brak pomiaru ({'diagnostyka' if task == 'health' else 'audyt'}).")
    for run in report["runs"]:
        if run["rc"] or run.get("note"):
            notes.append(f'{run["task"]}: kod wyjścia {run["rc"]}. ' + run.get("note", ""))
    sections.append(heading("Wymaga uwagi"))
    sections.append('<ul style="padding-left:20px;margin:0">' +
                    ''.join('<li style="margin:4px 0">' + e(note) + '</li>' for note in notes) +
                    '</ul>' if notes else '<p>Brak ostrzeżeń w zebranych wynikach.</p>')

    if "health" in tasks:
        sections.append(heading("Dyski i podstawowe usługi"))
        rows = []
        for host, row in sorted(hosts.items()):
            services = row.get("services", [])
            active = sum(s.endswith(": active") for s in services)
            detail = (f'{active}/{len(services)} aktywnych<br>' + '<br>'.join(e(s) for s in services)
                      if services else "Brak danych")
            rows.append((e(host), disk_cell(row.get("health")), detail))
        sections.append(table(["Serwer", "Dysk /", "Usługi"], rows) if rows else '<p>Brak pomiarów.</p>')

    if "audit" in tasks:
        sections.append(heading("Aktualizacje systemowe"))
        rows = []
        for host, row in sorted(hosts.items()):
            a = row.get("audit")
            if not a:
                rows.append((e(host), "Brak danych", "Brak danych"))
                continue
            rows.append((e(host),
                         'Kandydaci: <strong>' + number(a.get("kandydaci")) +
                         '</strong><br>Symulacja: ' + number(a.get("symulacja_upgrade")) +
                         '<br>Security: ' + number(a.get("ubuntu_security")),
                         'HOLD (łącznie): ' + number(a.get("hold")) +
                         '<br>HOLD wśród kandydatów: ' + number(a.get("held_candidates")) +
                         '<br>Restart: <strong>' + ("TAK" if a.get("restart") is True else
                                                    "NIE" if a.get("restart") is False else "Brak danych") + '</strong>'))
        sections.append(table(["Serwer", "APT", "Blokady i restart"], rows) if rows else '<p>Brak pomiarów.</p>')
        sections.append('<p style="font-size:12px;color:#625661">HOLD to liczba wszystkich jawnych blokad; '
                        'nie musi odpowiadać liczbie zablokowanych kandydatów. Symulacja apt-get upgrade '
                        'uwzględnia ograniczenia APT, w tym odroczenia. Ubuntu security obejmuje oficjalną '
                        'kieszeń -security, nie pełny wykaz poprawek. Starsze raporty mogą nie zawierać '
                        'liczby kandydatów objętych HOLD.</p>')

    sections.append(heading("Wyniki wykonania"))
    rows = []
    for run in report["runs"]:
        name = {"health": "Diagnostyka", "audit": "Audyt aktualizacji"}.get(run["task"], run["task"])
        summaries = [event["hosts"] for event in run["events"] if event["type"] == "stats"]
        if not summaries or not summaries[-1]:
            rows.append((e(name), "Brak podsumowania", "Kod: " + e(run["rc"])))
        else:
            for host, s in sorted(summaries[-1].items()):
                rows.append((e(name), e(host),
                             f'OK: {number(s.get("ok"))}<br>Błędy: {number(s.get("failures"))}'
                             f'<br>Niedostępne: {number(s.get("unreachable"))}'
                             f'<br>Ignorowane: {number(s.get("ignored"))}<br>Kod: {e(run["rc"])}'))
    sections.append(table(["Zadanie", "Serwer", "Wynik"], rows))
    sections.append('<p style="font-size:12px;color:#625661;margin:24px 0 0;border-top:1px solid #ded5db;padding-top:12px">'
                    'Start: ' + e(local_time(report["started"])) + '<br>'
                    'Raport zawiera wybrane dane, nie pełne logi. Stan podstawowych usług systemd nie potwierdza '
                    'gotowości aplikacji. Audyt nie instaluje pakietów.</p>'
                    '</td></tr></table></td></tr></table></body></html>')
    return "".join(sections)
