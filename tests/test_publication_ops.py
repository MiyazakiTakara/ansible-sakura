"""Stage 11: publication status, retry, rebuild and retention on the controller (issue #41)."""
import argparse
import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import sakura_cli as cli
import sakura_publication as ops
import sakura_report_lifecycle as life
import sakura_report_link as link
import sakura_report_publish as publish
from sakura_console import DEFAULTS, Store
from sakura_reports_web.store import REMOVED, OK, MISSING, ReportStore

REPO = Path(__file__).resolve().parents[1]
FIXTURES = sorted((REPO / "design" / "sakura-reports" / "fixtures" / "reports").glob("*.json"))


class Controller(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        root = self.tmp / "work"
        root.mkdir()
        (root / "inventory.ini").write_text("[linux]\nnode\n")
        self.store = Store(root)
        self.store.config()
        self.published = self.tmp / "published"
        self.published.mkdir(mode=0o750)
        os.chmod(self.published, 0o750)
        ops.enable(self.store, self.published)
        self.viewer = ReportStore(self.published, os.getuid(), os.stat(self.published).st_gid, strict=False)

    def stored(self, sources=FIXTURES):
        ids = []
        for source in sources:
            report = json.loads(Path(source).read_text())
            path = self.store.history / Path(source).name
            path.write_text(json.dumps(report))
            os.chmod(path, 0o600)
            ids.append(path.stem)
        return ids

    def state(self, report_id):
        return self.viewer.get(report_id)[0]

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(self.store.root, None, list(argv))
        return code, out.getvalue()


class WithdrawTests(Controller):
    def test_a_withdrawn_report_answers_410_and_is_recorded(self):
        ids = self.stored(FIXTURES[:3])
        for path in FIXTURES[:3]:
            publish.publish_file(path, self.published)
        self.assertEqual(self.state(ids[0]), OK)
        self.assertEqual(ops.withdraw(self.store, ids[:2]), 2)
        self.assertEqual([self.state(x) for x in ids], [REMOVED, REMOVED, OK])
        self.assertEqual(set(ops.ledger(self.store)), set(ids[:2]))
        self.assertEqual(os.stat(self.store.base / ops.LEDGER_NAME).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.published / (ids[0] + ops.MARKER_SUFFIX)).st_mode & 0o777, publish.FILE_MODE)
        self.assertEqual(ops.withdraw(self.store, ids[:2]), 0)  # idempotent
        self.assertEqual(self.state(ids[0]), REMOVED)

    def test_markers_and_ledger_stay_bounded(self):
        now = dt.datetime(2026, 12, 16, tzinfo=dt.timezone.utc)
        old = [f"20240101T0000{i:02d}-{i:012x}" for i in range(5)]
        with patch.object(ops, "MAX_MARKERS", 8):
            ops.withdraw(self.store, old, now=now - dt.timedelta(days=ops.MARKER_DAYS + 1))
            self.assertEqual(len(list(self.published.glob("*.removed"))), 5)
            recent = [f"20261201T0000{i:02d}-{i:012x}" for i in range(10)]
            for i, report_id in enumerate(recent):
                ops.withdraw(self.store, [report_id], now=now + dt.timedelta(minutes=i))
            kept = set(ops.ledger(self.store))
            self.assertEqual(kept, set(recent[-8:]))  # older than MARKER_DAYS gone, then the newest 8
            self.assertEqual({p.name[:-8] for p in self.published.glob("*.removed")}, kept)
            self.assertEqual(self.state(old[0]), MISSING)  # 404 once the marker is gone

    def test_never_raises_and_still_records_without_a_usable_directory(self):
        os.chmod(self.published, 0o777)
        self.assertEqual(ops.withdraw(self.store, [Path(FIXTURES[0]).stem]), 0)
        self.assertIn(Path(FIXTURES[0]).stem, ops.ledger(self.store))
        os.chmod(self.published, 0o750)
        (self.store.base / publish.CONFIG_NAME).unlink()
        self.assertEqual(ops.withdraw(self.store, [Path(FIXTURES[1]).stem, "not an id"]), 0)
        (self.store.base / ops.LEDGER_NAME).write_text("{broken")
        self.assertEqual(ops.ledger(self.store), {})
        self.assertEqual(ops.withdraw(self.store, [Path(FIXTURES[2]).stem]), 0)

    def test_housekeeping_retention_withdraws_published_reports(self):
        ids = self.stored()
        for path in FIXTURES:
            publish.publish_file(path, self.published)
        cfg = {**self.store.config(), "report_retention_days": 30, "report_keep_latest": 20}
        rows, _ = life.report_rows(self.store)
        at = life.utcnow() + dt.timedelta(days=400)
        expected = {p.stem for p in life.prune_candidates(cfg, rows, at)}
        self.assertTrue(expected)
        with self.store.lock():
            removed = life.prune_locked(cfg, rows, at, apply=True, store=self.store)
        self.assertEqual(removed, len(expected))
        for report_id in ids:
            self.assertEqual(self.state(report_id), REMOVED if report_id in expected else OK, report_id)
        self.assertEqual(set(ops.ledger(self.store)), expected)

    def test_prune_without_a_store_behaves_as_before(self):
        self.stored()
        cfg = {**self.store.config(), "report_retention_days": 30, "report_keep_latest": 20}
        rows, _ = life.report_rows(self.store)
        at = life.utcnow() + dt.timedelta(days=400)
        life.prune_locked(cfg, rows, at, apply=True)
        self.assertFalse((self.store.base / ops.LEDGER_NAME).exists())


