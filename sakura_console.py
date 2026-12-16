"""Local scheduling, reports and mail for Sakura Ansible."""
import argparse
import contextlib
import curses
import datetime as dt
from email.message import EmailMessage
import fcntl
import html
import json
import os
from pathlib import Path
import re
import shutil
import signal
import smtplib
import ssl
import stat
import subprocess
import time
import sys
import tempfile
import uuid

from sakura_report_html import (local_time, report_html, collect, row_issues, display_status,
                                display_title, display_delivery, maintenance_lines, MAINTENANCE_TASKS, PACKAGE_TASKS,
                                OPERATIONS_TASKS, operations_lines)
from sakura_report_tui import report_view
from sakura_jobs import jobs_ui, readable_status, load_job, selected_hosts, playbook_choices, REVIEWED_REPORTS
from sakura_playbooks import playbook_action
import sakura_smtp_vault as smtp_vault
import sakura_report_lifecycle as lifecycle
import sakura_report_link as report_link
import sakura_report_model as report_model
import sakura_report_publish as report_publish
import sakura_report_registry as report_registry
import sakura_report_rules as report_rules

REPO = Path(__file__).resolve().parent
TASKS = {
    "health": ("Diagnostics", "diagnostyka.yml"),
    "audit": ("Update audit", "aktualizacje-audyt-szczegolowy.yml"),
    "daily": ("Daily report", None),
}
TASKS.update({filename: (filename, filename) for filename in REVIEWED_REPORTS})
TABS = ("Servers", "Playbooks", "Schedules", "Report history", "Settings")
UNIT = "sakura-ansible-daily"
DEFAULTS = {"time": "06:30", "smtp_host": "", "smtp_port": 587,
            "smtp_tls": "starttls", "smtp_user": "", "smtp_password": "",
            "sender": "", "recipients": "", "ssh_key": "",
            "report_retention_days": 0, "report_keep_latest": 20, "smtp_auto_retry": False}


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    s = path.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
        raise ValueError("Directory must belong to the current user and have mode 700: " + str(path))
    return path


def private_read(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "r", encoding="utf-8") as f:
        s = os.fstat(f.fileno())
        if (not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid()
                or s.st_nlink != 1 or stat.S_IMODE(s.st_mode) != 0o600):
            raise ValueError("Unsafe file permissions or links: " + str(path))
        return json.load(f)


def atomic_text(path, value):
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(value)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def atomic_json(path, value):
    atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def valid_time(value):
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError("Time must use HH:MM (00:00–23:59).")
    return value


def recipients(value):
    values = [part.strip() for part in value.split(",")]
    if not values or any(not re.fullmatch(r"[^@\s,<>;]+@[^@\s,<>;]+\.[^@\s,<>;]+", v) for v in values):
        raise ValueError("Enter valid email addresses, separated by commas.")
    return values


def validate_mail(cfg):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", cfg["smtp_host"]):
        raise ValueError("Enter an SMTP hostname.")
    if not 1 <= int(cfg["smtp_port"]) <= 65535:
        raise ValueError("Invalid SMTP port.")
    if cfg["smtp_tls"] not in ("starttls", "ssl"):
        raise ValueError("TLS encryption is required.")
    if len(recipients(cfg["sender"])) != 1:
        raise ValueError("Enter one sender address.")
    recipients(cfg["recipients"])
    if cfg["smtp_user"] and not cfg["smtp_password"]:
        raise ValueError("SMTP password is missing.")


def send_mail(cfg, subject, body, html_body=None):
    validate_mail(cfg)
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = "Sakura Ansible <" + cfg["sender"] + ">"
    msg["To"] = ", ".join(recipients(cfg["recipients"]))
    msg.set_content(body)
    msg.add_alternative(html_body if html_body is not None else (
        '<html><body style="font-family:Arial,sans-serif;color:#29232a">'
        '<h1 style="font-size:22px;color:#8b3457">Sakura Ansible</h1>'
        '<pre style="font:14px/1.5 monospace;white-space:pre-wrap">'
        + html.escape(body) + '</pre></body></html>'), subtype="html")
    ctx = ssl.create_default_context()
    submitted = accepted = False
    try:
        if cfg["smtp_tls"] == "ssl":
            client = smtplib.SMTP_SSL(cfg["smtp_host"], int(cfg["smtp_port"]), timeout=20, context=ctx)
        else:
            client = smtplib.SMTP(cfg["smtp_host"], int(cfg["smtp_port"]), timeout=20)
        with client:
            if cfg["smtp_tls"] == "starttls":
                client.ehlo()
                client.starttls(context=ctx)
                client.ehlo()
            if cfg["smtp_user"]:
                client.login(cfg["smtp_user"], cfg["smtp_password"])
            submitted = True
            refused = client.send_message(msg)
            if refused:
                raise ValueError("Some recipients rejected the message.")
            accepted = True
    except (OSError, smtplib.SMTPException) as exc:
        if accepted:
            return
        if not submitted and not isinstance(exc, ssl.SSLError):
            transient = (isinstance(exc, smtplib.SMTPResponseException)
                         and 400 <= exc.smtp_code < 500)
            network = (isinstance(exc, OSError) and not isinstance(exc, smtplib.SMTPException))
            if transient or network or isinstance(exc, smtplib.SMTPServerDisconnected):
                raise lifecycle.RetryableMailError("SMTP failed before message submission.") from None
        raise


