"""Named, opt-in reporting schedules. Existing daily timer is independent."""
from sakura_lifecycle_lock import serialized, lifecycle_lock
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

from sakura_report_html import local_time

PREFIX = "sakura-ansible-job-"
KINDS = {"daily": "Daily report", "health": "Diagnostics", "audit": "Update audit"}
# Only diagnostics already exercised on the fleet; new and mutating playbooks remain manual.
from sakura_report_registry import REVIEWED_REPORTS
KINDS.update({filename: filename for filename in REVIEWED_REPORTS})

DAYS = {"daily": "*-*-*", "weekdays": "Mon..Fri *-*-*", "weekly": "Mon *-*-*"}
MARKER = "# Managed by Sakura Ansible\n"
IDENT = r"[a-f0-9]{12}"
TARGET = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}"


def profile_name(task):
    from sakura_custom_profiles import PROFILE_ID
    if isinstance(task, str) and re.fullmatch("profile-" + PROFILE_ID, task):
        return task[len("profile-"):]
    return None


def task_label(task):
    return "Profile: " + profile_name(task) if profile_name(task) else KINDS[task]


def validate(job):
    from sakura_console import valid_time
    if not re.fullmatch(IDENT, job["id"]):
        raise ValueError("Invalid job ID.")
    if (job["task"] not in KINDS and not profile_name(job["task"])) or job["frequency"] not in DAYS:
        raise ValueError("Invalid task or frequency.")
    if not re.fullmatch(TARGET, job["target"]):
        raise ValueError("Choose one inventory host or group.")
    if not 1 <= len(job["name"]) <= 64 or not job["name"].isprintable():
        raise ValueError("Job name must contain 1–64 printable characters.")
    valid_time(job["time"])
    return job


def job_path(store, ident):
    from sakura_console import private_dir
    if not re.fullmatch(IDENT, ident):
        raise ValueError("Invalid job ID.")
    return private_dir(store.base / "jobs") / (ident + ".json")


def load_job(store, ident):
    from sakura_console import private_read
    job = validate(private_read(job_path(store, ident)))
    if job["id"] != ident:
        raise ValueError("Job ID mismatch.")
    return job


def jobs(store):
    return [load_job(store, p.stem) for p in sorted(job_path(store, "000000000000").parent.glob("*.json"))]


def save_job(store, job):
    from sakura_console import atomic_json
    atomic_json(job_path(store, job["id"]), validate(job))


def inventory_command(store, *args):
    env = dict(os.environ, ANSIBLE_CONFIG=str(store.root / "ansible.cfg"),
               ANSIBLE_LOG_PATH="/dev/null", ANSIBLE_DEBUG="False", LC_ALL="C.UTF-8",
               PYTHONWARNINGS="ignore:DSA is deprecated and support will be removed in a future release")
    p = subprocess.run([*args], cwd=store.root, env=env, text=True,
                       capture_output=True, timeout=60)
    if p.returncode or p.stderr.strip():
        raise ValueError("Inventory validation failed. Check inventory and Vault.")
    return p.stdout


def inventory_targets(store):
    # Graph output contains names only, never host variables or secrets.
    output = inventory_command(store, "ansible-inventory", "-i", str(store.root / "inventory.ini"), "--graph")
    groups, hosts = set(), set()
    for line in output.splitlines():
        value = line.strip().rsplit("|--", 1)[-1]
        if value.startswith("@") and value.endswith(":"):
            name = value[1:-1]
            if re.fullmatch(TARGET, name):
                groups.add(name)
        elif re.fullmatch(TARGET, value):
            hosts.add(value)
    # Ansible patterns cannot distinguish a colliding host/group name.
    return sorted(groups - hosts), sorted(hosts - groups)


