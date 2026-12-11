"""Ansible callback: record only selected report fields, never raw task output."""
import json
import os
import re
from ansible.plugins.callback import CallbackBase

DOCUMENTATION = '''
callback: sakura_report
type: aggregate
short_description: Selected Sakura Ansible report fields
requirements:
  - enabled in configuration
'''

# Legacy installed playbooks remain supported after a code-only upgrade.
TASK_LABELS = {
    "Diagnostyka serwerow Linux": "Linux server diagnostics",
    "Polaczenie": "Connection",
    "Czas dzialania": "Uptime",
    "Przestrzen dyskowa": "Disk space",
    "Pamiec": "Memory",
    "Zajetosc partycji root": "Root filesystem usage",
    "Walidacja pomiaru": "Validate measurement",
    "Raport": "Report",
    "Stan podstawowych uslug": "Core service status",
    "Raport uslug": "Service report",
    "Audyt aktualizacji Ubuntu": "Ubuntu update audit",
    "Sprawdz system": "Check operating system",
    "Odswiezenie indeksow APT": "Refresh APT indexes",
    "Pobranie informacji o aktualizacjach": "Retrieve update information",
    "Sprawdz odpowiedz API": "Validate API response",
    "Przetworzenie danych JSON": "Process JSON data",
    "Sprawdzenie koniecznosci restartu": "Check whether a reboot is required",
    "Raport aktualizacji": "Update report",
    "Aktualizacja wybranych pakietow Ubuntu": "Update selected Ubuntu packages",
    "Weryfikacja celu": "Validate target",
    "Walidacja nazw": "Validate package names",
    "Aktualizacja wybranych pakietow": "Update selected packages",
    "Wynik": "Result",
    "Restart wymagany": "Check reboot requirement",
    "Podsumowanie": "Summary",
    "Symulacja aktualizacji bezpieczenstwa Ubuntu": "Simulate Ubuntu security updates",
    "Symulacja zgodnie z konfiguracja unattended-upgrades hosta": "Simulate using the host unattended-upgrades configuration",
    "Aktualizacja pakietow Ubuntu z kontrola stanu": "Update Ubuntu packages with health checks",
    "Zweryfikuj blokady pakietow Wazuh i Zabbix": "Verify Wazuh and Zabbix package holds",
    "Sprawdz stan dpkg": "Check dpkg state",
    "Zapisz istniejace bledy uslug": "Capture existing service failures",
    "Zapisz dzialajace uslugi infrastruktury": "Capture running infrastructure services",
    "Wybierz uslugi do kontroli": "Select services to check",
    "Instalacja aktualizacji": "Install updates",
    "Kontrola po instalacji": "Post-installation checks",
    "Sprawdz ponownie dzialajace uslugi": "Recheck running services",
    "Sprawdz ponownie dpkg": "Recheck dpkg",
    "Sprawdz nowe bledy uslug": "Check for new service failures",
    "Szczegolowy audyt aktualizacji Ubuntu": "Detailed Ubuntu update audit",
    "Odswiezenie indeksow APT (bez instalacji pakietow)": "Refresh APT indexes (no package installation)",
    "Odczyt kandydatow APT i symulacja upgrade": "Read APT candidates and simulate upgrade",
    "Zapis wyniku w pamieci Ansible": "Store audit result in Ansible facts",
    "Szczegoly pakietow (opcjonalnie)": "Package details (optional)",
    "Zbiorcze podsumowanie wszystkich wybranych serwerow": "Summary of all selected servers",
    "Oznacz nieudane audyty jako blad": "Mark unsuccessful audits as failed",
    "Kontrolowane aktualizacje bezpieczenstwa Ubuntu": "Controlled Ubuntu security updates",
    "Weryfikacja systemu i zgody na instalacje": "Validate OS and installation approval",
    "Symulacja lub instalacja z jednorazowa polityka security": "Simulate or install using a temporary security policy",
    "Sprawdz wymagany restart": "Check reboot requirement",
    "Kontrolowany restart zdalnych serwerow Ubuntu": "Controlled reboot of remote Ubuntu servers",
    "Weryfikacja systemu": "Validate operating system",
    "Sprawdz znacznik restartu": "Check reboot-required marker",
    "Weryfikacja zgody i zdalnego celu": "Validate approval and remote target",
    "Restart i kontrola po restarcie": "Reboot and post-reboot checks",
    "Restart serwera": "Reboot server",
    "Potwierdz usuniecie znacznika restartu": "Confirm reboot-required marker was removed",
    "Sprawdz wynik restartu": "Validate reboot result",
}
SUMMARY_FIELDS = {
    "Restart_wykonany": "Reboot_performed",
    "Restart_wymagany_po": "Reboot_required_after",
    "Restart_wymagany_przed": "Reboot_required_before",
    "Czas_restartu_s": "Reboot_seconds",
    "Wymagany_restart": "Reboot_required",
    "Symulacja": "Preview",
    "Tryb": "Mode",
    "Bledy_uslug_po": "Failed_services_after",
    "Bledy_uslug_przed": "Failed_services_before",
    "Uslugi_kontrolowane": "Checked_services",
    "Zajetosc_root": "Root_usage",
    "Ostrzezenie": "Warning",
}