def render(report, *, compact=False, include_delivery=True, link=None):
    rows = ["Sakura Ansible | " + display_title(report["title"]),
            "Result: " + display_status(report["status"]),
            "Started: " + local_time(report["started"]), "Finished: " + local_time(report["finished"])]
    if include_delivery:
        rows.append("Mail: " + display_delivery(report.get("delivery", {}).get("status", "Unknown")))
    if report.get("target"):
        rows.append("Target: " + report["target"])
    if link:
        rows.append(report_link.LABEL + ": " + link)  # stage 10: only for a published report
    profile = report.get("profile")
    if profile:
        rows.append("Profile: " + profile["id"])
        rows.append(f'Planned executions: {len(profile["entries"])} | Skipped host/check pairs: {len(profile["skipped"])}')
        if profile["refreshes_apt_metadata"]:
            rows.append("APT metadata refresh only; no package installation.")
        if profile["uncovered_hosts"]:
            rows.append("No applicable checks: " + ", ".join(profile["uncovered_hosts"]))
        if not compact:
            rows.extend("Skipped: " + item["host"] + " | " + item["check"] + " | " + item["reason"]
                        for item in profile["skipped"])
    if "maintenance_attempted" in report:
        rows.append("Maintenance attempted: " + ("Yes" if report["maintenance_attempted"] else "No"))
    for run in report["runs"]:
        rows += ["", TASKS.get(run["task"], (run["task"], None))[0] + " | exit code: " + str(run["rc"])]
        for event in run["events"]:
            kind = event["type"]
            if kind == "health":
                rows.append(f'{event["host"]}: disk / {event["root"]}%'
                            + (" (warning)" if event["warning"] else ""))
            elif kind == "audit":
                rows.append(f'{event["host"]}: APT candidates {event["kandydaci"]}, '
                            f'Ubuntu security {event["ubuntu_security"]}, '
                            f'upgrade -s {event["symulacja_upgrade"]}, '
                            f'HOLD {event["hold"]}, held candidates '
                            f'{event.get("held_candidates") if event.get("held_candidates") is not None else "no data"}, '
                            f'reboot {"YES" if event["restart"] else "NO"}')
            elif kind == "service":
                rows.append(f'{event["host"]}: {event["status"]}')
            elif kind == "failure":
                rows.append(f'{event["host"]}: task failed'
                            + (" (ignored by playbook)" if event["ignored"] else ""))
            elif kind == "unreachable":
                rows.append(f'{event["host"]}: unreachable')
            elif kind == "stats":
                for host, s in event["hosts"].items():
                    rows.append(f'{host}: ok={s.get("ok",0)} changed={s.get("changed",0)} '
                                f'failed={s.get("failures",0)} unreachable={s.get("unreachable",0)} '
                                f'ignored={s.get("ignored",0)}')
        if run.get("note"):
            rows.append(run["note"])
    hosts, tasks = collect(report)
    for host, row in sorted(hosts.items()):
        details = [] if compact and profile else maintenance_lines(row, tasks) + operations_lines(row, tasks)
        if details:
            rows += ["", host + (" | Execution details" if tasks & OPERATIONS_TASKS else " | Maintenance details"), *details]
    rows += ["", "Report contains selected fields, not raw Ansible logs.",
             "Systemd status does not establish application readiness.",
             "Ubuntu security: candidates from the official -security pocket only."]
    return "\n".join(rows)