def selected_hosts(store, task, target):
    if profile_name(task):
        from sakura_report_profiles import schedule_plan
        return set(schedule_plan(store, profile_name(task), target)["expected_hosts"])
    if task not in KINDS or not re.fullmatch(TARGET, target):
        raise ValueError("Invalid task or inventory target.")
    groups, hosts = inventory_targets(store)
    if target not in groups + hosts:
        raise ValueError("Target no longer exists or is ambiguous.")

    def list_hosts(base):
        result = inventory_command(store, "ansible", base, "-i", str(store.root / "inventory.ini"),
                                   "--limit", target, "--list-hosts")
        lines = result.splitlines()
        match = re.fullmatch(r"\s*hosts \((\d+)\):\s*", lines[0]) if lines else None
        names = {line.strip() for line in lines[1:] if line.strip()}
        if not match or not names or len(names) != int(match[1]):
            raise ValueError("No matching hosts for this task.")
        return names

    if task in REVIEWED_REPORTS:
        from sakura_playbooks import manual_scope
        from sakura_parameters import effective_values, validate
        expected = manual_scope(store, task, target, "Run report")
        required = REVIEWED_REPORTS[task]
        if required:
            for host in sorted(expected):
                values = effective_values(store, host)
                for key in required:
                    if not values.get(key):
                        raise ValueError(f"{host}: configure {key} before scheduling.")
                    validate(key, values[key])
        return expected


    expected = list_hosts("all")
    bases = ("linux", "ubuntu") if task == "daily" else ("linux",) if task == "health" else ("ubuntu",)
    if any(list_hosts(base) != expected for base in bases):
        raise ValueError("Not every selected host supports this task. Select a compatible host or group.")
    return expected


def unit_name(job):
    return PREFIX + validate(job)["id"]


def timer_properties(unit):
    from sakura_console import systemctl
    p = systemctl("show", unit + ".timer",
                  "--property=LoadState,ActiveState,UnitFileState,NextElapseUSecRealtime",
                  check=False)
    props = dict(line.split("=", 1) for line in p.stdout.splitlines() if "=" in line)
    if p.returncode and props.get("LoadState") != "not-found":
        return {"error": (p.stderr.strip() or "systemd query failed")[:400]}
    return props


def next_local(value):
    if not value or value in ("n/a", "0"):
        return "Not scheduled"
    p = subprocess.run(["date", "-d", value, "+%s"], text=True,
                       capture_output=True, timeout=5, env=dict(os.environ, LC_ALL="C"))
    if p.returncode:
        return value
    return local_time(dt.datetime.fromtimestamp(int(p.stdout), dt.timezone.utc).isoformat())


def readable_status(unit):
    from sakura_console import systemctl
    props = timer_properties(unit)
    if "error" in props:
        return "Unavailable: " + props["error"]
    if props.get("LoadState") == "not-found":
        return "Not installed"
    service = systemctl("show", unit + ".service",
                        "--property=ActiveState,Result,ExecMainStatus,ExecMainStartTimestamp", check=False)
    state = dict(line.split("=", 1) for line in service.stdout.splitlines() if "=" in line)
    return "\n".join([
        "Schedule: " + ("Active" if props.get("ActiveState") == "active" else "Inactive"),
        "Start at boot: " + ("Enabled" if props.get("UnitFileState") == "enabled" else "Disabled"),
        "Next run: " + next_local(props.get("NextElapseUSecRealtime")),
        "Service: " + state.get("ActiveState", "unknown"),
        "Last start: " + next_local(state.get("ExecMainStartTimestamp")),
        "Last service result: " + (state.get("Result", "unknown") + " (exit " + state.get("ExecMainStatus", "?") + ")"
                                    if state.get("ExecMainStartTimestamp") not in (None, "", "n/a", "0") else "No recorded execution"),
    ])


