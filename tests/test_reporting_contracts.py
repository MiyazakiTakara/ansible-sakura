"""Stage 1a review (issue #41): versioned contracts, Before/After, policy checks.

The contract transition tests overlay real registry entries with a simulated
contract version 2 (and 3) and patch registry.VERSION; nothing here changes
production contracts, which stay at version 1.
"""
import copy
import dataclasses
import json
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import sakura_maintenance_gate as gate
import sakura_report_publish as publish
import sakura_report_registry as registry
import sakura_report_rules as rules
from sakura_console import render
from sakura_report_html import application_lines, report_html
from sakura_report_model import stamp
from sakura_report_registry import Field, Revision

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = sorted((ROOT / "design" / "sakura-reports" / "fixtures" / "reports").glob("*.json")) + sorted(
    (ROOT / "design" / "sakura-reports" / "fixtures" / "scale").glob("*.json"))
SNAPSHOT = json.loads((ROOT / "tests" / "data" / "metric-contract-v1.json").read_text())
DIAG = "diagnostyka-rozszerzona.yml"
NGINX = "nginx-diagnostyka.yml"
DISK_V1 = "Disk percent " + registry.PATH
DISK_V2 = "Filesystem percent " + registry.PATH
V2_REQUIRED = ("CPU busy percent", "Memory total MiB", "Memory used percent", "Swap used MiB",
               "Uptime seconds", "Load average 1 min")


def diag_v2(base=None):
    """A realistic contract change of extended diagnostics.

    v2 adds three fields (one enum), retires "Swap total MiB", renames the disk
    pattern and replaces the required set; v3 only extends the enum values.
    The display gains entries for the new fields and keeps the retired ones,
    so version 1 runs keep their labels.
    """
    base = base or registry.CHECKS[DIAG]
    fields = dict(base.display.fields)
    fields.update({
        DISK_V2: Field("Filesystem {match}", "percent", policy="disk"),
        "Load average 1 min": Field("Load, 1 min", "load"),
        "Kernel release": Field("Kernel", "version", format="mono"),
        "Memory pressure": Field("Memory pressure", "status"),
    })
    return dataclasses.replace(
        base, display=dataclasses.replace(base.display, fields=tuple(fields.items())),
        revisions=((2, Revision(
            add=(("Load average 1 min", "decimal"), ("Kernel release", "version"), ("Memory pressure", "enum")),
            retire=("Swap total MiB",), add_patterns=((DISK_V2, "count"),), retire_patterns=(DISK_V1,),
            required=V2_REQUIRED, choices=(("Memory pressure", ("normal", "elevated")),))),
            (3, Revision(choices=(("Memory pressure", ("normal", "elevated", "critical")),)))))


def nginx_v2():
    """v2 of an application diagnostic used Before/After maintenance."""
    base = registry.CHECKS[NGINX]
    return dataclasses.replace(base, revisions=((2, Revision(
        add=(("Response time ms", "count"),), retire=("HTTP check",),
        required=("HTTP status", "Configuration syntax", "Response time ms"))),))


class Overlay:
    """Install simulated later contract versions for the duration of a test."""

    def __init__(self, version=2, **checks):
        self.version = version
        self.checks = checks

    def __enter__(self):
        self.saved = {name: registry._checks[name] for name in self.checks}
        registry._checks.update(self.checks)
        self.patch = patch.object(registry, "VERSION", self.version)
        self.patch.start()
        return self

    def __exit__(self, *exc):
        self.patch.stop()
        registry._checks.update(self.saved)


def v1_metrics():
    return {"CPU busy percent": 12, "Memory total MiB": 8192, "Memory used percent": 91,
            "Swap total MiB": 2048, "Swap used MiB": 0, "Uptime seconds": 3600, "Disk percent /": 93}


def v2_metrics(**extra):
    return {"CPU busy percent": 12, "Memory total MiB": 8192, "Memory used percent": 91,
            "Swap used MiB": 0, "Uptime seconds": 3600, "Load average 1 min": 0.42,
            "Kernel release": "6.8.0-51-generic", "Memory pressure": "elevated",
            "Filesystem percent /": 93, **extra}


def event(metrics, status="OK", host="node"):
    return {"type": "operations", "host": host, "status": status, "metrics": metrics}


def run(playbook, version, *events):
    hosts = sorted({e["host"] for e in events})
    return {"task": playbook, "playbook": playbook, "rc": 0, "expected_hosts": hosts,
            "metric_contract_version": version, "note": "",
            "events": list(events) + [{"type": "stats", "hosts": {h: {"ok": 2} for h in hosts}}]}