def run_status(runs, *, profile=None):
    if not runs:
        return "BŁĄD"
    for run in runs:
        summaries = [event["hosts"] for event in run["events"] if event["type"] == "stats"]
        if run["rc"] != 0 or len(summaries) != 1 or not summaries[0]:
            return "BŁĄD"
        if any(event["type"] in ("failure", "unreachable") for event in run["events"]):
            return "BŁĄD"
        if "expected_hosts" in run and set(run["expected_hosts"]) != set(summaries[0]):
            return "BŁĄD"
        if run["task"] in ("health", "audit"):
            measured = {e["host"] for e in run["events"] if e["type"] == run["task"]}
            if not set(summaries[0]).issubset(measured):
                return "BŁĄD"
        if run["task"] in MAINTENANCE_TASKS:
            required = ["maintenance"]
            if run["task"] in PACKAGE_TASKS:
                required.append("package_delta")
            for kind in required:
                measured = {e["host"] for e in run["events"] if e["type"] == kind}
                if not set(summaries[0]).issubset(measured):
                    return "BŁĄD"
        if run["task"] in OPERATIONS_TASKS:
            measured = [e["host"] for e in run["events"] if e["type"] == "operations"]
            if set(summaries[0]) != set(measured) or len(measured) != len(set(measured)):
                return "BŁĄD"
        for row in summaries[0].values():
            if any(row.get(key) for key in ("failures", "unreachable", "ignored", "rescued")):
                return "BŁĄD"
            if run["task"] not in ("health", "audit") and not row.get("ok"):
                return "BŁĄD"
    hosts, tasks = collect({"runs": runs, "profile": profile})
    ranks = [row_issues(row, tasks)[0] for row in hosts.values()]
    return "BŁĄD" if 0 in ranks else "OSTRZEŻENIE" if 1 in ranks else "OK"


def wait_with_progress(proc, path, progress, *, timeout=None):
    started = time.monotonic()
    count, task = 0, "Waiting for Ansible..."
    while True:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            count, task = data["count"], data["task"]
        except (OSError, ValueError, KeyError):
            pass
        try:
            progress(int(time.monotonic() - started), count, task)
        except curses.error:
            # A resize or terminal redraw must not interrupt a running playbook.
            pass
        try:
            remaining = None if timeout is None else timeout - (time.monotonic() - started)
            return proc.wait(timeout=0.5 if remaining is None else max(0, min(0.5, remaining)))
        except subprocess.TimeoutExpired:
            if timeout is not None and time.monotonic() - started >= timeout:
                raise
            continue





