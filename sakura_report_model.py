"""Versioned, additive report envelope; legacy event payloads remain canonical."""
import re

SCHEMA_VERSION = 2
REPORT_ID = re.compile(r"[0-9]{8}T[0-9]{6}-[0-9a-f]{12}")


def stamp(report, report_id):
    """Stamp new stored reports without copying events or rewriting old history."""
    if not REPORT_ID.fullmatch(report_id):
        raise ValueError("Invalid report identifier.")
    if "schema_version" in report or "report_id" in report:
        raise ValueError("Report already has an identity.")
    report["schema_version"] = SCHEMA_VERSION
    report["report_id"] = report_id
    for index, run in enumerate(report["runs"], 1):
        run["run_id"] = "run-" + str(index).zfill(4)


def operation_runs(report, all_hosts, operation_tasks):
    """Keep per-execution measurement identity, including missing/duplicate events.

    Legacy files without explicit scope use the historical fleet-wide expectation.
    New reports can have different scopes per check. No event payload is copied
    into a second persisted representation.
    """
    for index, run in enumerate(report["runs"], 1):
        task = run["task"]
        if task not in operation_tasks:
            continue
        scope = set(run.get("expected_hosts", all_hosts))
        measurements = {}
        for event in run["events"]:
            if event["type"] == "operations":
                measurements.setdefault(event["host"], []).append(event)
                scope.add(event["host"])
        for host in sorted(scope):
            yield host, {"run_id": run.get("run_id", "run-" + str(index).zfill(4)),
                         "task": task, "measurements": measurements.get(host, [])}