def report(*runs, checks=None):
    r = {"title": "Synthetic", "target": "linux", "started": "2026-12-14T07:00:00+00:00",
         "finished": "2026-12-14T07:00:05+00:00", "status": "OK", "delivery": {"status": "Nie wysłano"},
         "runs": list(runs)}
    if checks is not None:
        r["application_checks"] = checks
    stamp(r, "20261214T070005-0123456789ab")
    return r


def published(r):
    with tempfile.TemporaryDirectory() as d:
        target = Path(os.path.realpath(d)) / "p"
        target.mkdir(mode=0o750)
        publish.publish(r, target)
        return json.loads((target / (r["report_id"] + ".json")).read_text())


def published_bytes(path):
    with tempfile.TemporaryDirectory() as d:
        target = Path(os.path.realpath(d)) / "p"
        target.mkdir(mode=0o750)
        publish.publish_file(path, target)
        return (target / path.name).read_bytes()


def app_record(phase, metrics, version=None, status="OK", playbook=NGINX):
    item = {"host": "node", "playbook": playbook, "phase": phase, "status": status, "note": "",
            "metrics": metrics}
    if version is not None:
        item["metric_contract_version"] = version
    return item


NGINX_V1 = {"HTTP status": 200, "HTTP check": "Response received", "Service nginx": "active",
            "Configuration syntax": "OK", "Service checks": "Configured units"}
NGINX_V2 = {"HTTP status": 200, "Response time ms": 41, "Service nginx": "active",
            "Configuration syntax": "OK", "Service checks": "Configured units"}