def unit_paths(job):
    directory = Path.home() / ".config/systemd/user"
    unit = unit_name(job)
    paths = [directory / (unit + suffix) for suffix in (".service", ".timer")]
    from sakura_backup import directory as safe_directory, regular
    if directory.exists() or directory.is_symlink():
        safe_directory(directory)
    for path in paths:
        if path.is_symlink():
            raise ValueError("Refusing to overwrite an unmanaged unit.")
        if path.exists():
            with regular(path) as stream:
                if not stream.read(len(MARKER.encode())).startswith(MARKER.encode()):
                    raise ValueError("Refusing to overwrite an unmanaged unit.")
    return paths


def unit_text(store, job):
    from sakura_console import unit_quote, REPO
    validate(job)
    command = " ".join(unit_quote(v, True) for v in
                       [sys.executable, REPO / "sakura_console.py", "--root", store.root,
                        "--scheduled-job", job["id"]])
    return (
        MARKER + "[Unit]\nDescription=Sakura Ansible reporting job\n"
        "[Service]\nType=oneshot\nUMask=0077\nExecStart=" + command +
        "\nTimeoutStartSec=40min\n",
        MARKER + "[Unit]\nDescription=Sakura Ansible report schedule\n"
        "[Timer]\nOnCalendar=" + DAYS[job["frequency"]] + " " + job["time"] +
        ":00 Europe/Warsaw\nPersistent=true\n[Install]\nWantedBy=timers.target\n",
    )


def install_job(store, job):
    from sakura_console import atomic_text, systemctl
    service, timer = unit_paths(job)
    service.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    for path, content in zip((service, timer), unit_text(store, job)):
        atomic_text(path, content)
    systemctl("daemon-reload")



def run_job(store, job, unattended=False, confirmed_plan=None, *, wait_for_lock=0):
    name = profile_name(job["task"])
    extra = {"wait_for_lock": wait_for_lock} if wait_for_lock else {}
    if name:
        from sakura_report_profiles import execute
        return execute(store, name, job["target"], notify=True, job=job,
                       unattended=unattended, confirmed_plan=confirmed_plan, **extra)
    if wait_for_lock:
        extra["expected_job"] = job
    return store.run(job["task"], unattended=unattended, target=job["target"], title=job["name"], **extra)



@serialized
def enable_job(store, job):
    from sakura_custom_schedule import snapshot, current_units, activate
    profile = profile_name(job["task"])
    planned = None
    with store.lock():
        if load_job(store, job["id"]) != job:
            raise ValueError("Schedule changed before unattended test. Review and retry.")
        assert_disabled(job)
        tested = snapshot(store)
        previous = current_units(store, job)
        if previous[1] or previous[2]:
            raise ValueError("Disable the schedule before enabling it.")
        p = subprocess.run(["loginctl", "show-user", str(os.getuid()), "-p", "Linger", "--value"],
                           text=True, capture_output=True, timeout=10)
        if p.returncode or p.stdout.strip() != "yes":
            raise ValueError("Enable user linger before scheduling jobs.")
        if profile:
            from sakura_report_profiles import schedule_plan
            planned = schedule_plan(store, profile, job["target"])
            expected = set(planned["expected_hosts"])
        else:
            expected = selected_hosts(store, job["task"], job["target"])
    report = run_job(store, job, unattended=True, confirmed_plan=planned)
    if report["status"] not in ("OK", "OSTRZEŻENIE", "WARNING"):
        raise ValueError("Unattended test failed. See Report history.")
    if profile and (report.get("profile") != planned or len(report["runs"]) != len(planned["entries"])):
        raise ValueError("Unattended profile test did not match the reviewed plan.")
    if not profile:
        tasks = ["health", "audit"] if job["task"] == "daily" else [job["task"]]
        if [run["task"] for run in report["runs"]] != tasks:
            raise ValueError("Unattended test did not cover all scheduled checks.")
    for run in report["runs"]:
        found = [set(event["hosts"]) for event in run["events"] if event["type"] == "stats"]
        if run["rc"] != 0 or found != [expected]:
            raise ValueError("Unattended test did not cover exactly the selected hosts.")
    if profile and (len(report["assessment"]["checks"]) != len(expected) * len(planned["checks"]) or
                    any(c["measurement_status"] not in ("OK", "NA", "WARNING", "NOT_RECORDED") or
                        c["execution"] != "complete" for c in report["assessment"]["checks"])):
        raise ValueError("Unattended profile test has incomplete measurements. See Report history.")
    with store.lock():
        if (load_job(store, job["id"]) != job or
                selected_hosts(store, job["task"], job["target"]) != expected or
                snapshot(store) != tested or current_units(store, job) != previous):
            raise ValueError("Schedule, configuration or inventory changed during unattended test. Review and retry.")
        if profile and schedule_plan(store, profile, job["target"]) != planned:
            raise ValueError("Profile plan changed during unattended test.")
        assert_disabled(job)
        activate(store, job, previous)



