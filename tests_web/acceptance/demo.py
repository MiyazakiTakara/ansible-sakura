"""Stage 9a: a typical new playbook, added the way a playbook author adds one (issue #41).

Everything the "new playbook" consists of lives in this package:

- ``sakura-demo-metrics.yml``: the playbook (test-only, so it is not in ``playbooks/``);
- this module: its registry entry (fields, a path pattern, the ``display`` block with
  labels, units, formats, statistics and charts) and its two threshold policies with
  their findings and recommendations;
- ``run-6.json`` and ``run-40.json``: the exit code of ansible-playbook and what the real
  playbook printed through the real callback for the two test inventories (``inventory()`` below), recorded by
  ``python -m tests_web.acceptance.demo --record`` and checked against a fresh Ansible run
  by the acceptance test wherever Ansible is installed.

Nothing here touches the web module: no route, template, stylesheet or script names this
playbook. ``registered()`` adds the entry and the policies for the duration of a test, the
way a registry entry and a rules declaration would add them for good.
"""
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import sakura_report_model as model  # noqa: E402
import sakura_report_registry as registry  # noqa: E402
import sakura_report_rules as rules  # noqa: E402
from sakura_report_registry import Chart, Field, display  # noqa: E402

HERE = Path(__file__).resolve().parent
PLAYBOOK = HERE / "sakura-demo-metrics.yml"
NAME = "sakura-demo-metrics.yml"
TITLE = "Demo metrics"
REPORT_IDS = {6: "20261215T070030-0a5a0000d006", 40: "20261215T071030-0a5a0000d040"}
SECRET = "SyntheticSecret-7f3a"
SCRIPT = "<script>window.__demo_xss=1</script>"

POLICIES = (
    rules.Policy("demo_heap", "percent", "higher_is_worse", 80, 90, None, "demo.heap",
                 "Heap use above threshold", "Review heap sizing and sustained load on the host."),
    rules.Policy("demo_cache", "percent", "lower_is_worse", 90, 75, None, "demo.cache",
                 "Cache hit rate below threshold", "Check the cache size and eviction rate before tuning."),
)


def check(with_display=True):
    """The registry entry, as it would be written in sakura_report_registry.py."""
    return registry.Check(
        "application", "operations",
        fields=(("Queue depth", "count"), ("Heap used percent", "percent"), ("Cache hit percent", "percent"),
                ("Heap bytes", "count"), ("Latency ms", "decimal"), ("Role", "text")),
        patterns=((r"Volume " + registry.PATH + " percent", "percent"),),
        required_ok=("Queue depth", "Heap used percent", "Cache hit percent"),
        display=display(TITLE, {
            "Queue depth": Field("Queue depth", "count", noun="jobs"),
            "Heap used percent": Field("Heap used", "percent", policy="demo_heap"),
            "Cache hit percent": Field("Cache hit rate", "percent", policy="demo_cache"),
            "Heap bytes": Field("Heap size", "bytes"),
            "Latency ms": Field("Request latency", "ms"),
            "Role": Field("Role", "text"),
            r"Volume " + registry.PATH + " percent": Field("Volume {match}", "percent"),
        }, stats=(("Heap used percent", "max"), ("Heap used percent", "above"),
                  ("Cache hit percent", "above"), ("Queue depth", "sum")),
            charts=(Chart("bullet", "Heap used percent", "Which hosts use the most heap?"),
                    Chart("bar", "Queue depth", "Which hosts have the longest queues?"),
                    Chart("histogram", "Latency ms", "How fast do the hosts answer?")))
        if with_display else None)


@contextlib.contextmanager
def registered(with_display=True):
    """The playbook's registry entry and policies, for the duration of a test or a preview."""
    registry._checks[NAME] = check(with_display)
    for p in POLICIES:
        rules._POLICIES[p.name] = p
    try:
        yield
    finally:
        registry._checks.pop(NAME, None)
        for p in POLICIES:
            rules._POLICIES.pop(p.name, None)


def register():
    """For a long-lived preview process: register and never unregister."""
    registry._checks[NAME] = check()
    for p in POLICIES:
        rules._POLICIES[p.name] = p


# ------------------------------------------------------------ the test inventories

def host_name(i):
    return f"demo-{i:02d}"