class ContractTransitionTests(unittest.TestCase):
    """Review points 1, 2 and 6: a simulated real change from contract v1 to v2 (and v3)."""

    def test_the_transition_passes_the_registry_self_check(self):
        with Overlay(3, **{DIAG: diag_v2(), NGINX: nginx_v2()}):
            self.assertEqual(rules.self_check(), [])

    def test_version_1_is_unchanged_by_later_versions(self):
        with Overlay(3, **{DIAG: diag_v2(), NGINX: nginx_v2()}):
            for name in (DIAG, NGINX):
                c = registry.contract(registry.CHECKS[name], 1)
                snap = SNAPSHOT["checks"][name]
                self.assertEqual(dict(c.fields), snap["fields"])
                self.assertEqual([list(p) for p in c.patterns], snap["patterns"])
                self.assertEqual(sorted(c.required), sorted(snap["required_ok"]))
                self.assertIs(registry.contract(registry.CHECKS[name], None), c)

    def test_added_and_retired_fields_follow_the_run_version(self):
        with Overlay(2, **{DIAG: diag_v2()}):
            validate = registry.validate_operation
            self.assertTrue(validate(DIAG, event(v1_metrics()), 1))
            self.assertTrue(validate(DIAG, event(v1_metrics()), None))  # saved before versions: v1
            self.assertFalse(validate(DIAG, event(v1_metrics()), 2))    # retired field and pattern
            self.assertTrue(validate(DIAG, event(v2_metrics()), 2))
            self.assertFalse(validate(DIAG, event(v2_metrics()), 1))    # fields v1 never had
            self.assertFalse(validate(DIAG, event({**v2_metrics(), "Swap total MiB": 0}), 2))

    def test_dynamic_pattern_change_follows_the_run_version(self):
        with Overlay(2, **{DIAG: diag_v2()}):
            base = {k: v for k, v in v2_metrics().items() if not k.startswith("Filesystem")}
            self.assertTrue(registry.validate_operation(DIAG, event({**base, "Filesystem percent /srv": 5}), 2))
            self.assertFalse(registry.validate_operation(DIAG, event({**base, "Disk percent /srv": 5}), 2))
            self.assertTrue(registry.validate_operation(
                DIAG, event({**v1_metrics(), "Disk percent /srv": 5}), 1))
            self.assertFalse(registry.validate_operation(
                DIAG, event({**v1_metrics(), "Filesystem percent /srv": 5}), 1))

    def test_required_fields_follow_the_run_version(self):
        with Overlay(2, **{DIAG: diag_v2()}):
            v1 = v1_metrics()
            del v1["Swap total MiB"]
            self.assertFalse(registry.validate_operation(DIAG, event(v1), 1))  # still required in v1
            v2 = v2_metrics()
            del v2["Load average 1 min"]
            self.assertFalse(registry.validate_operation(DIAG, event(v2), 2))  # newly required in v2
            self.assertTrue(registry.validate_operation(DIAG, event(v2, "UNKNOWN"), 2))  # only OK needs it

    def test_enum_values_follow_the_run_version(self):
        with Overlay(3, **{DIAG: diag_v2()}):
            critical = v2_metrics(**{"Memory pressure": "critical"})
            self.assertFalse(registry.validate_operation(DIAG, event(critical), 2))
            self.assertTrue(registry.validate_operation(DIAG, event(critical), 3))
            self.assertTrue(registry.validate_operation(DIAG, event(v2_metrics()), 3))
            self.assertFalse(registry.validate_operation(DIAG, event(v2_metrics(**{"Memory pressure": "high"})), 3))

    def test_field_spec_resolves_by_the_report_contract_version(self):
        with Overlay(2, **{DIAG: diag_v2()}):
            spec = registry.field_spec(DIAG, "Disk percent /var", rules.POLICY_UNITS, 1)
            self.assertEqual((spec["label"], spec["policy"], spec["declaration"]), ("Disk /var", "disk", DISK_V1))
            self.assertIsNone(registry.field_spec(DIAG, "Disk percent /var", rules.POLICY_UNITS, 2))
            spec = registry.field_spec(DIAG, "Filesystem percent /var", rules.POLICY_UNITS, 2)
            self.assertEqual((spec["label"], spec["policy"], spec["declaration"]),
                             ("Filesystem /var", "disk", DISK_V2))
            self.assertIsNone(registry.field_spec(DIAG, "Filesystem percent /var", rules.POLICY_UNITS, 1))
            self.assertEqual(registry.field_spec(DIAG, "Swap total MiB", None, 1)["label"], "Swap total")
            self.assertIsNone(registry.field_spec(DIAG, "Swap total MiB", None, 2))
            self.assertEqual(registry.field_spec(DIAG, "Memory pressure", None, 2)["unit"], "status")
            self.assertIsNone(registry.field_spec(DIAG, "Memory pressure", None, 1))
            self.assertIsNone(registry.field_spec(DIAG, "Memory used percent", None, 3))  # unknown version
            self.assertIsNone(registry.field_spec(DIAG, "Memory used percent", None, "2"))

    def test_runs_of_both_versions_are_assessed_and_published_under_their_own_contract(self):
        with Overlay(2, **{DIAG: diag_v2()}):
            r = report(run(DIAG, 1, event(v1_metrics())), run(DIAG, 2, event(v2_metrics(), host="b")))
            a = rules.assessment(r)
            found = [(f["run_id"], f["rule_id"], f["severity"], f["metric"]) for f in a["findings"]]
            self.assertEqual(found, [("run-0001", "disk.capacity", "high", "Disk percent /"),
                                     ("run-0001", "memory.pressure", "medium", "Memory used percent"),
                                     ("run-0002", "disk.capacity", "high", "Filesystem percent /"),
                                     ("run-0002", "memory.pressure", "medium", "Memory used percent")])
            disk = next(p for p in a["policies"] if p["name"] == "disk")
            self.assertEqual(disk["fields"], [[DIAG, DISK_V1], [DIAG, DISK_V2]])
            r["assessment"] = a
            out = published(r)
            self.assertEqual(out["withheld"]["metrics"], 0)
            self.assertEqual(out["withheld"]["policies"], 0)
            self.assertEqual(out["runs"][1]["events"][0]["metrics"]["Memory pressure"], "elevated")
            self.assertEqual(out["assessment"]["policies"], a["policies"])

    def test_a_run_claiming_the_wrong_version_is_not_trusted(self):
        with Overlay(2, **{DIAG: diag_v2()}):
            r = report(run(DIAG, 2, event(v1_metrics())))
            a = rules.assessment(r)
            self.assertEqual([f["rule_id"] for f in a["findings"]], ["measurement.invalid"])
            r["assessment"] = a
            out = published(r)
            self.assertEqual(out["runs"][0]["events"][0]["withheld"], "invalid")
        r = report(run(DIAG, 2, event(v2_metrics())))  # production still knows only version 1
        self.assertEqual([f["rule_id"] for f in rules.assessment(r)["findings"]], ["measurement.invalid"])
        self.assertEqual(published(r)["runs"][0]["events"][0]["withheld"], "contract")

    def test_new_runs_are_validated_against_the_current_version(self):
        with Overlay(2, **{DIAG: diag_v2()}):
            accepted, rejected = registry.adapt_events(DIAG, [event(v2_metrics()), event(v1_metrics())])
            self.assertEqual((len(accepted), rejected), (1, 1))
        accepted, rejected = registry.adapt_events(DIAG, [event(v1_metrics())])
        self.assertEqual((len(accepted), rejected), (1, 0))