def assert_disabled(job):
    props = timer_properties(unit_name(job))
    if "error" in props or (props.get("LoadState") != "not-found" and
                            (props.get("ActiveState") != "inactive" or props.get("UnitFileState") == "enabled")):
        raise ValueError("Disable the schedule before editing or deleting it.")


def playbook_choices():
    """Discover the same repository files that the runner uses.

    Keep the existing reporting task IDs for compatibility. Other files are
    visible, but are not executable by the reporting scheduler until reviewed.
    """
    from sakura_console import REPO, TASKS
    allowed = {filename: kind for kind, (_, filename) in TASKS.items()
               if filename and kind in KINDS}
    return [(path.name, allowed.get(path.name))
            for path in sorted((REPO / "playbooks").iterdir(), key=lambda p: p.name.casefold())
            if path.suffix.lower() in (".yml", ".yaml") and path.name.isprintable()
            and not path.is_symlink() and path.is_file()]


def choose_playbook(ui, previous=None):
    options = playbook_choices()
    # Existing custom daily jobs remain editable, without offering a synthetic
    # playbook to new jobs. The independent daily schedule is unchanged.
    if previous == "daily":
        options.insert(0, ("Daily report (combined, legacy)", "daily"))
    if not options:
        raise ValueError("No playbooks found in the repository.")
    labels = [filename if kind else filename + " [not schedulable]"
              for filename, kind in options]
    start = next((i for i, (_, kind) in enumerate(options)
                  if kind and kind == previous),
                 next((i for i, (_, kind) in enumerate(options) if kind), 0))
    while True:
        index = ui.menu("Playbook", labels, start=start,
                        hint="Select a playbook. Only reviewed reporting playbooks can be scheduled.")
        filename, task = options[index]
        if task:
            return task
        ui.message("Not schedulable", filename + "\nThis playbook has not been approved for the reporting scheduler.")
        start = index


def edit_job(ui, store, old=None, profile=None):
    old = old or {}
    groups, hosts = inventory_targets(store)
    targets = [("Group: " + x, x) for x in groups] + [("Host: " + x, x) for x in hosts]
    if not targets:
        raise ValueError("No selectable inventory targets.")
    name = ui.input("Job", "Name", old.get("name", ""))
    if profile is not None:
        task = "profile-" + profile
    elif profile_name(old.get("task")):
        task = old["task"]
    else:
        task = choose_playbook(ui, old.get("task"))
    target = targets[ui.menu("Target", [x[0] for x in targets],
                            start=next((i for i, x in enumerate(targets) if x[1] == old.get("target")), 0))][1]
    frequency = list(DAYS)[ui.menu("Frequency", ["Every day", "Monday–Friday", "Every Monday"],
                                  start=list(DAYS).index(old.get("frequency", "daily")))]
    when = ui.input("Schedule", "Time (Europe/Warsaw, HH:MM)", old.get("time", "07:00"))
    job = validate({"id": old.get("id", uuid.uuid4().hex[:12]), "name": name, "task": task,
                    "target": target, "frequency": frequency, "time": when})
    with lifecycle_lock(store), store.lock():
        if old:
            if load_job(store, old["id"]) != old:
                raise ValueError("Schedule changed during editing. Reopen it.")
            assert_disabled(old)
        if any(other["name"] == job["name"] and other["id"] != job["id"] for other in jobs(store)):
            raise ValueError("Task name already exists.")
        expected = selected_hosts(store, task, target)
        save_job(store, job)
    ui.message("Saved", f"Job saved for {len(expected)} host(s). Enable it when ready; no schedule was started.")