def host_values(i, hosts):
    """What each host reports. Host numbers name the cases; the rest are ordinary hosts."""
    values = {"Queue depth": (i * 7) % 23, "Heap used percent": 40 + (i * 3) % 35,
              "Cache hit percent": 99 - (i % 5), "Heap bytes": (i + 1) * 2**28,
              "Latency ms": round(4 + (i * 13 % 97) / 4, 2), "Role": "primary" if i % 4 == 1 else "replica",
              "Volume /data percent": 20 + i % 50}
    case = {"values": values}
    if i == 1:
        values.update({"Heap used percent": 92.5, "Cache hit percent": 70})   # high on both policies
    elif i == 2:
        values["Heap used percent"] = 84                                     # warning
    elif i == 3:
        case = {"status": "UNKNOWN"}                                         # no measurement
    elif i == 5:
        values["Api token"] = SECRET                                         # unregistered metric
    elif i == 6:
        values["Role"] = SCRIPT                                              # unsafe text: callback refuses
    elif hosts > 6 and i == 7:
        case["nan"] = ["Heap used percent"]                                  # NaN: callback refuses
    elif hosts > 6 and i == 8:
        values["Queue depth"] = "12"                                         # wrong type: registry refuses
    elif hosts > 6 and i == 9:
        values["Heap used percent"] = 150                                    # out of range: registry refuses
    elif hosts > 6 and i == 10:
        values.pop("Queue depth")                                            # OK without a required field
    elif hosts > 6 and i == 11:
        values["Volume /data;reboot percent"] = 5                            # unsafe key: callback refuses
    elif hosts > 6 and i == 12:
        case = {"status": "NA"}                                              # not applicable
    elif hosts > 6 and 30 <= i <= 38:
        values["Heap used percent"] = 80 + (i - 30)                          # warnings at scale
    if hosts > 6 and i % 6 == 0 and "values" in case:
        values["Volume /var percent"] = 30 + i                               # a second path on some hosts
    return case


UNREACHABLE = 4


def inventory(hosts):
    """A YAML-compatible JSON inventory: every host local, one pointed at a closed port."""
    entries = {}
    for i in range(1, hosts + 1):
        if i == UNREACHABLE:
            entries[host_name(i)] = {"ansible_connection": "ssh", "ansible_host": "127.0.0.1", "ansible_port": 9,
                                     "ansible_ssh_common_args": "-o ConnectTimeout=3 -o BatchMode=yes"}
        else:
            entries[host_name(i)] = {"ansible_connection": "local", "ansible_python_interpreter": sys.executable,
                                     "sakura_demo": host_values(i, hosts)}
    return {"demo": {"hosts": entries}}


def run_playbook(hosts, work):
    """Run the real playbook through the real callback, as the controller does. Returns the raw events."""
    exe = shutil.which("ansible-playbook")
    if not exe:
        raise FileNotFoundError("ansible-playbook")
    work = Path(work)
    (work / "inventory.json").write_text(json.dumps(inventory(hosts)))
    (work / "ansible.cfg").write_text("[defaults]\nforks = 10\n")
    events = work / "events.jsonl"
    events.touch(mode=0o600)
    env = dict(os.environ, ANSIBLE_CONFIG=str(work / "ansible.cfg"),
               ANSIBLE_CALLBACK_PLUGINS=str(ROOT / "callback_plugins"), ANSIBLE_CALLBACKS_ENABLED="sakura_report",
               ANSIBLE_STDOUT_CALLBACK="default", ANSIBLE_HOST_KEY_CHECKING="False", ANSIBLE_LOG_PATH="/dev/null",
               SAKURA_REPORT_EVENTS=str(events))
    proc = subprocess.run([exe, "-i", str(work / "inventory.json"), str(PLAYBOOK)], cwd=work, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)
    rows = [json.loads(line) for line in events.read_text().splitlines()]
    return proc.returncode, rows


