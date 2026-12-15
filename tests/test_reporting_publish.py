"""Stage 1 (issue #41): allow-listed, opt-in publication for the report viewer."""
import ast
import copy
import json
import multiprocessing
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
SCALE = ROOT / "design" / "sakura-reports" / "fixtures" / "scale"
NOTHING_WITHHELD = {"events": 0, "metrics": 0, "notes": 0, "findings_metric": 0, "titles": 0, "recommendations": 0,
                    "policies": 0}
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
        files = sorted(FIXTURES.glob("*.json")) + sorted(SCALE.glob("*.json"))
        self.assertEqual(len(files), 39)
        for path in files:
            with self.subTest(path.name):
                self.assertEqual(publish.publish_file(path, self.dir), "published")
                source = json.loads(path.read_text())
                out = json.loads(self.published(path.stem))
                # One synthetic gate note is not a message the runner writes, so it is withheld.
                notes = 1 if path.stem == "20261210T210650-e57b93f3cfc7" else 0
                self.assertEqual(out["withheld"], {**NOTHING_WITHHELD, "notes": notes})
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
        self.assertEqual(out["runs"][0]["note"], publish.NOTE_WITHHELD)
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
        self.assertEqual(out["application_checks"][0]["note"], publish.NOTE_WITHHELD)
        self.assert_absent(SECRET, "<script>", "etc/passwd")


class PublishedModeTests(PublicationDirectory):
    """The viewer re-projects published files with ``published=True`` (stage 3 review)."""

    def censored(self):
        big = json.loads((FIXTURES / "20261214T054005-550c618a9261.json").read_text())
        nginx = next(e for r_ in big["runs"] if r_["playbook"] == "nginx-diagnostyka.yml" for e in r_["events"]
                     if e["type"] == "operations")["metrics"]
        r = report(run("nginx-diagnostyka.yml", dict(nginx, **{"HTTP check": "Response received ghp_" + "a1" * 15})),
                   run("nieznany-audyt.yml", {"Disk percent /": 99}),
                   run("oom-audyt.yml", dict(OOM, extra=1)))
        r["application_checks"] = [{"host": "node", "playbook": "nginx-diagnostyka.yml", "phase": "After",
                                    "status": "OK", "note": "", "metrics": {"Unknown": 1}}]
        return r

    def test_every_marker_survives_re_projection(self):
        r = self.censored()
        out = publish.project(r, r["report_id"])
        reasons = [e.get("withheld") for run_ in out["runs"] for e in run_["events"] if e["type"] == "operations"]
        self.assertEqual(reasons, ["suspected_secret", "unregistered", "invalid"])
        self.assertEqual(out["application_checks"][0]["withheld"], "invalid")
        source = {k: v for k, v in out.items() if k not in ("publication_version", "report_id", "withheld")}
        again = publish.project(json.loads(json.dumps(source)), r["report_id"], published=True)
        self.assertEqual(again.pop("withheld")["metrics"], out.pop("withheld")["metrics"])
        self.assertEqual(again, out)

    def test_publication_itself_never_trusts_markers(self):
        r = self.censored()
        event = r["runs"][0]["events"][0]
        event.pop("metrics")
        event["withheld"] = "suspected_secret"
        r["application_checks"][0].update(metrics={}, withheld="unregistered")
        out = publish.project(r, r["report_id"])
        self.assertEqual(out["runs"][0]["events"][0]["withheld"], "invalid")
        self.assertNotIn("withheld", out["application_checks"][0])
        self.assertEqual(set(out["withheld"]), set(publish.WITHHELD_KEYS))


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
            "policy": lambda r: r["assessment"].update(policies=["disk"]),
            "policy key": lambda r: r["assessment"].update(policies=[{"name": "disk", "unit": "percent",
                                                                      "direction": "higher_is_worse", "warning": 1,
                                                                      "high": 2, "script": "x"}]),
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
        for mode in (0o777, 0o770, 0o755, 0o751):
            with self.subTest(oct(mode)):
                os.chmod(self.dir, mode)
                with self.assertRaises(publish.Refused) as ctx:
                    publish.publish(r, self.dir)
                self.assertEqual(ctx.exception.code, "unsafe_directory")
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