def schedule_label(unit):
    """Report the actual timer state, not the saved job definition."""
    try:
        props = timer_properties(unit)
    except (OSError, ValueError, subprocess.SubprocessError):
        return "Unknown"
    if "error" in props:
        return "Unknown"
    if props.get("LoadState") == "not-found":
        return "Disabled"
    if props.get("LoadState") != "loaded":
        return "Unknown"
    state = props.get("ActiveState")
    enabled = props.get("UnitFileState")
    if state == "active":
        return "Enabled" if enabled == "enabled" else "Active (not enabled)"
    if state == "inactive":
        if enabled == "enabled":
            return "Enabled (inactive)"
        if enabled in ("disabled", "masked", "static", "enabled-runtime", "masked-runtime"):
            return "Disabled"
    if state == "failed":
        return "Failed"
    return "Unknown"


def job_label(job):
    return (f'[{schedule_label(unit_name(job))}] {job["name"]} | '
            f'{job["target"]} | {job["frequency"]} {job["time"]}')


def jobs_ui(ui, store, show_report):
    from sakura_console import systemctl
    while True:
        items = jobs(store)
        index = ui.menu("Custom schedules", ["Add playbook job", "Add profile job"] +
                        [job_label(j) for j in items] + ["Back"])
        if index == 0:
            edit_job(ui, store)
            continue
        if index == 1:
            from sakura_report_profiles import definitions, SCHEDULE_ALLOWED
            names = [name for name, (_, checks) in definitions(store).items()
                     if set(checks) <= SCHEDULE_ALLOWED]
            if not names:
                ui.message("Profile schedules", "No approved profiles. Create a profile in Report history.")
                continue
            name = names[ui.menu("Choose report profile", names)]
            edit_job(ui, store, profile=name)
            continue
        if index > len(items) + 1:
            return
        job = items[index-2]
        unit = unit_name(job)
        action = ui.menu(job["name"], ["Run now", "Schedule status", "Enable schedule",
                                      "Disable schedule", "Edit job", "Delete job", "Back"],
                         hint=f'{task_label(job["task"])} | {job["target"]} | {job["time"]} Europe/Warsaw')
        if action == 0:
            selected_hosts(store, job["task"], job["target"])
            ui.busy("Running report...")
            show_report(ui, run_job(store, job))
        elif action == 1:
            ui.message("Schedule status", readable_status(unit))
        elif action == 2:
            ui.busy("Testing unattended access...")
            enable_job(store, job)
            ui.message("Schedule status", readable_status(unit))
        elif action == 3:
            with lifecycle_lock(store), store.lock():
                from sakura_custom_schedule import disable
                if load_job(store, job["id"]) != job:
                    raise ValueError("Schedule changed. Reopen it before disabling.")
                disable(store, job)
            ui.message("Schedule", "Disabled. A running report is not interrupted.")
        elif action == 4:
            assert_disabled(job)
            edit_job(ui, store, job)
        elif action == 5:
            assert_disabled(job)
            if ui.yes("Delete job", job["name"]):
                with lifecycle_lock(store), store.lock():
                    if load_job(store, job["id"]) != job:
                        raise ValueError("Schedule changed. Reopen it before deletion.")
                    assert_disabled(job)
                    from sakura_custom_schedule import current_units
                    current_units(store, job)
                    for path in unit_paths(job):
                        path.unlink(missing_ok=True)
                    systemctl("daemon-reload")
                    job_path(store, job["id"]).unlink()
                ui.message("Deleted", "Job deleted. Reports remain in history.")
