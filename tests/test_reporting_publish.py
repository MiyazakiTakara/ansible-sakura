"""Stage 1 (issue #41): allow-listed, opt-in publication for the report viewer."""
import copy
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

import sakura_report_publish as publish
from sakura_console import Store
from sakura_report_model import stamp
from sakura_report_rules import assessment

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "design" / "sakura-reports" / "fixtures" / "reports"
SECRET = "SyntheticSecret-7f3a"


def run(playbook, metrics, status="OK", host="node", **extra):
    return {"task": playbook, "playbook": playbook, "rc": 0, "expected_hosts": [host],
            "metric_contract_version": 1, "note": "", "events": [
                {"type": "operations", "host": host, "status": status, "metrics": metrics},
                {"type": "stats", "hosts": {host: {"ok": 2}}}], **extra}


def report(*runs, report_id="20261214T070005-0123456789ab"):
    r = {"title": "Synthetic", "target": "node", "started": "2026-12-14T07:00:00+00:00",
         "finished": "2026-12-14T07:00:05+00:00", "runs": list(runs), "status": "OK",
         "delivery": {"status": "Wysłano", "fingerprint": SECRET}}
    stamp(r, report_id)
    r["assessment"] = assessment(r)
    return r


OOM = {"OOM kills last 24h": 0, "Victims": []}


class PublicationDirectory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(os.path.realpath(self.tmp.name)) / "published"
        self.dir.mkdir(mode=0o750)
        os.chmod(self.dir, 0o750)

    def tearDown(self):
        self.tmp.cleanup()

    def published(self, report_id="20261214T070005-0123456789ab"):
        return (self.dir / (report_id + ".json")).read_bytes()


class CompatibilityTests(PublicationDirectory):
    def test_every_synthetic_fixture_publishes_without_withholding(self):
        files = sorted(FIXTURES.glob("*.json"))
        self.assertEqual(len(files), 37)
        for path in files:
            with self.subTest(path.name):
                self.assertEqual(publish.publish_file(path, self.dir), "published")
                source = json.loads(path.read_text())
                out = json.loads(self.published(path.stem))
                self.assertEqual(out["withheld"], {"events": 0, "metrics": 0, "notes": 0, "findings_metric": 0})
                self.assertNotIn("delivery", out)
                self.assertEqual(len(out["runs"]), len(source["runs"]))
                for a, b in zip(out["runs"], source["runs"]):
                    self.assertEqual(len(a["events"]), len(b["events"]))  # event_index stays valid
                if "assessment" in source:
                    # The stored snapshot is copied as saved, never recalculated.
                    self.assertEqual(out["assessment"]["findings"], source["assessment"]["findings"])
                    self.assertEqual(out["assessment"]["checks"], source["assessment"]["checks"])
                else:
                    self.assertNotIn("assessment", out)

    def test_republishing_is_a_no_op_and_output_is_deterministic(self):
        path = sorted(FIXTURES.glob("*.json"))[-1]
        self.assertEqual(publish.publish_file(path, self.dir), "published")
        first = self.published(path.stem)
        mtime = (self.dir / (path.stem + ".json")).stat().st_mtime_ns
        self.assertEqual(publish.publish_file(path, self.dir), "unchanged")
        self.assertEqual(self.published(path.stem), first)
        self.assertEqual((self.dir / (path.stem + ".json")).stat().st_mtime_ns, mtime)

    def test_legacy_report_without_identity_uses_the_file_name(self):
        legacy = [p for p in FIXTURES.glob("*.json") if "report_id" not in json.loads(p.read_text())]
        self.assertEqual(len(legacy), 1)
        self.assertEqual(publish.publish_file(legacy[0], self.dir), "published")
        out = json.loads(self.published(legacy[0].stem))
        self.assertEqual(out["report_id"], legacy[0].stem)
        self.assertIsNone(out["schema_version"])

    def test_source_report_is_not_modified(self):
        r = report(run("oom-audyt.yml", OOM))
        before = copy.deepcopy(r)
        publish.publish(r, self.dir)
        self.assertEqual(r, before)

    def test_future_contract_version_withholds_metrics(self):
        r = report(run("oom-audyt.yml", OOM, metric_contract_version=99))
        publish.publish(r, self.dir)
        event = json.loads(self.published())["runs"][0]["events"][0]
        self.assertEqual(event, {"type": "operations", "host": "node", "status": "OK", "withheld": "contract"})

    def test_rules_v4_policies_pass_through_when_valid(self):
        r = report(run("oom-audyt.yml", OOM))
        r["assessment"]["policies"] = [{"name": "disk", "unit": "percent", "direction": "higher_is_worse",
                                        "warning": 75, "high": 90, "rule_id": "disk.capacity"}]
        publish.publish(r, self.dir)
        self.assertEqual(json.loads(self.published())["assessment"]["policies"], r["assessment"]["policies"])