class ScaleTests(PublicationDirectory):
    def test_both_40_host_reports_publish_completely(self):
        files = sorted(SCALE.glob("*.json"))
        self.assertEqual([p.stem for p in files], ["20261213T210450-acabd8b6fdbe", "20261214T041831-d8bf9711699c"])
        for path in files:
            with self.subTest(path.name):
                source = json.loads(path.read_text())
                self.assertEqual(len(source["profile"]["expected_hosts"]), 40)
                self.assertEqual(publish.publish_file(path, self.dir), "published")
                out = json.loads(self.published(path.stem))
                self.assertEqual(out["withheld"], NOTHING_WITHHELD)
                self.assertEqual(out["assessment"], source["assessment"])
                for a, b in zip(out["runs"], source["runs"]):
                    measured = [e for e in b["events"] if e["type"] == "operations"]
                    self.assertEqual([e for e in a["events"] if e["type"] == "operations"], measured)
                hosts = {e["host"] for r in out["runs"] for e in r["events"] if "host" in e}
                self.assertEqual(len(hosts), 40)
                self.assertLess(len(self.published(path.stem)), publish.MAX_OUTPUT_BYTES)


class FreeTextTests(PublicationDirectory):
    """Character validation alone is not enough for free text (stage 1 review)."""

    def assert_absent(self, *needles):
        data = self.published().decode("utf-8")
        for needle in needles:
            self.assertNotIn(needle, data)

    def test_exception_text_in_notes_is_withheld_even_with_safe_characters(self):
        for note in ("Unsafe file permissions or links: /etc/sakura/vault.key",
                     "Invalid target webprod01 password Hunter2Hunter2",
                     "Configure a dedicated unattended SSH key.",
                     "Execution failed for db-01 with token abc"):
            with self.subTest(note):
                r = report(run("oom-audyt.yml", OOM, note=note))
                publish.publish(r, self.dir)
                out = json.loads(self.published())
                self.assertEqual(out["runs"][0]["note"], publish.NOTE_WITHHELD)
                self.assertEqual(out["withheld"]["notes"], 1)
                (self.dir / (r["report_id"] + ".json")).unlink()

    def test_runner_notes_and_combinations_are_kept(self):
        for note in ("Job timed out or was interrupted. Report measurement contract rejected 2 event(s).",
                     "Unable to run: OSError", "Missing required settings: sakura_moodle_url, sakura_moodle_cron_max_age"):
            self.assertTrue(publish.NOTE.fullmatch(note), note)

    def test_every_note_written_by_the_runner_is_publishable(self):
        sources = ["sakura_console.py", "sakura_playbooks.py", "sakura_report_profiles.py",
                   "sakura_maintenance_gate.py"]
        found = set()
        for name in sources:
            tree = ast.parse((ROOT / name).read_text())
            for node in ast.walk(tree):
                values = []
                if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", None)) in (
                        "unexecuted", "record"):
                    values = node.args[1:] if getattr(node.func, "id", None) == "unexecuted" else node.args[4:5]
                elif isinstance(node, ast.Dict):
                    values = [v for k, v in zip(node.keys, node.values)
                              if isinstance(k, ast.Constant) and k.value == "note"]
                elif isinstance(node, ast.Assign) and any(
                        (isinstance(t, ast.Name) and t.id in ("stop", "note")) or
                        (isinstance(t, ast.Subscript) and getattr(t.slice, "value", None) in ("note",)) or
                        (isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and t.value.id == "problems")
                        for t in node.targets):
                    values = [node.value]
                for value in values:
                    if isinstance(value, ast.IfExp):
                        value = [value.body, value.orelse]
                    for v in value if isinstance(value, list) else [value]:
                        if isinstance(v, ast.Constant) and isinstance(v.value, str) and v.value:
                            found.add(v.value)
                        elif isinstance(v, ast.BinOp) and isinstance(v.left, ast.Constant):
                            found.add(v.left.value)
        found.discard("Untrusted detail")
        self.assertGreaterEqual(len(found), 20)
        # Concatenated messages end with an exception class or setting names.
        missing = sorted(n for n in found if not any(
            publish.NOTE.fullmatch(n + tail) for tail in ("", "OSError", "sakura_setting")))
        self.assertEqual(missing, [])

    def test_recommendations_must_be_known_rule_texts(self):
        r = report(run("oom-audyt.yml", {"OOM kills last 24h": 2, "Victims": ["demo"]}, "WARNING"))
        r["assessment"]["findings"][0]["recommendation"] = "Rotate the key AKIAABCDEFGHIJKLMNOP now."
        publish.publish(r, self.dir)
        out = json.loads(self.published())
        self.assertEqual(out["assessment"]["findings"][0]["recommendation"], publish.RECOMMENDATION_WITHHELD)
        self.assertEqual(out["withheld"]["recommendations"], 1)
        self.assert_absent("AKIA")

    def test_current_rules_texts_are_all_in_the_catalogue(self):
        tree = ast.parse((ROOT / "sakura_report_rules.py").read_text())
        texts = {a.value for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and getattr(node.func, "id", None) in ("add", "measure", "above")
                 for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str) and " " in a.value}
        self.assertTrue(texts)
        self.assertEqual(texts - publish.RECOMMENDATIONS, set())

    def test_credential_shaped_titles_are_replaced(self):
        for title in ("Nightly password=Hunter2", "Deploy ghp_" + "a1" * 12, "Backup -----BEGIN KEY",
                      "Sync https://svc:pa55@example.org", "Token X9kLmQ2vR7tY4wZ8nB3cD6fG"):
            with self.subTest(title):
                r = report(run("oom-audyt.yml", OOM))
                r["title"] = title
                publish.publish(r, self.dir)
                out = json.loads(self.published())
                self.assertEqual(out["title"], publish.TITLE_FALLBACK)
                self.assertEqual(out["withheld"]["titles"], 1)
                (self.dir / (r["report_id"] + ".json")).unlink()
        for title in ("Daily report", "Weekly security review", "aktualizacje-pakiety.yml | Run report",
                      "Comprehensive diagnostics (web-01 group)"):
            self.assertFalse(publish.secret_like(title), title)

    def test_credential_shaped_value_in_a_registered_text_field_is_withheld(self):
        metrics = {"Mode": "Verify", "Result": "Archive verified", "Archive": "token: X9kLmQ2vR7tY4wZ8",
                   "Archive bytes": 1, "SHA256 verification": "OK", "Archive structure": "Readable",
                   "Restore test": "Not performed"}
        r = report(run("backup-weryfikacja.yml", metrics))
        publish.publish(r, self.dir)
        event = json.loads(self.published())["runs"][0]["events"][0]
        self.assertEqual(event["withheld"], "suspected_secret")
        self.assert_absent("X9kLmQ2vR7tY4wZ8", "Archive verified")