class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        if self.root == REPO or not (self.root / "inventory.ini").is_file():
            raise ValueError("An Ansible working directory with inventory.ini outside the repository is required.")
        self.base = private_dir(self.root / ".sakura-automation")
        self.history = private_dir(self.base / "reports")

    def raw_config(self):
        try:
            raw = private_read(self.base / "settings.json")
        except FileNotFoundError:
            return {}
        if not isinstance(raw, dict):
            raise ValueError("Invalid settings format.")
        return raw

    def config(self):
        return {**DEFAULTS, **smtp_vault.decode(self, self.raw_config())}

    def save(self, cfg):
        lifecycle.validate_policy({**DEFAULTS, **cfg})
        encoded = smtp_vault.encode(self, cfg, self.raw_config())
        atomic_json(self.base / "settings.json", encoded)

    @contextlib.contextmanager
    def lock(self, *, wait=0):
        private_dir(self.base)
        fd = os.open(self.base / "run.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
                raise ValueError("Unsafe controller runner lock.")
            deadline = time.monotonic() + wait
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise ValueError("Another Sakura Ansible job is running.") from None
                    time.sleep(min(0.25, max(0, deadline - time.monotonic())))
            yield
        finally:
            os.close(fd)

    def reports(self):
        return sorted(self.history.glob("*.json"), reverse=True)

    def load_report(self, path):
        return private_read(path)

    def deliver(self, path, report, cfg, *, retry=False):
        previous = report.get("delivery", {})
        attempts = previous["attempts"] + 1 if retry else 1
        identity = lifecycle.fingerprint(cfg)
        # A crash during SMTP submission must not trigger an automatic duplicate.
        report["delivery"] = {"status": "Błąd wysyłki: InterruptedAttempt", "at": now(),
                              "attempts": attempts, "fingerprint": identity, "retryable": False}
        atomic_json(path, report)
        # Stage 10: a link to the viewer when it is configured and this report was published.
        # It never stops the message; without it the message is exactly what it always was.
        link = report_link.report_url(self, report, path)
        try:
            send_mail(cfg, f'[Sakura Ansible] {display_status(report["status"])}: {display_title(report["title"])}',
                      render(report, compact=bool(report.get("profile")), include_delivery=False, link=link),
                      html_body=report_html(report, link=link))
            report["delivery"]["status"] = "Wysłano"
        except (ValueError, OSError, smtplib.SMTPException) as exc:
            report["delivery"]["status"] = "Błąd wysyłki: " + type(exc).__name__
            if isinstance(exc, lifecycle.RetryableMailError) and attempts < lifecycle.MAX_ATTEMPTS:
                report["delivery"]["retryable"] = True
                report["delivery"]["retry_after"] = (lifecycle.utcnow() + dt.timedelta(
                    seconds=lifecycle.DELAYS[attempts-1])).isoformat(timespec="seconds")
        report["delivery"]["at"] = now()
        atomic_json(path, report)
        return report["delivery"]["status"]

    def resend(self, path):
        with self.lock():
            report, _ = history_details(self, path)
            try:
                report_html(report)
            except HISTORY_ERRORS:
                raise ValueError("Unreadable report: " + path.name) from None
            return self.deliver(path, report, self.config())

    def run(self, task, unattended=False, target=None, title=None, *, wait_for_lock=0, progress=None, expected_job=None):
        if task not in TASKS:
            raise ValueError("Unknown task.")
        if task in REVIEWED_REPORTS and not target:
            raise ValueError("Reviewed diagnostic schedules require an explicit inventory target.")
        with self.lock(wait=wait_for_lock) if wait_for_lock else self.lock():
            if expected_job is not None:
                if (load_job(self, expected_job["id"]) != expected_job or
                        (task, target, title) != (expected_job["task"], expected_job["target"], expected_job["name"])):
                    raise ValueError("Schedule changed while waiting for execution. No checks executed.")
            started = now()
            cfg = self.config()
            runs = []
            names = ("health", "audit") if task == "daily" else (task,)
            try:
                expected = selected_hosts(self, task, target) if target else None
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                expected = None
                runs = [{"task": name, "rc": 1, "events": [],
                         "note": str(exc) if isinstance(exc, ValueError) else "Target validation failed: " + type(exc).__name__}
                        for name in names]
            if not runs:
                for name in names:
                    try:
                        kwargs = {"target": target} if target else {}
                        if progress is not None:
                            label = TASKS[name][1]
                            progress("Running " + label, 0, 0, "Waiting for Ansible...")
                            kwargs["progress"] = lambda elapsed, count, task: progress(
                                "Running " + label, elapsed, count, task)
                        result = self.run_one(name, cfg, unattended, **kwargs)
                        if expected is not None:
                            result["expected_hosts"] = sorted(expected)
                            found = {host for event in result["events"] if event["type"] == "stats"
                                     for host in event["hosts"]}
                            if found != expected:
                                result["rc"] = result["rc"] or 1
                                result["note"] = "Execution did not cover exactly the selected hosts."
                                for host in sorted(expected - found):
                                    result["events"].append({"type": "failure", "host": host, "ignored": False})
                        runs.append(result)
                    except (ValueError, OSError, subprocess.SubprocessError) as exc:
                        runs.append({"task": name, "rc": 1, "events": [],
                                     "note": "Unable to run: " + type(exc).__name__})
            report = {"title": title or TASKS[task][0], "target": target, "started": started,
                      "finished": now(), "runs": runs, "status": run_status(runs),
                      "delivery": {"status": "Nie wysłano"}}
            if progress is not None:
                progress("Saving report and handling email delivery")
            return self.save_report(report, cfg)

    def save_report(self, report, cfg):
        name = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:12]
        path = self.history / (name + ".json")
        report_model.stamp(report, name)
        report["assessment"] = report_rules.assessment(report)
        atomic_json(path, report)
        # Opt-in viewer publication; a no-op without publish.json, never blocks mail.
        report_publish.after_save(self, report)
        if cfg["smtp_host"]:
            self.deliver(path, report, cfg)
        return report

    def run_one(self, name, cfg, unattended, target=None, *, playbook=None, extra_args=(), progress=None, timeout=None):
        if timeout is not None and (progress is not None or not 1 <= timeout <= 3600 or
                (playbook is None and (name not in REVIEWED_REPORTS and name != "health" or not target or timeout > 900))):
            raise ValueError("Invalid execution timeout.")
        if playbook is not None:
            if unattended or not target or playbook not in dict(playbook_choices()):
                raise ValueError("Manual execution requires a repository playbook and an explicit target.")
        elif extra_args:
            raise ValueError("Extra arguments are not allowed for scheduled reporting.")
        if playbook is None and name in REVIEWED_REPORTS:
            if not target or dict(playbook_choices()).get(name) != name:
                raise ValueError("Reviewed diagnostic requires an existing approved playbook and target.")
        with tempfile.TemporaryDirectory(dir=self.base) as tmp:
            events_file = Path(tmp) / "events.jsonl"
            events_file.touch(mode=0o600)
            env = dict(os.environ)
            env.update({"ANSIBLE_CONFIG": str(self.root / "ansible.cfg"),
                        "ANSIBLE_CALLBACK_PLUGINS": str(REPO / "callback_plugins"),
                        "ANSIBLE_CALLBACKS_ENABLED": "sakura_report",
                        "ANSIBLE_STDOUT_CALLBACK": "default",
                        "ANSIBLE_HOST_KEY_CHECKING": "True",
                        "ANSIBLE_LOG_PATH": "/dev/null",
                        "SAKURA_REPORT_EVENTS": str(events_file)})
            env.pop("SAKURA_PROGRESS_FILE", None)
            progress_file = Path(tmp) / "progress.json"
            if progress is not None:
                env["SAKURA_PROGRESS_FILE"] = str(progress_file)
            exe = shutil.which("ansible-playbook")
            if not exe:
                raise ValueError("ansible-playbook not found.")
            filename = TASKS[name][1] if playbook is None else playbook
            args = [exe, "-i", str(self.root / "inventory.ini"),
                    str(REPO / "playbooks" / filename)]
            if target:
                args += ["--limit", target]
            if playbook is not None:
                args += list(extra_args)
            elif name in REVIEWED_REPORTS:
                args += ["-e", json.dumps({"sakura_apply": False, "allow_production": False})]
            if unattended:
                key = check_key(cfg)
                from sakura_ssh_access import unattended_args, unattended_env
                env = unattended_env(env)
                args += unattended_args(key)
            started = now()
            proc = subprocess.Popen(args, cwd=self.root, env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    start_new_session=True)
            note = ""
            try:
                rc = (wait_with_progress(proc, progress_file, progress, timeout=900 if playbook is None else None)
                      if progress is not None else proc.wait(timeout=900 if playbook is None and timeout is None else timeout))
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                rc = 124
                note = "Job timed out or was interrupted."
            events = [json.loads(line) for line in events_file.read_text().splitlines()]
            events, rejected = report_registry.adapt_events(filename, events)
            if rejected:
                rc = rc or 1
                note = (note + " " if note else "") + "Report measurement contract rejected " + str(rejected) + " event(s)."
            return {"task": name, "playbook": filename, "started": started, "finished": now(),
                    "metric_contract_version": report_registry.VERSION,
                    "rc": rc, "events": events, "note": note}


