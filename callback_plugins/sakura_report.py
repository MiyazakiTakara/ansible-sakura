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
            name = "".join(c if c.isprintable() else " " for c in name)[:160]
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
        name = result._task.get_name()
        if name == "Raport":
            msg = data.get("msg")
            if isinstance(msg, dict):
                percent = str(msg.get("Zajetosc_root", ""))
                if re.fullmatch(r"\d{1,3}%", percent):
                    self.record({"type": "health", "host": host,
                                 "root": int(percent[:-1]),
                                 "warning": msg.get("Ostrzezenie") is True})
        elif name == "Zapis wyniku w pamieci Ansible":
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
        if result._task.get_name() == "Raport uslug":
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
