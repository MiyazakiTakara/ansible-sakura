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

    def test_the_register_is_lasting_and_the_410_markers_are_bounded(self):
        now = dt.datetime(2026, 12, 16, tzinfo=dt.timezone.utc)
        old = [f"20240101T0000{i:02d}-{i:012x}" for i in range(5)]
        with patch.object(ops, "MAX_MARKERS", 8):
            ops.withdraw(self.store, old, now=now - dt.timedelta(days=ops.MARKER_DAYS + 1))
            self.assertEqual(len(list(self.published.glob("*.removed"))), 5)
            recent = [f"20261201T0000{i:02d}-{i:012x}" for i in range(10)]
            for i, report_id in enumerate(recent):
                ops.withdraw(self.store, [report_id], now=now + dt.timedelta(minutes=i))
            # The register keeps every removal; markers only the newest 8 within MARKER_DAYS.
            self.assertEqual(set(ops.ledger(self.store)), set(old) | set(recent))
            self.assertEqual({p.name[:-8] for p in self.published.glob("*.removed")}, set(recent[-8:]))
            self.assertEqual(self.state(old[0]), MISSING)  # 404 once the marker is gone
        # Even without its marker, a registered report is never published again.
        source = json.loads(Path(FIXTURES[0]).read_text())
        stem = Path(FIXTURES[0]).stem
        ops.withdraw(self.store, [stem], now=now - dt.timedelta(days=ops.MARKER_DAYS + 5))
        (self.published / (stem + ".removed")).unlink(missing_ok=True)
        self.stored(FIXTURES[:1])
        self.assertIn(stem, ops.plan(self.store, now)["withheld"])
        ops.rebuild(self.store, now=now)
        self.assertEqual(self.state(stem), MISSING)
        self.assertIsInstance(source, dict)

    def test_full_capacity(self):
        """5000 markers and a register at its declared capacity are read, written and trimmed."""
        now = dt.datetime(2026, 12, 16, tzinfo=dt.timezone.utc)
        start = now - dt.timedelta(days=300)
        ids = [f"20260101T{i // 3600:02d}{i // 60 % 60:02d}{i % 60:02d}-{i:012x}" for i in range(ops.MAX_MARKERS + 50)]
        ops.withdraw(self.store, ids[:ops.MAX_MARKERS], now=start)
        self.assertEqual(len(list(self.published.glob("*.removed"))), ops.MAX_MARKERS)
        self.assertEqual(len(ops.ledger(self.store)), ops.MAX_MARKERS)
        ops.withdraw(self.store, ids[ops.MAX_MARKERS:], now=start + dt.timedelta(days=1))
        self.assertEqual(len(list(self.published.glob("*.removed"))), ops.MAX_MARKERS)
        self.assertEqual(len(ops.ledger(self.store)), ops.MAX_MARKERS + 50)
        # The whole declared capacity: MAX_REMOVED IDs fit the size limit and read back exactly.
        full = {f"{20200101 + i // 1000000:08d}T{i // 10000 % 100:02d}{i // 100 % 100:02d}{i % 100:02d}-{i:012x}":
                (now - dt.timedelta(seconds=i)).isoformat(timespec="seconds") for i in range(ops.MAX_REMOVED)}
        ops._save_ledger(self.store, full)
        path = self.store.base / ops.LEDGER_NAME
        self.assertLessEqual(path.stat().st_size, ops.MAX_REGISTER_BYTES)
        self.assertEqual(ops.ledger(self.store), full)
        newer = "20991231T235959-ffffffffffff"
        ops._save_ledger(self.store, {**full, newer: (now + dt.timedelta(days=1)).isoformat(timespec="seconds")})
        kept = ops.ledger(self.store)
        self.assertEqual(len(kept), ops.MAX_REMOVED)
        self.assertIn(newer, kept)
        self.assertNotIn(max(full, key=lambda k: (now - dt.datetime.fromisoformat(full[k]))), kept)  # oldest left
        with open(path, "a") as stream:
            stream.write(" " * (ops.MAX_REGISTER_BYTES - path.stat().st_size + 1))
        with self.assertRaisesRegex(ops.RegisterDamaged, "larger than"):
            ops.ledger(self.store)

    def test_never_raises_and_still_records_without_a_usable_directory(self):
        os.chmod(self.published, 0o777)
        self.assertEqual(ops.withdraw(self.store, [Path(FIXTURES[0]).stem]), 0)
        self.assertIn(Path(FIXTURES[0]).stem, ops.ledger(self.store))
        os.chmod(self.published, 0o750)
        (self.store.base / publish.CONFIG_NAME).unlink()
        self.assertEqual(ops.withdraw(self.store, [Path(FIXTURES[1]).stem, "not an id"]), 0)