class ContractDeclarationTests(unittest.TestCase):
    """Review point 1: invalid versioned declarations are rejected by the self-check."""

    def errors(self, *revisions, choices=None, fields=None, required=None, patterns=None):
        base = registry.CHECKS[DIAG]
        check = dataclasses.replace(
            base, revisions=tuple(revisions),
            choices=base.choices if choices is None else choices,
            fields=base.fields if fields is None else fields,
            patterns=base.patterns if patterns is None else patterns,
            required_ok=base.required_ok if required is None else required)
        with patch.object(registry, "VERSION", 3):
            return registry.contract_errors(DIAG, check)

    def test_valid_transition_has_no_errors(self):
        self.assertEqual(self.errors(*diag_v2().revisions), [])

    def test_invalid_revisions_are_rejected(self):
        add = Revision(add=(("New", "count"),))
        cases = {
            "version 1 is the base": [(1, add)],
            "version above the current one": [(4, add)],
            "versions out of order": [(3, add), (2, Revision(add=(("Other", "count"),)))],
            "same version twice": [(2, add), (2, Revision(add=(("Other", "count"),)))],
            "not a Revision": [(2, {"add": "New"})],
            "empty revision": [(2, Revision())],
            "retire an unknown field": [(2, Revision(retire=("Nope",)))],
            "add an existing field": [(2, Revision(add=(("Uptime seconds", "count"),)))],
            "re-add a retired field with another kind": [
                (2, Revision(retire=("Swap total MiB",), required=V2_REQUIRED[:-1])),
                (3, Revision(add=(("Swap total MiB", "text"),)))],
            "unknown kind": [(2, Revision(add=(("New", "float"),)))],
            "retire an unknown pattern": [(2, Revision(retire_patterns=("Nope .*",)))],
            "add an existing pattern": [(2, Revision(add_patterns=((DISK_V1, "count"),)))],
            "invalid pattern": [(2, Revision(add_patterns=(("Broken (", "count"),)))],
            "pattern changes kind": [(2, Revision(retire_patterns=(DISK_V1,))),
                                     (3, Revision(add_patterns=((DISK_V1, "text"),)))],
            "enum pattern": [(2, Revision(add_patterns=(("State .*", "enum"),)))],
            "field matches a pattern of another kind": [(2, Revision(add=(("Disk percent /data", "text"),)))],
            "retired field still required": [(2, Revision(retire=("Swap total MiB",)))],
            "required field unknown": [(2, Revision(required=("Uptime seconds", "Nope")))],
            "enum without values": [(2, Revision(add=(("Pressure", "enum"),)))],
            "values for a non-enum": [(2, Revision(choices=(("Uptime seconds", ("a",)),)))],
            "empty enum values": [(2, Revision(add=(("Pressure", "enum"),), choices=(("Pressure", ()),)))],
            "duplicate enum values": [(2, Revision(add=(("Pressure", "enum"),), choices=(("Pressure", ("a", "a")),)))],
            "unsafe enum value": [(2, Revision(add=(("Pressure", "enum"),), choices=(("Pressure", ("<b>",)),)))],
            "unsafe field name": [(2, Revision(add=(("Token=<x>", "count"),)))],
        }
        for name, revisions in cases.items():
            with self.subTest(name):
                self.assertNotEqual(self.errors(*revisions), [], name)

    def test_invalid_base_declarations_are_rejected(self):
        self.assertNotEqual(self.errors(fields=registry.CHECKS[DIAG].fields + (("Mode", "enum"),)), [])
        self.assertNotEqual(self.errors(choices=(("Uptime seconds", ("a",)),)), [])
        self.assertNotEqual(self.errors(required=registry.CHECKS[DIAG].required_ok + ("Nope",)), [])
        self.assertNotEqual(self.errors(patterns=registry.CHECKS[DIAG].patterns + (("(", "count"),)), [])

    def test_a_display_must_not_name_fields_no_version_declares(self):
        check = diag_v2()
        fields = dict(check.display.fields)
        fields["Never declared"] = Field("Never", "count")
        broken = dataclasses.replace(check, display=dataclasses.replace(check.display, fields=tuple(fields.items())))
        with patch.object(registry, "VERSION", 3):
            self.assertNotEqual(registry.display_errors(DIAG, broken, rules.POLICY_UNITS), [])