def check_key(cfg):
    if not cfg["ssh_key"]:
        raise ValueError("Configure a dedicated unattended SSH key.")
    key = Path(cfg["ssh_key"]).expanduser()
    if not key.is_absolute():
        raise ValueError("Key path must be absolute.")
    s = key.lstat()
    if (not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid()
            or s.st_nlink != 1 or stat.S_IMODE(s.st_mode) != 0o600):
        raise ValueError("Key must be a single-link regular file owned by the user with mode 600.")
    p = subprocess.run(["ssh-keygen", "-y", "-P", "", "-f", str(key)],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=10)
    if p.returncode:
        raise ValueError("Key is encrypted or invalid. Use a separate automation key.")
    return key


def systemctl(*args, check=True):
    p = subprocess.run(["systemctl", "--user", *args], text=True,
                       capture_output=True, timeout=30, env=dict(os.environ, LC_ALL="C"))
    if check and p.returncode:
        detail = (p.stderr.strip() or p.stdout.strip() or "no error message")[:1500]
        raise ValueError("systemctl --user " + " ".join(args) + f" (exit code {p.returncode}):\n" + detail)
    return p


def timer_status():
    return readable_status(UNIT)


def unit_quote(value, exec_arg=False):
    value = str(value)
    if any(ord(c) < 32 for c in value):
        raise ValueError("Invalid character in path.")
    value = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    if exec_arg:
        value = value.replace("$", "$$")
    return '"' + value + '"'


def daily_unit_text(store, cfg):
    when = valid_time(cfg["time"])
    marker = "# Managed by Sakura Ansible\n"
    command = " ".join(unit_quote(v, True) for v in
                       [sys.executable, REPO / "sakura_console.py", "--root", store.root, "--scheduled"])
    return (
        marker + "[Unit]\nDescription=Sakura Ansible daily report\n"
        "[Service]\nType=oneshot\nUMask=0077\nExecStart=" + command +
        "\nTimeoutStartSec=40min\n",
        marker + "[Unit]\nDescription=Sakura Ansible daily schedule\n"
        "[Timer]\nOnCalendar=*-*-* " + when + ":00 Europe/Warsaw\n"
        "Persistent=true\n[Install]\nWantedBy=timers.target\n",
    )


def install_timer(store, cfg):
    directory = Path.home() / ".config/systemd/user"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    for path in (directory / (UNIT + ".service"), directory / (UNIT + ".timer")):
        if path.is_symlink() or (path.exists() and not path.read_text().startswith("# Managed by Sakura Ansible\n")):
            raise ValueError("Refusing to overwrite an unmanaged systemd unit: " + str(path))
    for suffix, content in zip((".service", ".timer"), daily_unit_text(store, cfg)):
        atomic_text(directory / (UNIT + suffix), content)
    systemctl("daemon-reload")


def enable_timer(store, progress=None):
    from sakura_daily_schedule import enable
    enable(store, **({"progress": progress} if progress is not None else {}))