class IsolationTests(PublicationDirectory):
    def assert_absent(self, *needles):
        data = self.published().decode("utf-8")
        for needle in needles:
            self.assertNotIn(needle, data)

    def test_unregistered_playbook_publishes_no_metric_key_or_value(self):
        r = report(run("nieznany-audyt.yml", {"Api token": SECRET, "Disk percent /": 99}))
        publish.publish(r, self.dir)
        out = json.loads(self.published())
        self.assertFalse(out["runs"][0]["registered"])
        self.assertEqual(out["runs"][0]["events"][0],
                         {"type": "operations", "host": "node", "status": "OK", "withheld": "unregistered"})
        self.assert_absent(SECRET, "Api token", "Disk percent")

    def test_unregistered_metric_of_registered_playbook_withholds_the_event(self):
        r = report(run("oom-audyt.yml", OOM))
        # Simulate an old or tampered file: collection would have rejected this event.
        r["runs"][0]["events"][0]["metrics"]["Leaked field"] = SECRET
        publish.publish(r, self.dir)
        out = json.loads(self.published())
        self.assertEqual(out["runs"][0]["events"][0]["withheld"], "invalid")
        self.assertEqual(out["withheld"]["metrics"], 1)
        self.assert_absent(SECRET, "Leaked field", "OOM kills")

    def test_finding_metric_is_dropped_when_its_measurement_is_withheld(self):
        r = report(run("oom-audyt.yml", {"OOM kills last 24h": 3, "Victims": ["demo"]}, "WARNING"))
        self.assertEqual(r["assessment"]["findings"][0]["metric"], "OOM kills last 24h")
        r["runs"][0]["events"][0]["metrics"]["Victims"] = ["<" + SECRET + ">"]
        publish.publish(r, self.dir)
        finding = json.loads(self.published())["assessment"]["findings"][0]
        self.assertNotIn("metric", finding)
        self.assertEqual(finding["rule_id"], "memory.oom")
        self.assert_absent(SECRET, "OOM kills")

    def test_unknown_fields_events_and_notes_are_dropped(self):
        r = report(run("oom-audyt.yml", OOM, stdout=SECRET, note="Unable to open /home/admin/.ssh/id_ed25519"))
        r["inventory"] = {"node": {"ansible_host": "10.0.0.5", "password": SECRET}}
        r["runs"][0]["events"].insert(1, {"type": "callback", "host": "node", "stderr": SECRET})
        r["runs"][0]["events"].append({"type": "failure", "host": "node", "ignored": False, "msg": SECRET})
        publish.publish(r, self.dir, r["report_id"])
        out = json.loads(self.published())
        self.assertEqual(out["runs"][0]["events"][1], {"type": "withheld"})
        self.assertEqual(out["runs"][0]["events"][3], {"type": "failure", "host": "node", "ignored": False})
        self.assertEqual(out["runs"][0]["note"], "Details withheld.")
        self.assert_absent(SECRET, "inventory", "10.0.0.5", "stdout", "/home/admin", "fingerprint")

    def test_hostile_host_and_application_notes_are_withheld(self):
        r = report(run("oom-audyt.yml", OOM))
        r["runs"][0]["events"].append({"type": "unreachable", "host": "../../etc/passwd"})
        r["application_checks"] = [{"host": "node", "playbook": "librenms-diagnostyka.yml", "phase": "Before",
                                    "status": "UNKNOWN", "metrics": {"Secret": SECRET},
                                    "note": "<script>alert(1)</script>"}]
        publish.publish(r, self.dir)
        out = json.loads(self.published())
        self.assertEqual(out["runs"][0]["events"][-1], {"type": "withheld"})
        self.assertEqual(out["application_checks"][0]["metrics"], {})
        self.assertEqual(out["application_checks"][0]["note"], "Details withheld.")
        self.assert_absent(SECRET, "<script>", "etc/passwd")