class BeforeAfterTests(unittest.TestCase):
    """Review point 3: Before/After records carry and are validated by their contract version."""

    def test_new_records_store_the_version_of_their_diagnostic_run(self):
        self.assertEqual(gate.record("node", NGINX, "Before", "OK", "", NGINX_V1, 1)["metric_contract_version"], 1)
        self.assertEqual(gate.record("node", "configuration", "After", "ERROR", "x")["metric_contract_version"],
                         registry.VERSION)
        with patch.object(gate, "REQUIRED", {NGINX: ()}), \
             patch("sakura_playbooks.manual_scope", return_value={"node"}), \
             patch("sakura_playbooks.manual_arguments", return_value=()):
            class Store:
                def run_one(self, *a, **k):
                    return {"task": NGINX, "rc": 0, "metric_contract_version": 1, "note": "", "events": [
                        {"type": "stats", "hosts": {"node": {"ok": 2}}}, event(NGINX_V1)]}
            results = gate.run_phase(Store(), {}, "node", {NGINX: {}}, {}, "Before")
        self.assertEqual(results[0]["metric_contract_version"], 1)
        self.assertEqual(results[0]["metrics"], NGINX_V1)

    def test_the_version_never_appears_in_mail_or_text_output(self):
        old = app_record("Before", NGINX_V1)
        new = app_record("Before", NGINX_V1, 1)
        self.assertEqual(application_lines({"application_checks": [old]}),
                         application_lines({"application_checks": [new]}))

    def test_records_saved_before_versions_are_read_as_version_1(self):
        old = app_record("Before", NGINX_V1)
        self.assertEqual(registry.application_version(old), 1)
        self.assertTrue(registry.comparable(old, app_record("After", NGINX_V1)))
        self.assertTrue(registry.comparable(old, app_record("After", NGINX_V1, 1)))
        a = rules.assessment(report(checks=[old, app_record("After", NGINX_V1)]))
        self.assertEqual(a["findings"], [])
        out = published(report(checks=[old, app_record("After", NGINX_V1, 1)]))
        self.assertNotIn("metric_contract_version", out["application_checks"][0])
        self.assertEqual(out["application_checks"][1]["metric_contract_version"], 1)
        self.assertEqual(out["application_checks"][0]["metrics"], NGINX_V1)

    def test_versions_must_match_to_compare(self):
        with Overlay(2, **{NGINX: nginx_v2()}):
            before, after = app_record("Before", NGINX_V1, 1), app_record("After", NGINX_V2, 2)
            self.assertFalse(registry.comparable(before, after))
            self.assertTrue(registry.comparable(app_record("Before", NGINX_V2, 2), after))
            self.assertFalse(registry.comparable(after, before))  # phases swapped
            self.assertFalse(registry.comparable(before, {**app_record("After", NGINX_V1, 1), "host": "other"}))
            self.assertFalse(registry.comparable(before, app_record("After", NGINX_V1, 1, playbook="php-diagnostyka.yml")))
            self.assertFalse(registry.comparable(before, app_record("After", {"HTTP status": "200"}, 1)))
            self.assertFalse(registry.comparable(before, app_record("After", NGINX_V1, "1")))

    def test_each_record_is_validated_under_its_own_version(self):
        with Overlay(2, **{NGINX: nginx_v2()}):
            checks = [app_record("Before", NGINX_V1, 1), app_record("After", NGINX_V2, 2),
                      app_record("After", NGINX_V1, 2), app_record("After", NGINX_V2, 1)]
            a = rules.assessment(report(checks=checks))
            self.assertEqual([(f["application_index"], f["rule_id"]) for f in a["findings"]],
                             [(2, "measurement.invalid"), (3, "measurement.invalid")])
            r = report(checks=checks)
            r["assessment"] = a
            out = published(r)
            self.assertEqual([bool(c["metrics"]) for c in out["application_checks"]], [True, True, False, False])
            self.assertEqual(out["application_checks"][2]["withheld"], "invalid")
            self.assertEqual(out["withheld"]["metrics"], 2)

    def test_unknown_or_malformed_versions(self):
        out = published(report(checks=[app_record("After", NGINX_V1, 99)]))
        self.assertEqual(out["application_checks"][0]["metrics"], {})  # unknown future version: withheld
        a = rules.assessment(report(checks=[app_record("After", NGINX_V1, 99)]))
        self.assertEqual([f["rule_id"] for f in a["findings"]], ["measurement.invalid"])
        for bad in ("1", 0, -1, True, 1.0):
            with self.subTest(bad=bad), self.assertRaises(publish.Refused):
                publish.project(report(checks=[app_record("After", NGINX_V1, bad)]), "20261214T070005-0123456789ab")