def schedule_progress(ui, title):
    def draw(stage, elapsed=None, count=0, task=""):
        try:
            h, w = ui.frame(title, "Waiting for operation to finish.")
            if h < 10 or w < 32:
                ui.put(3, 2, "Enlarge the terminal.")
            else:
                import textwrap
                lines = textwrap.wrap(stage, w-5)
                if elapsed is not None:
                    lines += [f"Elapsed: {elapsed // 60:02d}:{elapsed % 60:02d} | Tasks: {count}"]
                    lines += textwrap.wrap("Last: " + task, w-5)
                for index, line in enumerate(lines[:h-6]):
                    ui.put(3+index, 2, line)
            ui.s.refresh()
        except curses.error:
            pass
    return draw

def schedule_options(cfg):
    return ["Run daily report now", "Run diagnostics now", "Run update audit now",
            "Daily report time: " + cfg["time"],
            "Daily schedule status", "Enable / apply daily schedule", "Disable daily schedule",
            "Custom schedules"]


def schedule_action(ui, store, index):
    cfg = store.config()
    if index < 3:
        task = ("daily", "health", "audit")[index]
        scopes = ("Diagnostics: linux group; update audit: ubuntu group.",
                  "Diagnostics: linux group.", "Update audit: ubuntu group.")
        detail = scopes[index] + ("\nAPT metadata may be refreshed; no packages will be installed." if index != 1 else "")
        detail += "\nReport saved locally. " + ("Email sent through configured SMTP." if cfg["smtp_host"] else "Email not configured.")
        if not ui.yes("Review report execution", detail):
            return
        report = store.run(task, progress=schedule_progress(ui, "Running report"))
        report_view(ui, report, render)
    elif index == 3:
        cfg["time"] = valid_time(ui.input("Schedules", "Time (Europe/Warsaw, HH:MM)", cfg["time"]))
        store.save(cfg)
        ui.message("Saved", "Time saved. Select Enable / apply daily schedule to apply it.")
    elif index == 4:
        ui.message("Schedule status", timer_status())
    elif index == 5:
        enable_timer(store, progress=schedule_progress(ui, "Enable daily schedule"))
        ui.message("Schedules", timer_status())
    elif index == 6:
        from sakura_daily_schedule import disable
        disable(store)
        ui.message("Schedules", "Timer disabled. Running jobs are not interrupted.")
    elif index == 7:
        jobs_ui(ui, store, lambda screen, report: report_view(screen, report, render))


HISTORY_ERRORS = (ValueError, TypeError, KeyError, AttributeError, IndexError, OSError,
                  OverflowError, RecursionError)


def read_history_report(store, path):
    """Check the minimum historical report envelope without rewriting it."""
    try:
        report = store.load_report(path)
        if not isinstance(report, dict):
            raise ValueError()
        for key in ("title", "status", "started", "finished"):
            if not isinstance(report[key], str) or not report[key]:
                raise ValueError()
        for key in ("started", "finished"):
            dt.datetime.fromisoformat(report[key])
        if not isinstance(report["delivery"]["status"], str):
            raise ValueError()
        if not isinstance(report["runs"], list):
            raise ValueError()
        for run in report["runs"]:
            if (not isinstance(run["task"], str) or type(run["rc"]) is not int
                    or not isinstance(run["events"], list)):
                raise ValueError()
            for event in run["events"]:
                if not isinstance(event, dict) or not isinstance(event["type"], str):
                    raise ValueError()
        return report
    except HISTORY_ERRORS:
        raise ValueError("Unreadable report: " + path.name) from None


def report_label(report, *, finished=False):
    stamp = local_time(report["finished"])
    return (stamp + " | " + display_title(report["title"])
            + " | " + display_status(report["status"]) + " | "
            + display_delivery(report["delivery"]["status"]))


def history_entry(store, path, *, finished=False):
    try:
        return report_label(read_history_report(store, path), finished=finished), True
    except HISTORY_ERRORS:
        return "Unreadable report: " + path.name, False


def history_details(store, path):
    try:
        report = read_history_report(store, path)
        details = render(report)
        return report, details
    except HISTORY_ERRORS:
        raise ValueError("Unreadable report: " + path.name) from None


def history_action(ui, store, path):
    try:
        report, details = history_details(store, path)
    except ValueError as exc:
        ui.message("Report unavailable", str(exc) + "\nThe file has not been changed.")
        return
    action = ui.menu(display_title(report["title"]), ["View report", "Resend by email", "Technical details", "Back"],
                     hint=display_status(report["status"]) + " | " + display_delivery(report["delivery"]["status"]))
    if action == 0:
        try:
            report_view(ui, report, lambda _: details)
        except HISTORY_ERRORS:
            ui.message("Report unavailable", "Unreadable report: " + path.name + "\nThe file has not been changed.")
    elif action == 1:
        cfg = store.config()
        validate_mail(cfg)
        if ui.yes("Resend report", "Recipients: " + cfg["recipients"]):
            ui.busy("Sending saved report...")
            try:
                status = store.resend(path)
            except ValueError as exc:
                ui.message("Mail", str(exc))
            else:
                ui.message("Mail", display_delivery(status))
    elif action == 2:
        ui.message("Technical details", details)

