"""Stage 10: the "View full report" link in report e-mail (issue #41).

The messages of all 39 reference reports are compared with fingerprints made by the code
before stage 10 (tests/data/email-before-stage-10.json). With the integration off they are
identical; with it on, the only difference is the link, in the plain text and in the HTML.
"""
import copy
import hashlib
import json
import os
from pathlib import Path
import smtplib
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import sakura_console as core
import sakura_report_lifecycle as lifecycle
import sakura_report_link as link
import sakura_report_publish as publish
from sakura_console import DEFAULTS, Store

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "design" / "sakura-reports" / "fixtures"
REPORTS = sorted(FIXTURES.glob("reports/*.json")) + sorted(FIXTURES.glob("scale/*.json"))
BEFORE = json.loads((REPO / "tests" / "data" / "email-before-stage-10.json").read_text())["reports"]
ORIGIN = "https://reports.example.org"
SNIPPET = ('<p style="margin:0 0 8px"><a href="{url}" style="color:#8b3457;font-weight:bold">'
           'View full report</a></p>')
MAIL = {**DEFAULTS, "smtp_host": "mail.example.org", "smtp_tls": "starttls", "sender": "sakura@example.org",
        "recipients": "ops@example.org", "smtp_user": "sakura", "smtp_password": "Smtp-Secret-81f2"}


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class Controller(unittest.TestCase):
    """A controller working directory, a publication directory and a recording SMTP server."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        root = self.tmp / "work"
        root.mkdir()
        (root / "inventory.ini").write_text("[linux]\nnode\n")
        self.store = Store(root)
        self.published = self.tmp / "published"
        self.published.mkdir(mode=0o750)
        os.chmod(self.published, 0o750)
        self.sent = []
        smtp = patch.object(core.smtplib, "SMTP")
        self.addCleanup(smtp.stop)
        client = smtp.start().return_value
        client.send_message.side_effect = lambda msg: self.sent.append(msg) or {}
        self.client = client

    def publication(self, directory=None):
        path = self.store.base / publish.CONFIG_NAME
        path.write_text(json.dumps({"version": 1, "directory": str(directory or self.published)}))
        os.chmod(path, 0o600)

    def integration(self, base_url=ORIGIN, *, raw=None, mode=0o600):
        path = self.store.base / link.CONFIG_NAME
        path.write_text(raw if raw is not None else json.dumps({"version": 1, "base_url": base_url}))
        os.chmod(path, mode)

    def stored(self, source):
        report = json.loads(Path(source).read_text())
        path = self.store.history / Path(source).name
        core.atomic_json(path, report)
        return path, report

    def deliver(self, source, *, published=True):
        path, report = self.stored(source)
        if published:
            publish.publish_file(source, self.published)
        before = len(self.sent)
        status = self.store.deliver(path, report, MAIL)
        self.assertEqual((status, len(self.sent)), ("Wysłano", before + 1))
        return report, self.parts(self.sent[-1])

    @staticmethod
    def parts(msg):
        return {"subject": msg["Subject"], "from": msg["From"], "to": msg["To"],
                "text": msg.get_body(("plain",)).get_content().replace("\r\n", "\n").rstrip("\n"),
                "html": msg.get_body(("html",)).get_content().replace("\r\n", "\n").rstrip("\n")}

    def assertUnchanged(self, name, parts):
        self.assertEqual((parts["subject"], sha(parts["text"]), sha(parts["html"])),
                         (BEFORE[name]["subject"], BEFORE[name]["text"], BEFORE[name]["html"]), name)
        self.assertNotIn("View full report", parts["text"] + parts["html"])


class ComparisonTests(Controller):
    def test_the_reference_set(self):
        self.assertEqual(sorted(BEFORE), sorted(p.stem for p in REPORTS))
        self.assertEqual(len(REPORTS), 39)

    def test_off_by_default_every_message_is_exactly_as_before(self):
        self.publication()
        for source in REPORTS:
            with self.subTest(report=source.stem):
                _, parts = self.deliver(source)
                self.assertUnchanged(source.stem, parts)
                self.assertEqual((parts["from"], parts["to"]), ("Sakura Ansible <sakura@example.org>", "ops@example.org"))

    def test_on_the_link_is_the_only_difference(self):
        self.publication()
        self.integration()
        linked = 0
        for source in REPORTS:
            with self.subTest(report=source.stem):
                report, parts = self.deliver(source)
                report_id = report.get("report_id", source.stem)  # a legacy report is published by file name
                url = ORIGIN + "/reports/" + report_id
                line = "View full report: " + url
                lines = parts["text"].split("\n")
                self.assertEqual(lines.count(line), 1)
                lines.remove(line)
                snippet = SNIPPET.format(url=url)
                self.assertEqual(parts["html"].count(snippet), 1)
                self.assertEqual(parts["html"].count("View full report"), 1)
                self.assertEqual(parts["subject"], BEFORE[source.stem]["subject"])
                self.assertEqual(sha("\n".join(lines)), BEFORE[source.stem]["text"])
                self.assertEqual(sha(parts["html"].replace(snippet, "", 1)), BEFORE[source.stem]["html"])
                linked += 1
        self.assertEqual(linked, 39)

    def test_historical_reports(self):
        self.publication()
        self.integration()
        legacy = FIXTURES / "reports" / "20261102T053210-a95d3fc31a98.json"
        self.assertNotIn("report_id", json.loads(legacy.read_text()))
        _, parts = self.deliver(legacy)  # saved before IDs were stored in reports: the file name is the ID
        self.assertIn("View full report: " + ORIGIN + "/reports/" + legacy.stem, parts["text"])
        # A very old file name that is not an ID: never publishable, so no link, and the message as before.
        report = json.loads(legacy.read_text())
        path = self.store.history / "20251102T053210.json"
        core.atomic_json(path, report)
        self.assertEqual(self.store.deliver(path, report, MAIL), "Wysłano")
        self.assertUnchanged(legacy.stem, self.parts(self.sent[-1]))
        # A report published before the integration was switched on gets the link on resend.
        old = REPORTS[12]
        path, report = self.stored(old)
        publish.publish_file(old, self.published)
        with patch.object(Store, "config", return_value=MAIL):
            self.assertEqual(self.store.resend(path), "Wysłano")
        self.assertIn("/reports/" + report["report_id"], self.parts(self.sent[-1])["text"])

    def test_partial_and_failed_reports_get_the_link_too(self):
        self.publication()
        self.integration()
        partial = 0
        for source in REPORTS:
            report = json.loads(source.read_text())
            if report.get("report_id") and report["status"] == "BŁĄD":
                with self.subTest(report=source.stem):
                    _, parts = self.deliver(source)
                    self.assertIn("View full report: " + ORIGIN + "/reports/" + report["report_id"], parts["text"])
                    partial += 1
        self.assertGreaterEqual(partial, 5)

    def test_the_link_carries_nothing_but_the_origin_and_the_report_id(self):
        self.publication()
        self.integration("https://Reports.Example.org:443/")
        report, parts = self.deliver(REPORTS[5])
        url = ORIGIN + "/reports/" + report["report_id"]
        self.assertIn("View full report: " + url + "\n", parts["text"] + "\n")
        u = urlsplit(url)
        self.assertEqual((u.scheme, u.netloc, u.query, u.fragment, u.username, u.password),
                         ("https", "reports.example.org", "", "", None, None))
        for secret in (MAIL["smtp_password"], MAIL["smtp_user"] + ":"):
            self.assertNotIn(secret, parts["text"] + parts["html"])


class NoLinkTests(Controller):
    """Every way the link can be left out; the message is always sent, and exactly as before."""

    def test_integration_on_but_publication_off(self):
        self.integration()
        _, parts = self.deliver(REPORTS[3], published=False)
        self.assertUnchanged(REPORTS[3].stem, parts)

    def test_report_not_published(self):
        self.publication()
        self.integration()
        _, parts = self.deliver(REPORTS[3], published=False)
        self.assertUnchanged(REPORTS[3].stem, parts)

    def test_publication_directory_missing_or_unsafe(self):
        self.integration()
        for directory, fix in ((self.tmp / "missing", None), (self.published, 0o777)):
            with self.subTest(directory=str(directory), mode=fix):
                publish.publish_file(REPORTS[4], self.published)
                if fix:
                    os.chmod(self.published, fix)
                self.publication(directory)
                path, report = self.stored(REPORTS[4])
                self.assertEqual(self.store.deliver(path, report, MAIL), "Wysłano")
                self.assertUnchanged(REPORTS[4].stem, self.parts(self.sent[-1]))
                os.chmod(self.published, 0o750)

    def test_invalid_base_urls(self):
        self.publication()
        cases = {
            "http://reports.example.org": "not_https",
            "https://user:pass@reports.example.org": "not_an_origin",
            "https://reports.example.org/?token=abc": "not_an_origin",
            "https://reports.example.org/#token": "not_an_origin",
            "https://reports.example.org/sakura": "not_an_origin",
            "https://reports.example.org/reports/x": "not_an_origin",
            "javascript:alert(1)": "not_https",
            "https://reports.example.org:0": "bad_port",
            "https://reports.example.org:70000": "bad_port",
            "https://reports.example.org:https": "bad_port",
            "https://rep orts.example.org": "not_a_url",
            "https://reports.example.org\n": "not_a_url",
            "https://exa_mple.org": "bad_host",
            "https://-bad.example.org": "bad_host",
            "https://reports.example.org%2f@evil": "not_an_origin",
            "https://раз.example": "not_a_url",
            "https://": "bad_host",
            "https://[::1": "bad_host",
            "https://1.2.3": "bad_host",
            "https:reports.example.org": "not_an_origin",
            "": "not_a_url",
            "https://" + "a" * 250 + ".org": "not_a_url",
        }
        for value, code in cases.items():
            with self.subTest(value=value):
                with self.assertRaises(link.Invalid) as raised:
                    link.normalise(value)
                self.assertEqual(raised.exception.code, code)
                self.integration(value)
                with self.assertLogs("sakura.reports.link", "WARNING") as logs:
                    _, parts = self.deliver(REPORTS[6])
                self.assertUnchanged(REPORTS[6].stem, parts)
                self.assertNotIn(value or "\x00", "\n".join(logs.output))
        for value in (None, 42, ["https://reports.example.org"], {"url": ORIGIN}):
            with self.subTest(value=value):
                self.integration(value)
                with self.assertLogs("sakura.reports.link", "WARNING"):
                    _, parts = self.deliver(REPORTS[6])
                self.assertUnchanged(REPORTS[6].stem, parts)

    def test_valid_origins(self):
        for value, expected in (("https://reports.example.org", ORIGIN), ("https://Reports.Example.ORG/", ORIGIN),
                                ("https://reports.example.org:8443", ORIGIN + ":8443"),
                                ("https://reports.example.org:443", ORIGIN), ("https://10.0.0.5", "https://10.0.0.5"),
                                ("https://[2001:db8::1]:8443", "https://[2001:db8::1]:8443"),
                                ("https://sakura-reports", "https://sakura-reports")):
            with self.subTest(value=value):
                self.assertEqual(link.normalise(value), expected)

    def test_unusable_configuration_files(self):
        self.publication()
        cases = {
            "group readable": dict(mode=0o640),
            "not JSON": dict(raw="https://reports.example.org"),
            "unknown key": dict(raw=json.dumps({"version": 1, "base_url": ORIGIN, "token": "x"})),
            "later version": dict(raw=json.dumps({"version": 2, "base_url": ORIGIN})),
            "not an object": dict(raw=json.dumps([ORIGIN])),
        }
        for name, kwargs in cases.items():
            with self.subTest(case=name):
                self.integration(**kwargs)
                with self.assertLogs("sakura.reports.link", "WARNING"):
                    _, parts = self.deliver(REPORTS[7])
                self.assertUnchanged(REPORTS[7].stem, parts)
        path = self.store.base / link.CONFIG_NAME
        path.unlink()
        target = self.tmp / "elsewhere.json"
        target.write_text(json.dumps({"version": 1, "base_url": ORIGIN}))
        os.chmod(target, 0o600)
        path.symlink_to(target)
        with self.assertLogs("sakura.reports.link", "WARNING"):
            _, parts = self.deliver(REPORTS[7])
        self.assertUnchanged(REPORTS[7].stem, parts)

    def test_a_link_error_never_stops_the_message(self):
        self.publication()
        self.integration()
        with patch.object(publish, "is_published", side_effect=RuntimeError("boom")):
            _, parts = self.deliver(REPORTS[8])
        self.assertUnchanged(REPORTS[8].stem, parts)
        with patch.object(link, "configured_origin", side_effect=MemoryError()):
            _, parts = self.deliver(REPORTS[8])
        self.assertUnchanged(REPORTS[8].stem, parts)


class PublicationCheckTests(Controller):
    """is_published accepts only a sound publication of this very report (review of PR #57)."""

    SOURCE = REPORTS[9]

    def setUp(self):
        super().setUp()
        self.publication()
        self.integration()
        self.path, self.report = self.stored(self.SOURCE)
        self.report_id = self.report["report_id"]
        self.file = self.published / (self.report_id + ".json")
        self.assertEqual(publish.publish_file(self.SOURCE, self.published), "published")
        self.good = self.file.read_bytes()

    def replace(self, data, mode=publish.FILE_MODE):
        """Put ``data`` where the publication was, as the controller account (owner and group unchanged)."""
        self.file.unlink(missing_ok=True)
        handle = os.open(self.file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.chmod(self.file, mode)

    def assertNoLink(self, reason):
        self.assertFalse(publish.is_published(self.store, self.report, self.report_id), reason)
        status = self.store.deliver(self.path, self.report, MAIL)
        self.assertEqual(status, "Wysłano", reason)  # the message always goes out
        self.assertUnchanged(self.SOURCE.stem, self.parts(self.sent[-1]))

    def assertLink(self):
        self.assertTrue(publish.is_published(self.store, self.report, self.report_id))
        self.store.deliver(self.path, self.report, MAIL)
        self.assertIn("View full report: " + ORIGIN + "/reports/" + self.report_id, self.parts(self.sent[-1])["text"])

    def test_the_sound_publication(self):
        self.assertLink()

    def test_corrupted_files(self):
        value = json.loads(self.good)
        cases = {
            "empty": b"",
            "truncated": self.good[: len(self.good) // 2],
            "not UTF-8": b"\xff" + self.good,
            "not JSON": b"<html>report</html>\n",
            "NaN": self.good.replace(b'"schema_version":', b'"x":NaN,"schema_version":', 1),
            "duplicate key": self.good.replace(b'"status":', b'"status":"OK","status":', 1),
            "unknown key": json.dumps({**value, "delivery": {"status": "Wysłano"}}).encode(),
            "other format version": json.dumps({**value, "publication_version": 2}).encode(),
            "other report ID inside": json.dumps({**value, "report_id": REPORTS[3].stem}).encode(),
            "withheld record missing": json.dumps({k: v for k, v in value.items() if k != "withheld"}).encode(),
            "withheld counts lowered": json.dumps({**value, "withheld": dict.fromkeys(publish.WITHHELD_KEYS, 0)}).encode()
            if any(value["withheld"].values()) else b"[]",
            "a list": b"[]\n",
        }
        for name, data in cases.items():
            with self.subTest(case=name):
                self.replace(data)
                self.assertNoLink(name)
        self.replace(self.good)
        self.assertLink()

    def test_wrong_permissions_owner_group_and_links(self):
        for mode in (0o644, 0o600, 0o660, 0o440, 0o2640):
            with self.subTest(mode=oct(mode)):
                self.replace(self.good, mode)
                self.assertNoLink(oct(mode))
        self.replace(self.good)
        others = [g for g in os.getgroups() if g != os.stat(self.published).st_gid]
        if others:  # the viewer reads with the directory's group; a file in another group is not served
            os.chown(self.file, -1, others[0])
            self.assertNoLink("group")
            os.chown(self.file, -1, os.stat(self.published).st_gid)
        elsewhere = self.tmp / "copy.json"
        elsewhere.write_bytes(self.good)
        os.chmod(elsewhere, publish.FILE_MODE)
        self.file.unlink()
        self.file.symlink_to(elsewhere)
        self.assertNoLink("symlink")
        self.file.unlink()
        os.link(elsewhere, self.file)  # a second name that never goes away
        self.assertNoLink("hard link")
        self.file.unlink()
        self.file.mkdir()
        self.assertNoLink("directory")
        self.file.rmdir()
        self.replace(self.good)
        with patch.object(publish, "MAX_OUTPUT_BYTES", len(self.good) - 1):
            self.assertNoLink("size")
        self.assertLink()

    def test_unsafe_directory(self):
        for mode in (0o770, 0o755, 0o751):
            with self.subTest(mode=oct(mode)):
                os.chmod(self.published, mode)
                self.assertNoLink(oct(mode))
        os.chmod(self.published, 0o750)
        moved = self.tmp / "moved"
        self.published.rename(moved)
        self.published.symlink_to(moved)
        self.assertNoLink("directory reached through a link")
        self.published.unlink()
        moved.rename(self.published)
        self.assertLink()

    def test_a_conflict_is_not_a_publication(self):
        other = json.loads(REPORTS[3].read_text())
        cases = {
            "another report under this ID": {**other, "report_id": self.report_id},
            "another status": {**self.report, "status": "OK" if self.report["status"] != "OK" else "BŁĄD"},
            "another title": {**self.report, "title": "Something else"},
            "another finish time": {**self.report, "finished": other["finished"]},
            "a run fewer": {**self.report, "runs": self.report["runs"][:-1]},
            "another exit code": {**self.report, "runs": [{**self.report["runs"][0], "rc": 99},
                                                          *self.report["runs"][1:]]},
        }
        for name, source in cases.items():
            with self.subTest(case=name):
                data = publish.encode(publish.project(source, self.report_id))
                publish.verify(self.report_id, data)  # a sound publication in itself
                self.replace(data)
                self.assertNoLink(name)

    def test_a_report_published_by_earlier_rules_keeps_its_link(self):
        # Same report, same identity, but its measurements projected differently, as by an
        # earlier version of the projection rules: still this report's page.
        runs = [{**run, "events": run["events"][:-1]} if run["events"] else run for run in self.report["runs"]]
        older = publish.encode(publish.project({**self.report, "runs": runs}, self.report_id))
        self.assertNotEqual(older, self.good)
        self.replace(older)
        self.assertLink()

    def test_the_delivery_status_is_not_part_of_the_check(self):
        for delivery in ({"status": "Nie wysłano"}, {"status": "Wysłano", "at": "2026-12-16T10:00:00+00:00"},
                         {"status": "Błąd: SMTP", "retryable": True, "attempts": 2}):
            with self.subTest(delivery=delivery["status"]):
                self.report = {**self.report, "delivery": delivery}
                self.assertLink()

    def test_historical_and_partial_reports(self):
        legacy = FIXTURES / "reports" / "20261102T053210-a95d3fc31a98.json"
        report = json.loads(legacy.read_text())
        publish.publish_file(legacy, self.published)
        self.assertTrue(publish.is_published(self.store, report, legacy.stem))
        self.assertFalse(publish.is_published(self.store, report, self.report_id))  # another report's file
        partial = [p for p in REPORTS if json.loads(p.read_text()).get("status") == "BŁĄD" and p != legacy]
        for path in partial[:3]:
            with self.subTest(report=path.stem):
                publish.publish_file(path, self.published)
                self.assertTrue(publish.is_published(self.store, json.loads(path.read_text()), path.stem))

    def test_concurrent_publication(self):
        import threading
        self.file.unlink()
        seen, errors, stop = [], [], threading.Event()

        def check():
            while not stop.is_set():
                try:
                    seen.append(publish.is_published(self.store, self.report, self.report_id))
                except BaseException as exc:  # noqa: BLE001 - must never raise
                    errors.append(exc)

        def writer(results):
            results.append(publish.publish(self.report, self.published, self.report_id))

        readers = [threading.Thread(target=check) for _ in range(3)]
        for t in readers:
            t.start()
        results = []
        writers = [threading.Thread(target=writer, args=(results,)) for _ in range(8)]
        for t in writers:
            t.start()
        for t in writers:
            t.join()
        stop.set()
        for t in readers:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(sorted(results), ["published"] + ["unchanged"] * 7)
        first = seen.index(True) if True in seen else len(seen)
        self.assertNotIn(False, seen[first:])  # once published, it stays published
        self.assertLink()

    def test_the_link_window_of_a_concurrent_writer_is_waited_for(self):
        import threading
        temp = self.published / ("." + self.report_id + ".0123456789abcdef.tmp")
        os.link(self.file, temp)  # the writer between link() and unlink()
        timer = threading.Timer(0.2, temp.unlink)
        timer.start()
        try:
            self.assertTrue(publish.is_published(self.store, self.report, self.report_id))
        finally:
            timer.join()


class ControllerFlowTests(Controller):
    """save_report, publication retry, SMTP retry and resend through the controller."""

    def new_report(self, title="Synthetic"):
        source = json.loads(REPORTS[10].read_text())
        report = {k: copy.deepcopy(source[k]) for k in ("target", "started", "finished", "runs", "status")}
        for run in report["runs"]:
            run.pop("run_id", None)
        return {**report, "title": title, "delivery": {"status": "Nie wysłano"}}

    def test_save_report_links_only_after_a_successful_publication(self):
        self.publication()
        self.integration()
        with patch.object(Store, "run_one", side_effect=AssertionError("no playbook")):
            saved = self.store.save_report(self.new_report(), MAIL)
        self.assertEqual(saved["delivery"]["status"], "Wysłano")
        self.assertTrue((self.published / (saved["report_id"] + ".json")).is_file())
        text = self.parts(self.sent[-1])["text"]
        self.assertIn("View full report: " + ORIGIN + "/reports/" + saved["report_id"], text)

    def test_a_failed_publication_sends_without_the_link_and_its_retry_sends_nothing(self):
        self.integration()
        self.publication(self.tmp / "later")
        with self.assertLogs("sakura.reports.publish", "WARNING"):
            first = self.store.save_report(self.new_report("First"), MAIL)
        self.assertEqual(first["delivery"]["status"], "Wysłano")
        self.assertNotIn("View full report", self.parts(self.sent[-1])["text"])
        stored = (self.store.history / (first["report_id"] + ".json")).read_bytes()
        status = json.loads((self.store.base / publish.STATUS_NAME).read_text())
        self.assertEqual(status["pending"], [first["report_id"]])
        # The directory appears; the queued publication is retried with the next report and on request.
        (self.tmp / "later").mkdir(mode=0o750)
        os.chmod(self.tmp / "later", 0o750)
        sent = len(self.sent)
        with patch.object(Store, "run_one", side_effect=AssertionError("no playbook")):
            self.assertEqual(publish.retry_pending(self.store), [])
        self.assertEqual(len(self.sent), sent)  # a publication retry sends no e-mail
        self.assertTrue((self.tmp / "later" / (first["report_id"] + ".json")).is_file())
        self.assertEqual((self.store.history / (first["report_id"] + ".json")).read_bytes(), stored)
        self.assertEqual([p.stem for p in self.store.reports()], [first["report_id"]])  # same ID, no new report
        second = self.store.save_report(self.new_report("Second"), MAIL)
        self.assertEqual(len(self.sent), sent + 1)  # only the second report's own message
        self.assertIn(second["report_id"], self.parts(self.sent[-1])["text"])
        self.assertNotIn(first["report_id"], self.parts(self.sent[-1])["text"])

    def test_an_smtp_retry_and_a_resend_keep_the_id_and_carry_the_link(self):
        self.publication()
        self.integration()
        self.client.send_message.side_effect = smtplib.SMTPServerDisconnected("down")
        smtp = core.smtplib.SMTP
        smtp.side_effect = ConnectionRefusedError()
        saved = self.store.save_report(self.new_report(), {**MAIL, "smtp_auto_retry": True})
        self.assertTrue(saved["delivery"]["retryable"])
        smtp.side_effect = None
        self.client.send_message.side_effect = lambda msg: self.sent.append(msg) or {}
        path, = self.store.reports()
        cfg = {**MAIL, "smtp_auto_retry": True}
        rows, _ = lifecycle.report_rows(self.store)
        later = lifecycle.utcnow() + lifecycle.dt.timedelta(days=1)
        with patch.object(Store, "run_one", side_effect=AssertionError("no playbook")):
            self.assertEqual(lifecycle.retry_locked(self.store, cfg, rows, later), (1, 1))  # the automatic retry
            with patch.object(Store, "config", return_value=MAIL):
                self.assertEqual(self.store.resend(path), "Wysłano")  # Resend from Report history
        self.assertEqual([p.stem for p in self.store.reports()], [saved["report_id"]])
        for msg in self.sent[-2:]:
            self.assertIn("View full report: " + ORIGIN + "/reports/" + saved["report_id"], self.parts(msg)["text"])
        self.assertEqual(json.loads(path.read_text())["report_id"], saved["report_id"])


if __name__ == "__main__":
    unittest.main()