class PolicyDeclarationTests(unittest.TestCase):
    """Review point 4: levels, order, outside_range nesting and rejected declarations."""

    def policy(self, direction, warning, high, critical=None, unit="celsius"):
        return rules.Policy("x", unit, direction, warning, high, critical, "x.y", "Title", "Recommendation.")

    def test_valid_policies(self):
        for p in (self.policy("higher_is_worse", 70, 85, 95), self.policy("lower_is_worse", 30, 7, 0, "days_remaining"),
                  self.policy("outside_range", (18, 27), (10, 35), (5, 45)),
                  self.policy("outside_range", (18, 27), (18, 35)), self.policy("higher_is_worse", 70, 85)):
            self.assertEqual(rules.policy_errors("x", p), [], p)
        self.assertEqual(rules.self_check(), [])

    def test_invalid_policies_are_rejected(self):
        cases = {
            "higher equal levels": self.policy("higher_is_worse", 80, 80),
            "higher reversed": self.policy("higher_is_worse", 90, 80),
            "higher critical below high": self.policy("higher_is_worse", 70, 85, 80),
            "lower rising": self.policy("lower_is_worse", 7, 30, unit="days_remaining"),
            "lower critical above high": self.policy("lower_is_worse", 30, 7, 10, unit="days_remaining"),
            "range not nested": self.policy("outside_range", (18, 27), (20, 35)),
            "range overlapping": self.policy("outside_range", (18, 40), (10, 35)),
            "critical inside high": self.policy("outside_range", (18, 27), (10, 35), (12, 30)),
            "identical ranges": self.policy("outside_range", (18, 27), (18, 27)),
            "inverted range": self.policy("outside_range", (27, 18), (10, 35)),
            "range of three": self.policy("outside_range", (18, 22, 27), (10, 35)),
            "scalar in a range policy": self.policy("outside_range", 18, (10, 35)),
            "range in a scalar policy": self.policy("higher_is_worse", (70, 80), 85),
            "missing high": self.policy("higher_is_worse", 70, None),
            "missing warning": self.policy("higher_is_worse", None, 85),
            "not a number": self.policy("higher_is_worse", "70", 85),
            "boolean": self.policy("higher_is_worse", True, 85),
            "not finite": self.policy("higher_is_worse", 70, math.inf),
            "NaN": self.policy("higher_is_worse", math.nan, 85),
            "percent above 100": self.policy("higher_is_worse", 90, 110, unit="percent"),
            "percent below 0": self.policy("lower_is_worse", 10, -5, unit="percent"),
            "unknown direction": self.policy("up", 70, 85),
            "unknown unit": self.policy("higher_is_worse", 70, 85, unit="furlongs"),
            "non-numeric unit": self.policy("higher_is_worse", 70, 85, unit="text"),
            "name mismatch": rules.Policy("y", "celsius", "higher_is_worse", 70, 85, None, "x.y", "T", "R."),
            "no recommendation": rules.Policy("x", "celsius", "higher_is_worse", 70, 85, None, "x.y", "T", ""),
        }
        for name, p in cases.items():
            with self.subTest(name):
                self.assertNotEqual(rules.policy_errors("x", p), [], name)

    def test_nested_ranges_evaluate_from_the_outermost(self):
        p = self.policy("outside_range", (18, 27), (10, 35), (5, 45))
        self.assertEqual([rules.evaluate(p, v) for v in (18, 27, 17.9, 10, 9.9, 36, 5, 4, 46)],
                         [None, None, "medium", "medium", "high", "high", "high", "critical", "critical"])

    def test_an_invalid_policy_is_ignored_at_run_time(self):
        broken = dataclasses.replace(rules.POLICIES["memory"], warning=99, high=95)
        rules._POLICIES["memory"] = broken
        rules._INVALID_LOGGED.discard("memory")
        try:
            self.assertNotEqual(rules.self_check(), [])
            with self.assertLogs("sakura.reports.rules", "WARNING") as logs:
                a = rules.assessment(report(run(DIAG, 1, event(v1_metrics()))))
            self.assertEqual([f["rule_id"] for f in a["findings"]], ["disk.capacity"])  # memory: neutral
            self.assertEqual([p["name"] for p in a["policies"]], ["disk"])
            self.assertNotIn("91", "".join(logs.output))
        finally:
            rules._POLICIES["memory"] = dataclasses.replace(broken, warning=85, high=95)
            rules._INVALID_LOGGED.discard("memory")
        self.assertEqual(rules.self_check(), [])