class RebuildTests(Controller):
    def test_rebuild_into_an_empty_directory(self):
        ids = self.stored()
        code, out = self.run_cli("publication", "rebuild")
        self.assertEqual(code, 0)
        self.assertIn(f"Not published: {len(ids)}", out)
        self.assertIn("Preview only", out)
        self.assertEqual(list(self.published.iterdir()), [])
        code, out = self.run_cli("publication", "rebuild", "--apply", "--confirm", "REBUILD")
        self.assertEqual(code, 0, out)
        self.assertTrue(all(self.state(x) == OK for x in ids))
        state = ops.plan(self.store)
        self.assertEqual((len(state["current"]), state["missing"], state["invalid"]), (len(ids), [], []))
        with self.assertRaises(ValueError):
            self.run_cli("publication", "rebuild", "--apply")

    def test_rebuild_never_restores_a_report_removed_by_retention(self):
        ids = self.stored()
        removed = ids[:4]
        ops.withdraw(self.store, removed)
        # An older backup brings the removed sources back, and the publication directory is lost.
        for name in os.listdir(self.published):
            os.unlink(self.published / name)
        ops.rebuild(self.store)
        for report_id in ids:
            self.assertEqual(self.state(report_id), REMOVED if report_id in removed else OK, report_id)
        self.assertEqual(sorted(ops.plan(self.store)["withheld"]), sorted(removed))

    def test_rebuild_skips_current_retention_candidates(self):
        ids = self.stored()
        cfg = {**self.store.config(), "report_retention_days": 30, "report_keep_latest": 20}
        with patch.object(life, "utcnow", return_value=life.utcnow() + dt.timedelta(days=400)), \
                patch.object(Store, "config", return_value=cfg):
            rows, _ = life.report_rows(self.store)
            due = {p.stem for p in life.prune_candidates(cfg, rows, life.utcnow())}
            ops.rebuild(self.store)
        self.assertTrue(due)
        for report_id in ids:
            self.assertEqual(self.state(report_id), MISSING if report_id in due else OK, report_id)

    def test_orphans_are_withdrawn_and_invalid_files_replaced_only_on_request(self):
        ids = self.stored(FIXTURES[:4])
        for path in FIXTURES[:6]:
            publish.publish_file(path, self.published)
        orphans = [Path(p).stem for p in FIXTURES[4:6]]
        bad = self.published / (ids[0] + ".json")
        bad.unlink()
        bad.write_text("{}")
        os.chmod(bad, publish.FILE_MODE)
        state = ops.plan(self.store)
        self.assertEqual((state["orphans"], state["invalid"]), (sorted(orphans), [ids[0]]))
        counts = ops.rebuild(self.store)
        self.assertEqual(counts["withdrawn"], 2)
        self.assertEqual([self.state(x) for x in orphans], [REMOVED, REMOVED])
        self.assertEqual(bad.read_text(), "{}")  # not replaced without --replace
        counts = ops.rebuild(self.store, replace=True)
        self.assertEqual((counts["replaced"], counts["published"]), (1, 1))
        self.assertEqual(self.state(ids[0]), OK)

    def test_retry_publishes_the_queue_and_withdraws_the_ledger(self):
        ids = self.stored(FIXTURES[:3])
        for path in FIXTURES[:3]:
            publish.publish_file(path, self.published)
        os.chmod(self.published, 0o777)
        ops.withdraw(self.store, ids[:1])  # recorded, but the directory refused it
        os.chmod(self.published, 0o750)
        self.assertEqual(self.state(ids[0]), OK)
        code, out = self.run_cli("publication", "retry")
        self.assertEqual(code, 0, out)
        self.assertIn("No playbooks executed and no e-mail sent", out)
        self.assertEqual(self.state(ids[0]), REMOVED)

    def test_status_never_changes_anything(self):
        self.stored(FIXTURES[:3])
        before = sorted(os.listdir(self.published))
        code, out = self.run_cli("publication", "status")
        self.assertEqual(code, 0)
        self.assertIn("Stored reports: 3", out)
        self.assertEqual(sorted(os.listdir(self.published)), before)


class SettingsTests(Controller):
    def test_enable_disable_and_link(self):
        self.assertEqual(publish.configured_directory(self.store), self.published)
        with self.assertRaises(ValueError):
            ops.enable(self.store, self.store.root / "inside")
        self.assertEqual(publish.configured_directory(self.store), self.published)  # unchanged
        code, out = self.run_cli("publication", "link", "status")
        self.assertIn("E-mail link: off", out)
        code, out = self.run_cli("publication", "link", "on", "https://Reports.Example.org/")
        self.assertIn("https://reports.example.org/reports/<report ID>", out)
        self.assertEqual(link.configured_origin(self.store), "https://reports.example.org")
        with self.assertRaises(ValueError):
            self.run_cli("publication", "link", "on", "http://reports.example.org")
        self.run_cli("publication", "link", "off")
        self.assertIsNone(link.configured_origin(self.store))
        self.run_cli("publication", "disable")
        self.assertIsNone(publish.configured_directory(self.store))
        with self.assertRaises(ValueError):
            self.run_cli("publication", "status")


if __name__ == "__main__":
    unittest.main()