class RefusalTests(PublicationDirectory):
    def refused(self, code, *args, **kwargs):
        with self.assertRaises(publish.Refused) as ctx:
            publish.publish(*args, **kwargs)
        self.assertEqual(ctx.exception.code, code)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_malformed_reports_are_refused(self):
        good = report(run("oom-audyt.yml", OOM))
        cases = {
            "title": lambda r: r.update(title=""),
            "status": lambda r: r.update(status="MAYBE"),
            "started": lambda r: r.update(started="yesterday"),
            "runs": lambda r: r.update(runs={}),
            "rc": lambda r: r["runs"][0].update(rc="0"),
            "playbook": lambda r: r["runs"][0].update(playbook="../x.yml"),
            "severity": lambda r: r["assessment"]["findings"].append(
                {"run_id": None, "check": None, "host": None, "phase": "report",
                 "rule_id": "report.error", "severity": "urgent", "recommendation": "Review."}),
            "counts": lambda r: r["assessment"].update(severity_counts={}),
            "policy": lambda r: r["assessment"].update(policies=[{"name": "disk", "unit": "percent",
                                                                  "direction": "up", "warning": 1, "high": 2}]),
        }
        for name, change in cases.items():
            with self.subTest(name):
                r = copy.deepcopy(good)
                change(r)
                self.refused("malformed", r, self.dir)
        self.refused("invalid_id", good, self.dir, "../20261214T070005-0123456789ab")
        self.refused("id_mismatch", good, self.dir, "20261214T070005-ffffffffffff")
        self.refused("malformed", "not a report", self.dir, "20261214T070005-0123456789ab")

    def test_oversized_output_and_input_are_refused(self):
        with patch.object(publish, "MAX_OUTPUT_BYTES", 100):
            self.refused("too_large", report(run("oom-audyt.yml", OOM)), self.dir)
        source = self.dir.parent / "20261214T070005-0123456789ab.json"
        source.write_text(json.dumps(report(run("oom-audyt.yml", OOM))))
        with patch.object(publish, "MAX_INPUT_BYTES", 100):
            with self.assertRaises(publish.Refused) as ctx:
                publish.publish_file(source, self.dir)
        self.assertEqual(ctx.exception.code, "too_large")

    def test_non_json_and_nan_sources_are_refused(self):
        for name, body in (("20261214T070005-000000000001", "{not json"),
                           ("20261214T070005-000000000002", '{"title": NaN}')):
            source = self.dir.parent / (name + ".json")
            source.write_text(body)
            with self.assertRaises(publish.Refused) as ctx:
                publish.publish_file(source, self.dir)
            self.assertEqual(ctx.exception.code, "malformed")

    def test_duplicate_id_with_different_content_is_refused_and_kept(self):
        first = report(run("oom-audyt.yml", OOM))
        publish.publish(first, self.dir)
        original = self.published()
        second = report(run("oom-audyt.yml", {"OOM kills last 24h": 1, "Victims": ["demo"]}, "WARNING"))
        with self.assertRaises(publish.Refused) as ctx:
            publish.publish(second, self.dir)
        self.assertEqual(ctx.exception.code, "conflict")
        self.assertEqual(self.published(), original)

    def test_symlinks_and_unsafe_directories_are_refused(self):
        r = report(run("oom-audyt.yml", OOM))
        link = self.dir.parent / "link"
        link.symlink_to(self.dir)
        for directory in (link, Path("relative/dir"), self.dir / "missing"):
            with self.subTest(str(directory)):
                with self.assertRaises(publish.Refused) as ctx:
                    publish.publish(r, directory)
                self.assertEqual(ctx.exception.code, "unsafe_directory")
        os.chmod(self.dir, 0o777)
        with self.assertRaises(publish.Refused):
            publish.publish(r, self.dir)
        os.chmod(self.dir, 0o750)
        outside = self.dir.parent / "outside.json"
        outside.write_text("{}")
        (self.dir / (r["report_id"] + ".json")).symlink_to(outside)
        with self.assertRaises(publish.Refused) as ctx:
            publish.publish(r, self.dir)
        self.assertEqual(ctx.exception.code, "conflict")
        self.assertEqual(outside.read_text(), "{}")

    def test_symlinked_source_file_is_refused(self):
        real = self.dir.parent / "real.json"
        real.write_text(json.dumps(report(run("oom-audyt.yml", OOM))))
        source = self.dir.parent / "20261214T070005-0123456789ab.json"
        source.symlink_to(real)
        with self.assertRaises(publish.Refused) as ctx:
            publish.publish_file(source, self.dir)
        self.assertEqual(ctx.exception.code, "unsafe_source")

    def test_written_file_is_atomic_private_to_the_viewer_group(self):
        publish.publish(report(run("oom-audyt.yml", OOM)), self.dir)
        names = [p.name for p in self.dir.iterdir()]
        self.assertEqual(names, ["20261214T070005-0123456789ab.json"])  # no temporary file left
        mode = stat.S_IMODE((self.dir / names[0]).stat().st_mode)
        self.assertEqual(mode, 0o640)


class OptInTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(os.path.realpath(self.tmp.name)) / "work"
        self.root.mkdir()
        (self.root / "inventory.ini").write_text("[linux]\nnode\n")
        self.store = Store(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def saved(self, r, cfg):
        with patch("sakura_console.uuid.uuid4") as uid, patch("sakura_console.dt") as clock, \
                patch.object(Store, "deliver") as deliver:
            uid.return_value.hex = "0123456789ab" + "0" * 20
            clock.datetime.now.return_value.strftime.return_value = "20261214T070005"
            self.store.save_report(r, cfg)
        path, = self.store.reports()
        return path.read_bytes(), deliver

    def test_without_configuration_save_report_is_unchanged(self):
        r = {"title": "Synthetic", "target": "node", "started": "2026-12-14T07:00:00+00:00",
             "finished": "2026-12-14T07:00:05+00:00", "runs": [run("oom-audyt.yml", OOM)],
             "status": "OK", "delivery": {"status": "Nie wysłano"}}
        with patch("sakura_report_publish.publish", side_effect=AssertionError("must not publish")):
            data, deliver = self.saved(copy.deepcopy(r), {"smtp_host": "mail"})
        deliver.assert_called_once()
        self.assertEqual(sorted(p.name for p in self.store.base.iterdir()), ["reports"])
        self.assertEqual(publish.after_save(self.store, json.loads(data)), "disabled")
        # Same bytes as the stored report built without the hook.
        expected = copy.deepcopy(r)
        stamp(expected, "20261214T070005-0123456789ab")
        expected["assessment"] = assessment(expected)
        self.assertEqual(json.loads(data), expected)

    def configure(self, directory):
        config = self.store.base / publish.CONFIG_NAME
        config.write_text(json.dumps({"version": 1, "directory": str(directory)}))
        os.chmod(config, 0o600)

    def test_configured_publication_runs_after_save_and_before_mail(self):
        target = Path(self.tmp.name).resolve() / "published"
        target.mkdir(mode=0o750)
        self.configure(target)
        r = {"title": "Synthetic", "target": "node", "started": "2026-12-14T07:00:00+00:00",
             "finished": "2026-12-14T07:00:05+00:00", "runs": [run("oom-audyt.yml", OOM)],
             "status": "OK", "delivery": {"status": "Nie wysłano"}}
        data, deliver = self.saved(r, {"smtp_host": "mail"})
        deliver.assert_called_once()
        self.assertTrue((target / "20261214T070005-0123456789ab.json").is_file())
        self.assertNotIn(b"publication", data)  # the stored report is not annotated
        status = json.loads((self.store.base / publish.STATUS_NAME).read_text())
        self.assertEqual(status["result"], "published")

    def test_publication_failure_never_blocks_report_or_mail(self):
        self.configure(self.root / "missing-directory")
        r = {"title": "Synthetic", "target": "node", "started": "2026-12-14T07:00:00+00:00",
             "finished": "2026-12-14T07:00:05+00:00", "runs": [run("oom-audyt.yml", OOM)],
             "status": "OK", "delivery": {"status": "Nie wysłano"}}
        with self.assertLogs("sakura.reports.publish", "WARNING") as logs:
            data, deliver = self.saved(r, {"smtp_host": "mail"})
        deliver.assert_called_once()
        self.assertIn(b"Synthetic", data)
        self.assertIn("unsafe_directory", logs.output[0])
        self.assertNotIn(str(self.root), logs.output[0])

    def test_internal_error_is_contained(self):
        target = Path(self.tmp.name).resolve() / "published"
        target.mkdir(mode=0o750)
        self.configure(target)
        with patch("sakura_report_publish.project", side_effect=RuntimeError(SECRET)):
            with self.assertLogs("sakura.reports.publish", "WARNING") as logs:
                result = publish.after_save(self.store, {"report_id": "20261214T070005-0123456789ab"})
        self.assertEqual(result, "refused:internal_error")
        self.assertNotIn(SECRET, "".join(logs.output))

    def test_unsafe_configuration_is_refused(self):
        for directory in (self.store.base / "pub", self.root, Path("/tmp/../etc"), "relative"):
            with self.subTest(str(directory)):
                self.configure(directory)
                with self.assertRaises(publish.Refused):
                    publish.configured_directory(self.store)
        config = self.store.base / publish.CONFIG_NAME
        os.chmod(config, 0o644)
        with self.assertRaises(publish.Refused) as ctx:
            publish.configured_directory(self.store)
        self.assertEqual(ctx.exception.code, "invalid_config")


if __name__ == "__main__":
    unittest.main()