def settings_options(cfg):
    return ["Email / SMTP: " + ("configured" if cfg["smtp_host"] else "not configured"),
            "Send test email",
            "Automation SSH key: " + ("configured" if cfg["ssh_key"] else "not configured"),
            "Report directory", "Playbook parameters", "Controller backups"]


def settings_action(ui, store, i):
    cfg = store.config()
    if i == 0:
        cfg["smtp_host"] = ui.input("SMTP", "SMTP server", cfg["smtp_host"])
        cfg["smtp_tls"] = ("starttls", "ssl")[ui.menu("SMTP", ["STARTTLS", "TLS (SSL)"],
                                                       start=int(cfg["smtp_tls"] == "ssl"))]
        cfg["smtp_port"] = int(ui.input("SMTP", "Port", str(cfg["smtp_port"])))
        old_user = cfg["smtp_user"]
        cfg["smtp_user"] = ui.input("SMTP", "Username (blank: no authentication)", old_user)
        if cfg["smtp_user"]:
            label = "Password (blank: keep current)" if old_user == cfg["smtp_user"] else "Password for new account"
            pw = ui.input("SMTP", label, secret=True)
            cfg["smtp_password"] = pw or (cfg["smtp_password"] if old_user == cfg["smtp_user"] else "")
        else:
            cfg["smtp_password"] = ""
        cfg["sender"] = ui.input("SMTP", "Sender address", cfg["sender"])
        cfg["recipients"] = ui.input("SMTP", "Recipients, comma-separated", cfg["recipients"])
        validate_mail(cfg)
        store.save(cfg)
        ui.message("SMTP", "Saved locally. Send a test email to verify.")
    elif i == 1:
        validate_mail(cfg)
        ui.busy("Sending test email...")
        try:
            send_mail(cfg, "[Sakura Ansible] Mail test", "Sakura Ansible: SMTP connection test.")
            ui.message("SMTP", "SMTP server accepted the message. Check your inbox.")
        except (OSError, smtplib.SMTPException, ValueError) as exc:
            ui.message("SMTP", "Delivery failed: " + type(exc).__name__)
    elif i == 2:
        value = ui.input("Automation", "Dedicated SSH key path (blank: clear setting)", cfg["ssh_key"])
        cfg["ssh_key"] = str(Path(value).expanduser()) if value else ""
        if value:
            check_key(cfg)
        store.save(cfg)
        ui.message("Automation", "Saved. Existing SSH key was not modified.")
    elif i == 3:
        ui.message("Reports", str(store.history) + "\nJSON files are stored locally.")
    elif i == 4:
        from sakura_parameters import parameters_ui
        parameters_ui(ui, store)
    elif i == 5:
        from sakura_backup_tui import backup_ui
        backup_ui(ui, store)


def tab_menu(ui, active, selected, options, hint):
    """Top-level navigation; submenus retain the existing keyboard controls."""
    while True:
        h, w = ui.frame("", "←→: tabs   ↑↓: select   Enter: open   Esc: exit")
        if h < 10 or w < 32:
            ui.put(4, 2, "Enlarge the terminal.")
            ui.s.refresh()
            if ui.key() == "\x1b":
                return active, selected, False
            continue
        labels = TABS if w >= 67 else ("Servers", "Playbooks", "Jobs", "Reports", "Settings")
        if w >= sum(len(label) + 3 for label in labels) + 2:
            x = 2
            for i, label in enumerate(labels):
                ui.put(2, x, " " + label + " ", ui.focus if i == active else 0)
                x += len(label) + 3
        else:
            ui.put(2, 2, f"< {active+1}/{len(TABS)} {TABS[active]} >", ui.focus)
        ui.put(3, 2, hint)
        first = 5
        count = max(1, h - first - 3)
        offset = min(max(0, selected-count+1), max(0, len(options)-count))
        for i in range(offset, min(len(options), offset+count)):
            ui.put(first+i-offset, 2, ("> " if i == selected else "  ") + options[i],
                   ui.focus if i == selected else 0)
        ui.put(h-3, 2, f"{selected+1} / {len(options)}")
        ui.s.refresh()
        key = ui.key()
        if key in (curses.KEY_LEFT, curses.KEY_RIGHT):
            return (active + (-1 if key == curses.KEY_LEFT else 1)) % len(TABS), 0, None
        if key in (curses.KEY_UP, curses.KEY_BTAB):
            selected = (selected-1) % len(options)
        elif key in (curses.KEY_DOWN, "\t"):
            selected = (selected+1) % len(options)
        elif key == curses.KEY_HOME:
            selected = 0
        elif key == curses.KEY_END:
            selected = len(options)-1
        elif key in ("\n", "\r", curses.KEY_ENTER):
            return active, selected, True
        elif key == "\x1b":
            return active, selected, False