def display_task(name):
    return TASK_LABELS.get(name, name)


def summary_value(msg, legacy, default=None):
    english = SUMMARY_FIELDS[legacy]
    return msg.get(english, msg.get(legacy, default))


def package_event(msg):
    if not isinstance(msg, dict) or type(msg.get("preview")) is not bool:
        return None
    versions = msg.get("versions")
    if not isinstance(versions, dict):
        return None

    def valid_changes(items):
        if not isinstance(items, list):
            return False
        for item in items:
            if not isinstance(item, dict) or set(item) != {"name", "old", "new"}:
                return False
            if not isinstance(item["name"], str) or not re.fullmatch(
                    r"[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?", item["name"]):
                return False
            if item["old"] == item["new"]:
                return False
            for value in (item["old"], item["new"]):
                if value is not None and (not isinstance(value, str) or not re.fullmatch(
                        r"[A-Za-z0-9.+:~\-]+", value)):
                    return False
        return len({item["name"] for item in items}) == len(items)

    actual = versions.get("actual")
    planned = versions.get("planned")
    if not valid_changes(actual) or (planned is not None and not valid_changes(planned)):
        return None
    return {"preview": msg["preview"], "actual": actual, "planned": planned}


def maintenance_event(msg):
    if not isinstance(msg, dict):
        return None

    def boolean(key):
        value = summary_value(msg, key)
        return value if type(value) is bool else None

    def units(key):
        value = summary_value(msg, key)
        if isinstance(value, list) and all(
                isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9_.@:\\\-]+\.service", s)
                for s in value):
            return value
        return None

    reboot = boolean("Restart_wykonany")
    if reboot is not None:
        required = boolean("Restart_wymagany_po")
        before = boolean("Restart_wymagany_przed")
        if required is None or before is None:
            return None
        elapsed = summary_value(msg, "Czas_restartu_s")
        preview = None
    else:
        required = boolean("Wymagany_restart")
        if required is None:
            return None
        before = None
        elapsed = None
        preview = boolean("Symulacja")
        if preview is None:
            mode = summary_value(msg, "Tryb")
            if mode not in ("SYMULACJA", "INSTALACJA", "PREVIEW", "INSTALL"):
                return None
            preview = mode in ("SYMULACJA", "PREVIEW")

    failed_after = units("Bledy_uslug_po")
    checked = units("Uslugi_kontrolowane") if failed_after is not None and (
        reboot is True or (reboot is None and preview is False)) else None
    return {"preview": preview, "reboot_required": required,
            "reboot_required_before": before, "rebooted": reboot,
            "reboot_seconds": elapsed if type(elapsed) is int and elapsed >= 0 and reboot else None,
            "services_checked": checked, "failed_before": units("Bledy_uslug_przed"),
            "failed_after": failed_after}