class DamagedRegisterTests(Controller):
    """Stage 11 review: a damaged register is never taken as empty."""

    def damage(self, text="{broken"):
        path = self.store.base / ops.LEDGER_NAME
        path.write_text(text)
        os.chmod(path, 0o600)
        return path

    def test_every_kind_of_damage_is_refused(self):
        valid = {"version": 2, "removed": {"20261101T000000-0123456789ab": "2026-12-01T00:00:00+00:00"}}
        cases = ["{broken", "", "[]", json.dumps({**valid, "version": 1}), json.dumps({**valid, "extra": 1}),
                 json.dumps({"version": 2, "removed": {"x": "2026-12-01T00:00:00+00:00"}}),
                 json.dumps({"version": 2, "removed": {"20261101T000000-0123456789ab": "yesterday"}}),
                 json.dumps({"version": 2, "removed": {"20261101T000000-0123456789ab": "2026-12-01T00:00:00"}}),
                 '{"version": 2, "version": 2, "removed": {}}', "\xff"]
        for text in cases:
            with self.subTest(text=text[:40]):
                self.damage(text)
                with self.assertRaises(ops.RegisterDamaged):
                    ops.ledger(self.store)
        path = self.damage(json.dumps(valid))
        self.assertEqual(len(ops.ledger(self.store)), 1)
        for mode in (0o640, 0o644):
            os.chmod(path, mode)
            with self.assertRaisesRegex(ops.RegisterDamaged, "mode 600"):
                ops.ledger(self.store)
        os.chmod(path, 0o600)
        os.link(path, self.tmp / "second-name")
        with self.assertRaisesRegex(ops.RegisterDamaged, "regular file"):
            ops.ledger(self.store)
        os.unlink(self.tmp / "second-name")
        path.unlink()
        path.symlink_to(self.tmp / "elsewhere.json")
        with self.assertRaises(ops.RegisterDamaged):
            ops.ledger(self.store)

    def test_withdraw_queues_keeps_the_damaged_file_and_still_answers_410(self):
        ids = self.stored(FIXTURES[:3])
        for path in FIXTURES[:3]:
            publish.publish_file(path, self.published)
        damaged = self.damage()
        self.assertEqual(ops.withdraw(self.store, ids[:2]), 2)
        self.assertEqual(damaged.read_text(), "{broken")
        self.assertEqual(set(ops.queued_removals(self.store)), set(ids[:2]))
        self.assertEqual([self.state(x) for x in ids], [REMOVED, REMOVED, OK])

    def test_rebuild_retry_refuse_and_status_reports_it(self):
        ids = self.stored(FIXTURES[:3])
        self.damage()
        for argv in (("publication", "rebuild", "--apply", "--confirm", "REBUILD"), ("publication", "retry")):
            with self.subTest(argv=argv), self.assertRaisesRegex(ValueError, "refused: a damaged removal register"):
                self.run_cli(*argv)
        self.assertEqual(list(self.published.iterdir()), [])
        code, out = self.run_cli("publication", "status")
        self.assertEqual(code, 1)
        self.assertIn("Removal register: DAMAGED", out)
        self.assertEqual(self.state(ids[0]), MISSING)

    def test_saving_and_sending_are_not_affected(self):
        self.damage()
        report = json.loads(Path(FIXTURES[0]).read_text())
        report.pop("report_id", None)
        report.pop("delivery", None)
        with patch("sakura_console.smtplib.SMTP") as smtp:
            cfg = {**DEFAULTS, "smtp_host": "mail.example.org", "smtp_tls": "starttls",
                   "sender": "sakura@example.org", "recipients": "ops@example.org"}
            saved = self.store.save_report(report, cfg)
        self.assertTrue(smtp.return_value.send_message.called)
        self.assertEqual(self.state(saved["report_id"]), OK)

    def test_repair_rebuilds_the_register_from_markers_and_queue(self):
        ids = self.stored(FIXTURES[:4])
        ops.withdraw(self.store, ids[:2])
        damaged = self.damage()
        ops.withdraw(self.store, ids[2:3])  # queued
        with self.assertRaisesRegex(ValueError, "--confirm REPAIR"):
            self.run_cli("publication", "repair-register")
        code, out = self.run_cli("publication", "repair-register", "--confirm", "REPAIR")
        self.assertEqual(code, 0, out)
        self.assertEqual(set(ops.ledger(self.store)), set(ids[:3]))
        self.assertFalse((self.store.base / ops.QUEUE_NAME).exists())
        self.assertEqual([p.read_text() for p in damaged.parent.glob(ops.LEDGER_NAME + ".damaged-*")], ["{broken"])
        with self.assertRaisesRegex(ValueError, "nothing to repair"):
            self.run_cli("publication", "repair-register", "--confirm", "REPAIR")
        ops.rebuild(self.store)
        self.assertEqual([self.state(x) for x in ids], [REMOVED, REMOVED, REMOVED, OK])