def _publish_same(args):
    report_json, directory = args
    try:
        return publish.publish(json.loads(report_json), directory)
    except publish.Refused as exc:
        return "refused:" + exc.code


class ConcurrencyAndRetryTests(PublicationDirectory):
    def test_concurrent_publication_of_one_report_publishes_exactly_once(self):
        r = json.dumps(report(run("oom-audyt.yml", OOM)))
        with multiprocessing.get_context("fork").Pool(8) as pool:
            results = pool.map(_publish_same, [(r, str(self.dir))] * 24)
        self.assertEqual(results.count("published"), 1)
        self.assertEqual(results.count("unchanged"), 23)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["20261214T070005-0123456789ab.json"])
        json.loads(self.published())

    def test_concurrent_conflicting_publications_keep_one_complete_file(self):
        a = json.dumps(report(run("oom-audyt.yml", OOM)))
        b = json.dumps(report(run("oom-audyt.yml", {"OOM kills last 24h": 1, "Victims": ["x"]}, "WARNING")))
        with multiprocessing.get_context("fork").Pool(8) as pool:
            results = pool.map(_publish_same, [(a, str(self.dir)), (b, str(self.dir))] * 8)
        self.assertEqual(results.count("published"), 1)
        self.assertEqual(results.count("published") + results.count("unchanged") + results.count("refused:conflict"), 16)
        self.assertIn(self.published(), (publish.encode(publish.project(json.loads(a), json.loads(a)["report_id"])),
                                         publish.encode(publish.project(json.loads(b), json.loads(b)["report_id"]))))

    def test_interrupted_publication_leaves_no_partial_file_and_is_cleaned(self):
        r = report(run("oom-audyt.yml", OOM))
        stale = self.dir / ("." + r["report_id"] + ".deadbeefdeadbeef.tmp")
        stale.write_text('{"partial":')
        fresh = self.dir / ("." + r["report_id"] + ".0123456789abcdef.tmp")
        fresh.write_text('{"in progress":')
        os.utime(stale, (0, 0))
        with patch("sakura_report_publish.os.link", side_effect=OSError("disk full")):
            with self.assertRaises(publish.Refused) as ctx:
                publish.publish(r, self.dir)
        self.assertEqual(ctx.exception.code, "io_error")
        # The stale and the new temporary file are removed; a concurrent writer's fresh one is kept.
        self.assertEqual(list(self.dir.iterdir()), [fresh])
        fresh.unlink()
        self.assertEqual(publish.publish(r, self.dir), "published")

    def test_existing_file_with_wrong_mode_is_reported(self):
        r = report(run("oom-audyt.yml", OOM))
        publish.publish(r, self.dir)
        os.chmod(self.dir / (r["report_id"] + ".json"), 0o644)
        with self.assertRaises(publish.Refused) as ctx:
            publish.publish(r, self.dir)
        self.assertEqual(ctx.exception.code, "unsafe_file")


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

    def synthetic(self, title="Synthetic"):
        return {"title": title, "target": "node", "started": "2026-12-14T07:00:00+00:00",
                "finished": "2026-12-14T07:00:05+00:00", "runs": [run("oom-audyt.yml", OOM)],
                "status": "OK", "delivery": {"status": "Nie wysłano"}}

    def status(self):
        return json.loads((self.store.base / publish.STATUS_NAME).read_text())

    def test_failed_publication_is_queued_and_retried_later(self):
        target = Path(self.tmp.name).resolve() / "published"
        self.configure(target)
        with self.assertLogs("sakura.reports.publish", "WARNING"):
            self.saved(self.synthetic(), {"smtp_host": ""})
        first, = self.store.reports()
        self.assertEqual(self.status()["pending"], [first.stem])
        self.assertEqual(stat.S_IMODE((self.store.base / publish.STATUS_NAME).stat().st_mode), 0o600)
        target.mkdir(mode=0o750)
        r = self.synthetic()
        with patch("sakura_console.uuid.uuid4") as uid, patch.object(Store, "deliver"):
            uid.return_value.hex = "ffffffffffff" + "0" * 20
            self.store.save_report(r, {"smtp_host": ""})
        self.assertEqual(sorted(p.name for p in target.iterdir()),
                         sorted(p.name for p in self.store.reports()))
        self.assertEqual(self.status()["pending"], [])
        self.assertEqual(publish.retry_pending(self.store), [])

    def test_retry_pending_without_a_new_report(self):
        target = Path(self.tmp.name).resolve() / "published"
        self.configure(target)
        with self.assertLogs("sakura.reports.publish", "WARNING"):
            self.saved(self.synthetic(), {"smtp_host": ""})
        with self.assertLogs("sakura.reports.publish", "WARNING"):
            self.assertEqual(len(publish.retry_pending(self.store)), 1)  # still missing: kept
        target.mkdir(mode=0o750)
        self.assertEqual(publish.retry_pending(self.store), [])
        self.assertEqual(len(list(target.iterdir())), 1)

    def test_content_refusals_are_not_retried(self):
        target = Path(self.tmp.name).resolve() / "published"
        target.mkdir(mode=0o750)
        self.configure(target)
        bad = {"report_id": "20261214T070005-0123456789ab", "title": "x", "status": "MAYBE", "runs": []}
        with self.assertLogs("sakura.reports.publish", "WARNING"):
            self.assertEqual(publish.after_save(self.store, bad), "refused:malformed")
        self.assertEqual(self.status()["pending"], [])

    def test_failed_publication_leaves_report_and_mail_identical_to_disabled(self):
        disabled, deliver_off = self.saved(self.synthetic(), {"smtp_host": "mail"})
        report_off = deliver_off.call_args.args[1]
        failures = {
            "missing directory": lambda: self.configure(self.root / "missing"),
            "unsafe configuration": lambda: (self.store.base / publish.CONFIG_NAME).write_text("{}"),
        }
        for name, setup in failures.items():
            with self.subTest(name):
                for path in self.store.reports():
                    path.unlink()
                setup()
                with self.assertLogs("sakura.reports.publish", "WARNING"):
                    data, deliver = self.saved(self.synthetic(), {"smtp_host": "mail"})
                self.assertEqual(data, disabled)
                self.assertEqual(deliver.call_args.args[1], report_off)
                self.assertEqual(deliver.call_args.args[2], {"smtp_host": "mail"})
        for path in self.store.reports():
            path.unlink()
        target = Path(self.tmp.name).resolve() / "published"
        target.mkdir(mode=0o750)
        self.configure(target)
        (self.store.base / publish.STATUS_NAME).unlink()
        (self.store.base / publish.STATUS_NAME).mkdir()  # the status file cannot be written either
        with patch("sakura_report_publish.os.link", side_effect=OSError("disk full")), \
                self.assertLogs("sakura.reports.publish", "WARNING") as logs:
            data, deliver = self.saved(self.synthetic(), {"smtp_host": "mail"})
        self.assertEqual(data, disabled)
        self.assertEqual(deliver.call_args.args[1], report_off)
        self.assertIn("io_error", logs.output[0])
        self.assertNotIn("disk full", "".join(logs.output))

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