def operations_event(msg):
    if not isinstance(msg, dict) or set(msg) != {"status", "metrics"}:
        return None
    if msg["status"] not in ("OK", "NA", "UNKNOWN", "WARNING", "ERROR"):
        return None
    metrics = msg["metrics"]
    if not isinstance(metrics, dict) or len(metrics) > 250:
        return None

    def safe_text(value, limit):
        return isinstance(value, str) and len(value) <= limit and all(
            c.isprintable() for c in value) and re.fullmatch(
                r"[A-Za-z0-9_./ @:+,%()\[\]*?~-]*", value) is not None

    def scalar(value):
        return (type(value) in (bool, int, float) and
                (type(value) is bool or -10**18 <= value <= 10**18)) or safe_text(value, 350)

    for key, value in metrics.items():
        if not safe_text(key, 350) or not key:
            return None
        if isinstance(value, list):
            if len(value) > 250 or not all(scalar(item) for item in value):
                return None
        elif not scalar(value):
            return None
    return {"status": msg["status"], "metrics": metrics}


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "sakura_report"
    CALLBACK_NEEDS_ENABLED = True

    def record(self, data):
        path = os.environ.get("SAKURA_REPORT_EVENTS")
        if path:
            with open(path, "a", encoding="utf-8") as stream:
                stream.write(json.dumps(data, ensure_ascii=False) + "\n")

    def v2_playbook_on_task_start(self, task, is_conditional):
        path = os.environ.get("SAKURA_PROGRESS_FILE")
        if not path:
            return
        self.progress_count = getattr(self, "progress_count", 0) + 1
        name = task.name
        if task.no_log or not isinstance(name, str) or not name or any(
                marker in name for marker in ("{{", "{%", "{#")):
            name = "Task details hidden"
        else:
            name = "".join(c if c.isprintable() else " " for c in display_task(name))[:160]
        try:
            with open(path + ".tmp", "w", encoding="utf-8") as stream:
                json.dump({"count": self.progress_count, "task": name}, stream)
            os.replace(path + ".tmp", path)
        except OSError:
            pass


    def v2_runner_on_ok(self, result):
        data = result._result
        if result._task.no_log or data.get("_ansible_no_log") or "censored" in data:
            return
        host = result._host.get_name()
        name = display_task(result._task.get_name())
        if name == "Sakura operations result":
            event = operations_event(data.get("msg"))
            if event is not None:
                self.record({"type": "operations", "host": host, **event})
        elif name == "Sakura package changes":
            event = package_event(data.get("msg"))
            if event is not None:
                self.record({"type": "package_delta", "host": host, **event})
        elif name == "Summary":
            event = maintenance_event(data.get("msg"))
            if event is not None:
                self.record({"type": "maintenance", "host": host, **event})
        if name == "Report":
            msg = data.get("msg")
            if isinstance(msg, dict):
                percent = str(summary_value(msg, "Zajetosc_root", ""))
                if re.fullmatch(r"\d{1,3}%", percent):
                    self.record({"type": "health", "host": host,
                                 "root": int(percent[:-1]),
                                 "warning": summary_value(msg, "Ostrzezenie") is True})
        elif name == "Store audit result in Ansible facts":
            audit = data.get("ansible_facts", {}).get("sakura_apt_audit", {})
            fields = ("kandydaci", "ubuntu_security", "symulacja_upgrade",
                      "symulacja_nieaktualizowane")
            if isinstance(audit, dict) and all(type(audit.get(k)) is int for k in fields):
                holds = audit.get("apt_hold", [])
                self.record({"type": "audit", "host": host,
                             **{k: audit[k] for k in fields},
                             "hold": len(holds) if isinstance(holds, list) else None,
                             "held_candidates": audit.get("held_candidates") if type(audit.get("held_candidates")) is int else None,
                             "restart": audit.get("restart") is True})

    def v2_runner_item_on_ok(self, result):
        if result._task.no_log or result._result.get("_ansible_no_log"):
            return
        if display_task(result._task.get_name()) == "Service report":
            msg = result._result.get("msg", "")
            if isinstance(msg, str) and re.fullmatch(
                    r"(ssh|sshd|cron|crond|systemd-journald): (active|inactive|failed|activating|deactivating|unknown)", msg):
                self.record({"type": "service", "host": result._host.get_name(), "status": msg})

    def v2_runner_on_failed(self, result, ignore_errors=False):
        self.record({"type": "failure", "host": result._host.get_name(),
                     "ignored": bool(ignore_errors)})

    def v2_runner_on_unreachable(self, result):
        self.record({"type": "unreachable", "host": result._host.get_name()})

    def v2_playbook_on_stats(self, stats):
        self.record({"type": "stats", "hosts": {
            host: {key: int(value) for key, value in stats.summarize(host).items()
                   if key in ("ok", "changed", "failures", "unreachable", "skipped", "rescued", "ignored")}
            for host in sorted(stats.processed)}})