class OlderStateTests(Controller):
    """Stage 11 review: an older register or a queued publication never brings a removed report back."""

    def test_markers_unknown_to_an_older_register_are_recorded_not_overwritten(self):
        ids = self.stored()
        ops.withdraw(self.store, ids[:3])
        before = (self.store.base / ops.LEDGER_NAME).read_bytes()
        ops.withdraw(self.store, ids[3:5])
        (self.store.base / ops.LEDGER_NAME).write_bytes(before)  # an older backup's register
        state = ops.plan(self.store)
        self.assertEqual(sorted(state["markers_unrecorded"]), sorted(ids[3:5]))
        counts = ops.rebuild(self.store)
        self.assertEqual(counts["recorded"], 2)
        self.assertEqual(set(ops.ledger(self.store)), set(ids[:5]))
        for report_id in ids:
            self.assertEqual(self.state(report_id), REMOVED if report_id in ids[:5] else OK)

    def test_a_queued_publication_of_a_removed_report_is_dropped(self):
        ids = self.stored(FIXTURES[:2])
        os.chmod(self.published, 0o777)  # transient refusal: both are queued
        for path in FIXTURES[:2]:
            publish.after_save(self.store, {**json.loads(Path(path).read_text()), "report_id": Path(path).stem})
        os.chmod(self.published, 0o750)
        self.assertEqual(publish._load_pending(self.store), ids)
        ops.withdraw(self.store, ids[:1])
        self.assertEqual(publish._load_pending(self.store), ids[1:])
        pending, _ = ops.retry(self.store)
        self.assertEqual(pending, [])
        self.assertEqual([self.state(x) for x in ids], [REMOVED, OK])

    def test_publication_itself_refuses_an_id_with_a_marker(self):
        ids = self.stored(FIXTURES[:1])
        ops.withdraw(self.store, ids)
        with self.assertRaises(publish.Refused) as refused:
            publish.publish_file(FIXTURES[0], self.published)
        self.assertEqual(refused.exception.code, "withdrawn")
        self.assertEqual(publish.after_save(self.store, {**json.loads(Path(FIXTURES[0]).read_text()),
                                                         "report_id": ids[0]}), "refused:withdrawn")
        self.assertEqual(self.state(ids[0]), REMOVED)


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