class PublishedPolicyTests(unittest.TestCase):
    """Review point 5: stored policies are checked for meaning before publication."""

    def publish(self, *policies):
        r = report(run(DIAG, 1, event(v1_metrics())))
        r["assessment"] = rules.assessment(r)
        r["assessment"]["policies"] = list(policies)
        return published(r)

    def valid(self, **change):
        return {"name": "memory", "unit": "percent", "direction": "higher_is_worse", "warning": 85,
                "high": 95, "critical": None, "rule_id": "memory.pressure", "title": "Memory use above threshold",
                "fields": [[DIAG, "Memory used percent"]], **change}

    def test_valid_policies_pass_unchanged(self):
        r = report(run(DIAG, 1, event(v1_metrics())))
        r["assessment"] = rules.assessment(r)
        out = published(r)
        self.assertEqual(out["assessment"]["policies"], r["assessment"]["policies"])
        self.assertEqual(out["withheld"]["policies"], 0)
        rng = self.valid(name="room", unit="celsius", direction="outside_range", warning=[18, 27],
                         high=[10, 35], critical=[5, 45], title="Temperature above threshold", fields=[])
        out = self.publish(rng)
        self.assertEqual(out["assessment"]["policies"][0]["high"], [10, 35])

    def test_policies_without_meaning_are_withheld(self):
        cases = {
            "reversed levels": self.valid(warning=95, high=85),
            "equal levels": self.valid(warning=85, high=85),
            "lower_is_worse rising": self.valid(direction="lower_is_worse"),
            "ranges not nested": self.valid(direction="outside_range", warning=[18, 27], high=[20, 35]),
            "range with low above high": self.valid(direction="outside_range", warning=[27, 18], high=[10, 35]),
            "scalar range policy": self.valid(direction="outside_range"),
            "list in a scalar policy": self.valid(warning=[80, 90]),
            "percent above 100": self.valid(high=120),
            "unknown unit": self.valid(unit="furlongs"),
            "unknown direction": self.valid(direction="up"),
            "missing high": {k: v for k, v in self.valid().items() if k != "high"},
            "string level": self.valid(warning="85"),
            "boolean level": self.valid(warning=True),
            "huge level": self.valid(high=10**13),
            "unregistered field binding": self.valid(fields=[[DIAG, "Api token"]]),
            "unknown check binding": self.valid(fields=[["secret-tool.yml", "Memory used percent"]]),
            "malformed binding": self.valid(fields=[[DIAG]]),
            "bad rule id": self.valid(rule_id="Memory Pressure"),
        }
        for name, policy in cases.items():
            with self.subTest(name):
                out = self.publish(policy)
                self.assertEqual(out["assessment"]["policies"], [], name)
                self.assertEqual(out["withheld"]["policies"], 1, name)

    def test_unknown_titles_and_duplicates(self):
        out = self.publish(self.valid(title="password=hunter2 rotate now"), self.valid(warning=80))
        policy, = out["assessment"]["policies"]
        self.assertEqual(policy["title"], publish.POLICY_TITLE_WITHHELD)
        self.assertEqual((out["withheld"]["titles"], out["withheld"]["policies"]), (1, 1))
        self.assertNotIn("hunter2", json.dumps(out))

    def test_non_finite_levels_from_json_are_withheld(self):
        r = report(run(DIAG, 1, event(v1_metrics())))
        r["assessment"] = rules.assessment(r)
        r["assessment"]["policies"] = [self.valid(high=math.nan)]
        out = publish.project(json.loads(json.dumps(r)), r["report_id"])
        self.assertEqual(out["assessment"]["policies"], [])