def console(ui, root, server_actions, server_options, count_hosts, cancel):
    active = selected = 0
    while True:
        try:
            paths = []
            playbooks = []
            config_error = False
            tab = TABS[active]
            if tab == "Servers":
                options = server_options
                hint = f"Inventory: {count_hosts()} hosts"
            else:
                store = Store(root)

                if tab == "Playbooks":
                    playbooks = [filename for filename, _ in playbook_choices()]
                    options = playbooks or ["No playbooks found"]
                    hint = "Select a playbook for a manual run. No schedule is created."
                elif tab == "Schedules":
                    try:
                        options = schedule_options(store.config())
                        hint = "Scheduled diagnostics and audits. No installs or reboots."
                    except (ValueError, OSError, TypeError, KeyError, subprocess.SubprocessError):
                        config_error = True
                        options = ["Configuration unavailable"]
                        hint = "Check settings and Vault; other tabs remain available."
                elif tab == "Report history":
                    paths = store.reports()
                    entries = [history_entry(store, p) for p in paths]
                    options = ["Report profiles"] + [label for label, _ in entries]
                    unreadable = sum(not ok for _, ok in entries)
                    hint = f"Saved reports: {len(paths)} | Unreadable: {unreadable}"
                else:
                    try:
                        options = settings_options(store.config())
                        hint = "Local configuration, outside the repository."
                    except (ValueError, OSError, TypeError, KeyError, subprocess.SubprocessError):
                        config_error = True
                        options = ["Configuration unavailable"]
                        hint = "Check settings and Vault; other tabs remain available."
            selected = min(selected, len(options)-1)
            active, selected, enter = tab_menu(ui, active, selected, options, hint)
            if enter is False:
                return
            if enter is None:
                continue
            if config_error:
                ui.message("Configuration unavailable", "Check local settings and Vault access before retrying. Other tabs remain available.")
                continue
            if tab == "Servers":
                if selected == len(server_actions):
                    return
                if selected == 0:
                    server_actions[selected](ui)
                else:
                    with Store(root).lock():
                        server_actions[selected](ui)
            elif tab == "Playbooks":
                if playbooks:
                    from sakura_parameters import PLAYBOOK_FIELDS, parameters_ui
                    filename = playbooks[selected]
                    action = 0
                    if filename in PLAYBOOK_FIELDS:
                        action = ui.menu(filename, ["Run playbook", "Configure parameters", "Back"])
                    if action == 0:
                        playbook_action(ui, store, filename,
                                        lambda screen, report: report_view(screen, report, render))
                    elif action == 1:
                        parameters_ui(ui, store, filename)
                else:
                    ui.message("Playbooks", "Add a trusted YAML playbook to the repository's playbooks directory.")
            elif tab == "Schedules":
                if selected == 3:
                    with store.lock():
                        schedule_action(ui, store, selected)
                else:
                    schedule_action(ui, store, selected)
            elif tab == "Report history":
                if selected == 0:
                    from sakura_profiles_tui import profiles_ui
                    profiles_ui(ui, store, lambda screen, report: report_view(screen, report, render))
                else:
                    history_action(ui, store, paths[selected - 1])
            else:
                if selected in (0, 2):
                    with store.lock():
                        settings_action(ui, store, selected)
                else:
                    settings_action(ui, store, selected)
        except (cancel, KeyboardInterrupt):
            pass
        except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError) as exc:
            ui.message("Error", str(exc))
            active = selected = 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--scheduled", action="store_true")
    group.add_argument("--scheduled-job")
    group.add_argument("--run", choices=TASKS)
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error("Run as the Ansible user, without sudo.")
    store = Store(args.root)
    if args.scheduled_job:
        job = load_job(store, args.scheduled_job)
        from sakura_jobs import run_job
        report = run_job(store, job, unattended=True, wait_for_lock=90)
    else:
        report = store.run("daily" if args.scheduled else args.run, unattended=args.scheduled,
                           wait_for_lock=90 if args.scheduled else 0)
    print(display_title(report["title"]), display_status(report["status"]), display_delivery(report["delivery"]["status"]))
    if args.scheduled or args.scheduled_job:
        try:
            lifecycle.maintain(store, wait_for_lock=90)
        except (ValueError, OSError, subprocess.SubprocessError):
            print("Housekeeping failed; saved report retained. Run sakura housekeeping status.", file=sys.stderr)
            return 1
    return 1 if report["status"] == "BŁĄD" or report["delivery"]["status"].startswith("Błąd") else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print("Sakura Ansible:", str(exc), file=sys.stderr)
        sys.exit(1)