def controller_run(hosts, work):
    """Run the playbook the way the console does, in an isolated working directory.

    ``sakura_playbooks.run_manual`` resolves the hosts with Ansible, ``Store.run_one`` runs
    ansible-playbook with the callback and applies the producer contract, and
    ``Store.save_report`` stamps the ID, stores the assessment and publishes the projection
    (``publish.json`` points at ``<work>/published``). No mail: the configuration has no SMTP
    host. The repository is replaced by a copy holding this playbook and the real callback
    plugins only for the call; nothing under the real ``playbooks/`` changes.
    Returns the saved report, the Store and the publication directory.
    """
    from unittest import mock
    import sakura_console
    import sakura_playbooks
    import sakura_report_publish as publish
    work = Path(work).resolve()
    repo = work / "repo"
    (repo / "playbooks").mkdir(parents=True)
    shutil.copyfile(PLAYBOOK, repo / "playbooks" / NAME)
    (repo / "callback_plugins").symlink_to(ROOT / "callback_plugins")
    root = work / "ansible"
    (root / "host_vars").mkdir(parents=True)
    groups = inventory(hosts)["demo"]["hosts"]
    (root / "inventory.ini").write_text("[demo]\n" + "".join(h + "\n" for h in groups))
    for host, variables in groups.items():
        (root / "host_vars" / (host + ".json")).write_text(json.dumps(variables))
    (root / "ansible.cfg").write_text("[defaults]\nforks = 10\n")
    published = work / "published"
    published.mkdir(mode=0o750)
    os.chmod(published, 0o750)
    store = sakura_console.Store(root)
    config = store.base / publish.CONFIG_NAME
    config.write_text(json.dumps({"version": 1, "directory": str(published)}))
    os.chmod(config, 0o600)
    with mock.patch.object(sakura_console, "REPO", repo):
        expected = sakura_playbooks.manual_scope(store, NAME, "demo", "Run as written")
        saved = sakura_playbooks.run_manual(store, NAME, "demo", "Run as written", (), expected)
    return saved, store, published


def canonical(events):
    """Events in a stable order: Ansible finishes hosts in any order."""
    return sorted(events, key=lambda e: (e["type"] != "stats", e.get("host", ""), json.dumps(e, sort_keys=True)))


def recorded(hosts):
    """The recorded run: ansible-playbook's exit code and the callback's events."""
    data = json.loads((HERE / f"run-{hosts}.json").read_text())
    return data["rc"], data["events"]


def report(hosts, events=None, rc=0, version=registry.VERSION):
    """The stored report of one run, built as the controller builds it (sakura_console.run_one and save_report)."""
    import sakura_console
    if events is None:
        rc, events = recorded(hosts)
    raw = events
    accepted, rejected = registry.adapt_events(NAME, raw)
    note = ""
    expected = {host_name(i) for i in range(1, hosts + 1)}
    found = {h for e in accepted if e["type"] == "stats" for h in e["hosts"]}
    run = {"task": NAME, "playbook": NAME, "started": "2026-12-15T07:00:00+00:00",
           "finished": "2026-12-15T07:00:41+00:00", "metric_contract_version": version,
           "rc": rc, "events": accepted, "expected_hosts": sorted(expected)}
    if rejected:
        run["rc"] = run["rc"] or 1
        note = "Report measurement contract rejected " + str(rejected) + " event(s)."
    if found != expected:
        run["rc"] = run["rc"] or 1
        note = "Execution did not cover exactly the selected hosts."
    run["note"] = note
    stored = {"title": TITLE, "target": "demo", "started": run["started"], "finished": run["finished"],
              "runs": [run], "status": sakura_console.run_status([run]), "delivery": {"status": "Nie wysłano"}}
    model.stamp(stored, REPORT_IDS[hosts])
    stored["assessment"] = rules.assessment(stored)
    return stored, rejected


def write_reports(directory):
    """Stored reports (6 and 40 hosts) in ``directory``, ready for publication."""
    out = []
    for hosts in (6, 40):
        stored, _ = report(hosts)
        path = Path(directory) / (REPORT_IDS[hosts] + ".json")
        path.write_text(json.dumps(stored))
        out.append(path)
    return out


def main(argv=None):
    """``--record``: run the playbook with Ansible and store its events as the test fixtures."""
    if (argv or sys.argv[1:]) != ["--record"]:
        print(__doc__)
        return 2
    for hosts in (6, 40):
        with tempfile.TemporaryDirectory() as tmp:
            rc, events = run_playbook(hosts, tmp)
        (HERE / f"run-{hosts}.json").write_text(json.dumps({"rc": rc, "events": canonical(events)}, indent=1,
                                                         sort_keys=True) + "\n")
        print(f"{hosts} hosts: ansible-playbook exit code {rc}, {len(events)} events")
    return 0


if __name__ == "__main__":
    sys.exit(main())