class HistoricalMeaningTests(unittest.TestCase):
    """Review point 7: an old report keeps its meaning after metric and policy definitions change."""

    def change_everything(self):
        """Contract v2, a renamed disk pattern, stricter memory levels and a rebound memory field."""
        stack = []
        diag = diag_v2()
        fields = dict(diag.display.fields)
        fields["Memory used percent"] = Field("Memory in use", "percent", policy="memory_strict")
        diag = dataclasses.replace(diag, display=dataclasses.replace(diag.display, fields=tuple(fields.items())))
        overlay = Overlay(3, **{DIAG: diag, NGINX: nginx_v2()})
        overlay.__enter__()
        stack.append(overlay.__exit__)
        saved = dict(rules._POLICIES)
        rules._POLICIES["memory"] = dataclasses.replace(rules.POLICIES["memory"], warning=70, high=80)
        rules._POLICIES["memory_strict"] = dataclasses.replace(rules.POLICIES["memory"], name="memory_strict",
                                                              warning=60, high=75, rule_id="memory.strict")
        rules._POLICIES["disk"] = dataclasses.replace(rules.POLICIES["disk"], warning=60, high=70)
        stack.append(lambda *a: (rules._POLICIES.clear(), rules._POLICIES.update(saved)))
        self.addCleanup(lambda: [undo(None, None, None) for undo in reversed(stack)])
        self.assertEqual(rules.self_check(), [])

    def test_history_table_bindings_are_registry_declarations(self):
        for policy in rules.HISTORICAL_POLICIES[3]:
            for check, declaration in policy["fields"]:
                if (check, declaration) == rules.HEALTH_ROOT:
                    continue
                fields, patterns = registry.history(registry.CHECKS[check])
                self.assertTrue(declaration in fields or declaration in patterns, declaration)

    def test_levels_come_from_the_report_not_the_current_rules(self):
        stored_v3 = json.loads(next(p for p in FIXTURES if DIAG in p.read_text()).read_text())
        fresh = report(run(DIAG, 1, event(v1_metrics())))
        fresh["assessment"] = rules.assessment(fresh)  # rules v4 before the change
        before = [rules.policy_for(stored_v3["assessment"], DIAG, "Memory used percent", 1),
                  rules.policy_for(fresh["assessment"], DIAG, "Memory used percent", 1),
                  rules.policy_for(fresh["assessment"], DIAG, "Disk percent /", 1),
                  rules.policy_for(stored_v3["assessment"], "diagnostyka.yml", "root")]
        self.change_everything()
        after = [rules.policy_for(stored_v3["assessment"], DIAG, "Memory used percent", 1),
                 rules.policy_for(fresh["assessment"], DIAG, "Memory used percent", 1),
                 rules.policy_for(fresh["assessment"], DIAG, "Disk percent /", 1),
                 rules.policy_for(stored_v3["assessment"], "diagnostyka.yml", "root")]
        self.assertEqual(after, before)
        self.assertEqual([(p["warning"], p["high"]) for p in after], [(85, 95), (85, 95), (75, 90), (75, 90)])
        # Current rules would have judged differently; the old report does not change.
        now = rules.assessment(report(run(DIAG, 1, event(v1_metrics()))))
        self.assertNotEqual(now["findings"], fresh["assessment"]["findings"])
        self.assertIsNone(rules.policy_for(fresh["assessment"], DIAG, "Memory pressure", 2))

    def test_old_reports_publish_and_render_identically_after_the_changes(self):
        self.assertEqual(len(FIXTURES), 39)
        before = {p.name: (published_bytes(p), report_html(json.loads(p.read_text())),
                           render(json.loads(p.read_text()))) for p in FIXTURES}
        self.change_everything()
        for path in FIXTURES:
            with self.subTest(path.name):
                stored = json.loads(path.read_text())
                self.assertEqual((published_bytes(path), report_html(stored), render(stored)), before[path.name])

    def test_old_reports_keep_their_view_model_meaning_after_the_changes(self):
        """Stage 2: values, levels, severities, states and findings of the view model do not move."""
        import sakura_reports_view as view

        def meaning(path):
            out = view.build(publish.project(json.loads(path.read_text()), path.stem))
            return {
                "verdict": [out["verdict"][k] for k in ("highest", "total", "severity_counts", "coverage")],
                "findings": [[g["severity"], g["rule_id"], [(i["host"], i["value"] and i["value"]["value"],
                                                             i["value"] and i["value"]["levels"]) for i in g["items"]]]
                             for g in out["findings"]["groups"]],
                "matrix": [[c["state"] for c in r["cells"]] for r in out["matrix"]["rows"]],
                "figures": [[f["title"], f.get("bands"), [(r.get("label"), r.get("value"), r.get("severity"))
                                                          for r in f.get("rows") or [] if isinstance(r, dict)]]
                            for g in out["summary"]["groups"] for f in g["figures"]],
                "tiles": [[t["stat"], t["value"], t["missing"]] for g in out["summary"]["groups"] for t in g["tiles"]],
            }

        before = {p.name: meaning(p) for p in FIXTURES}
        self.change_everything()
        for path in FIXTURES:
            with self.subTest(path.name):
                self.assertEqual(meaning(path), before[path.name])

    def test_old_keys_keep_their_labels_and_units_at_their_version(self):
        keys = {}
        for path in FIXTURES:
            for r in json.loads(path.read_text())["runs"]:
                for e in r["events"]:
                    if e["type"] == "operations" and r["playbook"] == DIAG:
                        for key in e["metrics"]:
                            keys[key] = registry.field_spec(DIAG, key, None, r.get("metric_contract_version"))
        self.assertIn("Swap total MiB", keys)
        self.change_everything()
        for key, spec in keys.items():
            new = registry.field_spec(DIAG, key, None, 1)
            self.assertEqual({k: new[k] for k in ("unit", "kind", "declaration")},
                             {k: spec[k] for k in ("unit", "kind", "declaration")}, key)


if __name__ == "__main__":
    unittest.main()
