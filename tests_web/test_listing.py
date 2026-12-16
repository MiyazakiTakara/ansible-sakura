"""Stage 7: the report list (index, query, page, states, security, performance)."""
import json
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import sakura_report_publish as publish
from sakura_reports_web import listing
from sakura_reports_web.app import create_app
from sakura_reports_web.store import ReportStore
from tests_web import reportgen
from tests_web.test_web import FIXTURES, PACKAGE, Published, Signed

def directory(tmp):
    d = Path(tmp) / "published"
    d.mkdir(mode=0o750)
    os.chmod(d, 0o750)
    return d


def store_for(d):
    return ReportStore(d, os.getuid(), os.stat(d).st_gid, strict=False)


def rows(html):
    """Report IDs of the table rows, in page order."""
    return re.findall(r'<tr data-href="/reports/([^"]+)">', html)


class FixtureListTests(Published):
    """The list over the 39 review fixtures (37 reports plus the two scale reports)."""

    def setUp(self):
        self.http = self.client()

    def get(self, **params):
        response = self.http.get("/reports", params=params)
        self.assertEqual(response.status_code, 200, response.text[:300])
        return response.text

    def test_newest_first_25_per_page(self):
        page = self.get()
        ids = rows(page)
        self.assertEqual(len(ids), 25)
        self.assertEqual(ids[0], "20261214T054005-550c618a9261")
        index = listing.ReportIndex(self.store).refresh()
        self.assertEqual(ids, [e.report_id for e in index.entries[:25]])
        finished = [e.finished for e in index.entries]
        self.assertEqual(finished, sorted(finished, reverse=True))
        self.assertIn("Showing 1 to 25 of 39 reports", page)
        self.assertIn("Page 1 of 2", page)
        second = self.get(page=2)
        self.assertEqual(rows(second), [e.report_id for e in index.entries[25:]])
        self.assertIn("Showing 26 to 39 of 39 reports", second)

    def test_oldest_first(self):
        ids = rows(self.get(order="oldest", page=2))
        newest_first = [e.report_id for e in listing.ReportIndex(self.store).refresh().entries]
        self.assertEqual(ids, list(reversed(newest_first))[25:])

    def test_highest_finding_first_keeps_newest_first_within_a_level(self):
        entries = listing.ReportIndex(self.store).refresh().entries
        ids = rows(self.get(order="severity"))
        expected = sorted(entries, key=lambda e: listing.SEVERITY_RANK[e.highest])[:25]
        self.assertEqual(ids, [e.report_id for e in expected])
        first = next(e for e in entries if e.report_id == ids[0])
        self.assertEqual(first.highest, "critical")

    def test_times_are_shown_in_europe_warsaw(self):
        page = self.get()
        # 2026-12-14T05:40:05Z is 06:40 in Warsaw (CET, UTC+1).
        self.assertIn('<span class="day">14 Dec 2026</span><span class="muted">Mon 06:40</span>', page)
        self.assertIn("Times shown in Europe/Warsaw.", page)
        # Summer time (CEST, UTC+2), through the same helper the list uses.
        report = json.loads(FIXTURES[0].read_text())
        report["finished"] = "2026-07-01T22:30:00Z"
        self.assertEqual(listing.summarise(FIXTURES[0].stem, publish.project(report, FIXTURES[0].stem)).when["full"],
                         "2 Jul 2026, 00:30")

    def test_status_and_highest_finding_are_separate_columns(self):
        page = self.get(q="Controlled security update")
        start = page.index("<tr data-href")
        row = page[start:page.index("</tr>", start)]
        self.assertIn('class="r-status"><span class="tag tag-ok">', row)
        self.assertIn('class="r-sev"><span class="sev" data-level="none">', row)
        # A warning run whose assessment is high: the two disagree and both are shown.
        page = self.get(q="Ubuntu update audit (refresh")
        start = page.index("<tr data-href")
        row = page[start:page.index("</tr>", start)]
        self.assertIn("tag-warn", row)
        self.assertIn('data-level="high"', row)

    def test_filters(self):
        index = listing.ReportIndex(self.store).refresh().entries
        for params, check in (
                ({"status": "ERROR"}, lambda e: e.status == "ERROR"),
                ({"status": "OK"}, lambda e: e.status == "OK"),
                ({"severity": "critical"}, lambda e: e.highest == "critical"),
                ({"severity": "none"}, lambda e: e.highest == "none"),
                ({"severity": "unassessed"}, lambda e: e.highest == "unassessed"),
                ({"type": "routine"}, lambda e: e.kind == "routine"),
                ({"type": "legacy"}, lambda e: e.kind == "legacy"),
                ({"type": "security", "status": "ERROR"}, lambda e: e.kind == "security" and e.status == "ERROR")):
            with self.subTest(params):
                expected = [e.report_id for e in index if check(e)][:25]
                self.assertTrue(expected)
                page = self.get(**params)
                self.assertEqual(rows(page), expected)
                self.assertIn("Clear filters", page)

    def test_search_matches_title_id_host_check_and_target(self):
        for q, expect in (("Security audit", "20261213T190900-fe1b3b106980"), ("fe1b3b10", "20261213T190900-fe1b3b106980"),
                          ("web-02", "20261210T210650-e57b93f3cfc7"), ("tls-endpoints", "20261211T054540-62b8e9f0fcf8"),
                          ("TLS certificate", "20261211T054540-62b8e9f0fcf8"),
                          ("  tls   certificate ", "20261211T054540-62b8e9f0fcf8")):
            with self.subTest(q):
                found = rows(self.get(q=q))
                self.assertIn(expect, found)
        self.assertEqual(rows(self.get(q="web-01 security")),
                         [e.report_id for e in listing.ReportIndex(self.store).refresh().entries
                          if "web-01" in e.text and "security" in e.text][:25])

    def test_no_match_and_its_message(self):
        page = self.get(q="no-such-host-zz")
        self.assertEqual(rows(page), [])
        self.assertIn("No reports match these filters", page)
        self.assertIn("39 reports are published, but none match “no-such-host-zz”", page)
        self.assertIn('<a class="btn" href="/reports">Clear filters</a>', page)

    def test_markers_for_historical_partial_and_not_assessed(self):
        page = self.get(type="legacy")
        self.assertIn("Historical format", page)
        self.assertIn('data-level="unassessed"', page)
        self.assertIn('<span class="muted">Not assessed</span>', page)
        self.assertIn("<b>Historical format:</b> saved before report format 2", page)
        page = self.get(q="Security audit")
        self.assertIn("tag-notrun", page)
        self.assertIn("<b>Partial:</b> a planned check did not run, or a host failed or was unreachable", page)
        clean = self.get(q="Controlled security update")
        self.assertNotIn("<b>Partial:</b>", clean)
        self.assertNotIn("Historical format", clean)

    def test_pager_links_keep_the_query_and_mark_the_current_page(self):
        page = self.get(status="WARNING", order="oldest")
        self.assertNotIn('rel="next"', page)  # fewer than 25 warnings
        page = self.get(order="oldest")
        self.assertIn('href="/reports?order=oldest&amp;page=2" rel="next"', page)
        self.assertIn('aria-current="page" aria-label="Page 1"', page)
        self.assertIn('<span class="btn" aria-disabled="true">Previous</span>', page)

    def test_bad_parameters_fall_back_to_defaults(self):
        default = rows(self.get())
        for params in ({"page": "0"}, {"page": "-1"}, {"page": "abc"}, {"page": "1e3"}, {"page": "٣"},
                       {"page": "9999999"}, {"order": "random"}, {"status": "BŁĄD"}, {"severity": "urgent"},
                       {"type": "../etc"}, {"status": ["OK", "ERROR"]}):
            with self.subTest(params):
                response = self.http.get("/reports", params=params)
                self.assertEqual(response.status_code, 200)
        self.assertEqual(rows(self.get(page="abc")), default)
        self.assertEqual(rows(self.get(page="999")), rows(self.get(page=2)))  # past the end: the last page
        long = "x" * 5000
        page = self.get(q=long)
        self.assertIn('value="' + "x" * 120 + '"', page)
        self.assertNotIn("x" * 121, page)

    def test_the_form_works_without_javascript(self):
        page = self.get()
        self.assertIn('<form class="toolbar" id="filters" method="get" action="/reports" role="search"', page)
        self.assertIn('<button class="btn" type="submit" data-apply>Search</button>', page)
        self.assertIn('<select class="select select-inline" id="order" name="order" form="filters">', page)
        for name in ("q", "status", "severity", "type"):
            self.assertRegex(page, rf'<(input|select)[^>]+name="{name}"')
        # Each row's title is a real link; the row click is an enhancement only.
        self.assertIn('<a href="/reports/20261214T054005-550c618a9261">Comprehensive infrastructure report</a>', page)
        self.assertIn('data-theme-toggle hidden', page)  # no dead control without JavaScript

    def test_page_landmarks_and_names(self):
        page = self.get()
        for part in ('<a class="skip" href="#main">Skip to content</a>', '<main id="main"', '<h1>Reports</h1>',
                     'aria-label="Report list"', 'aria-label="Pagination"', '<label for="q">Search</label>',
                     '<caption id="reports-caption" class="visually-hidden">Reports, newest first, page 1 of 2</caption>',
                     '<th scope="col">Highest finding</th>', 'role="status">Showing 1 to 25'):
            self.assertIn(part, page)

    def test_the_list_needs_a_session(self):
        response = self.http.get("/reports", headers={"x-test-signed-out": "1"}, params={"q": "web-01"})
        self.assertEqual(response.status_code, 303)
        self.assertNotIn("web-01", response.text)


class StateTests(unittest.TestCase):
    def client(self, d, index=None, **kwargs):
        from tests_web.test_web import VALID_CONFIG
        from sakura_reports_web import config as cfg
        base = cfg.parse(VALID_CONFIG)
        config = cfg.Config(**{**base.__dict__, "publication_dir": d})
        return TestClient(create_app(config, Signed(), store_for(d), index=index), follow_redirects=False)

    def test_no_reports_yet(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = self.client(directory(tmp)).get("/reports").text
            self.assertIn("No reports published yet", page)
            self.assertIn("<code>sakura reports run health --target linux</code>", page)
            self.assertNotIn("could not be read", page)
            self.assertNotIn("<table", page)
            self.assertNotIn('class="pager"', page)

    def test_damaged_files_are_counted_not_listed(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            publish.publish_file(FIXTURES[0], d)
            for name, body, mode in (("20261201T120000-deadbeef0001.json", b'{"schema_version": 2}', 0o640),
                                     ("20261201T120000-deadbeef0002.json", b"not json", 0o640),
                                     ("20261201T120000-deadbeef0003.json", FIXTURES[1].read_bytes(), 0o644)):
                (d / name).write_bytes(body)
                os.chmod(d / name, mode)
            os.symlink(FIXTURES[2], d / "20261201T120000-deadbeef0004.json")
            (d / "notes.txt").write_text("ignored")
            (d / ".20261201T120000-deadbeef0005.json.1234.tmp").write_text("{}")
            with self.assertLogs("sakura.reports.web", "WARNING"):
                page = self.client(d).get("/reports").text
            self.assertEqual(len(rows(page)), 1)
            self.assertIn("4 published reports could not be read", page)
            self.assertIn("They failed validation, so they are not listed.", page)
            for secret in ("deadbeef", str(d), "notes.txt"):
                self.assertNotIn(secret, page)

    def test_removed_reports_are_not_listed(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            for path in FIXTURES[:3]:
                publish.publish_file(path, d)
            gone = FIXTURES[0].stem
            os.unlink(d / (gone + ".json"))
            (d / (gone + ".removed")).write_text("")
            page = self.client(d).get("/reports").text
            self.assertEqual(len(rows(page)), 2)
            self.assertNotIn(gone, page)
            self.assertNotIn("could not be read", page)

    def test_an_unsafe_directory_shows_the_error_state_not_an_old_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            publish.publish_file(FIXTURES[0], d)
            http = self.client(d)
            self.assertEqual(len(rows(http.get("/reports").text)), 1)
            http.app.state.index.refresh_seconds = 0
            os.chmod(d, 0o755)  # others may read: refused
            try:
                with self.assertLogs("sakura.reports.web", "ERROR"):
                    response = http.get("/reports")
            finally:
                os.chmod(d, 0o750)
            self.assertEqual(response.status_code, 503)
            self.assertIn("The report list could not be loaded", response.text)
            self.assertEqual(rows(response.text), [])
            self.assertNotIn(str(d), response.text)
            self.assertEqual(len(rows(http.get("/reports").text)), 1)  # recovers when fixed

    def test_loading_state_while_the_first_build_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            publish.publish_file(FIXTURES[0], d)
            index = listing.ReportIndex(store_for(d))
            gate = threading.Event()
            real = index._rebuild

            def slow():
                gate.wait(10)
                return real()
            index._rebuild = slow
            index.build_in_background()
            snapshot = index.snapshot
            index.snapshot = lambda wait=2.0: snapshot(0.05)
            page = self.client(d, index=index).get("/reports").text
            self.assertIn("Loading reports", page)
            self.assertIn('<meta http-equiv="refresh" content="2">', page)
            self.assertIn('role="progressbar"', page)
            gate.set()
            index._thread.join(10)
            self.assertEqual(len(rows(self.client(d, index=index).get("/reports").text)), 1)

    def test_a_failing_entry_is_counted_as_unreadable(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            for path in FIXTURES[:2]:
                publish.publish_file(path, d)
            real, calls = listing.summarise, []

            def flaky(report_id, report):
                calls.append(report_id)
                if len(calls) == 1:
                    raise KeyError("secret value")
                return real(report_id, report)
            with mock.patch.object(listing, "summarise", flaky), \
                    self.assertLogs("sakura.reports.web", "ERROR") as logs:
                page = self.client(d).get("/reports").text
            self.assertIn("1 published report could not be read", page)
            self.assertEqual(len(rows(page)), 1)
            self.assertNotIn("secret value", "\n".join(logs.output))


class HostileContentTests(unittest.TestCase):
    def test_titles_and_targets_are_escaped(self):
        report = json.loads(FIXTURES[0].read_text())
        hostile = '<script>alert(1)</script><img src=x onerror=alert(2)>"\''
        report["title"] = hostile
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            publish.publish(report, d, FIXTURES[0].stem)
            http = StateTests().client(d)
            page = http.get("/reports").text
            self.assertNotIn("<script>alert", page)
            self.assertNotIn("<img src=x", page)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
            page = http.get("/reports", params={"q": '"><script>alert(3)</script>'}).text
            self.assertNotIn("<script>alert(3)", page)
            self.assertIn('value="&#34;&gt;&lt;script&gt;alert(3)&lt;/script&gt;"', page)

    def test_the_index_keeps_no_measurement_values_or_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            for path in FIXTURES:
                publish.publish_file(path, d)
            entries = listing.ReportIndex(store_for(d)).refresh().entries
            fields = set(listing.Entry.__dataclass_fields__)
            self.assertEqual(fields, {"report_id", "title", "kind", "kind_label", "finished", "when", "target", "hosts",
                                      "checks", "status", "highest", "counts", "historical", "partial", "unassessed",
                                      "text"})
            for e in entries:
                self.assertNotIn(str(d), repr(e))
                self.assertNotIn("/home", repr(e))
                self.assertIsInstance(e.hosts, int)
                self.assertIsInstance(e.checks, int)

    def test_the_index_reads_only_through_the_store(self):
        # The list never opens files itself: every read goes through ReportStore.get,
        # which refuses links, wrong owners and modes, and re-validates the content.
        source = (PACKAGE / "listing.py").read_text()
        self.assertNotRegex(source, r"\bopen\(")
        self.assertNotIn("json.load", source)
        self.assertIn("self.store.get(report_id)", source)
        self.assertIn("self.store._open_dir()", source)


class IndexCacheTests(unittest.TestCase):
    def test_unchanged_files_are_not_read_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            for path in FIXTURES[:5]:
                publish.publish_file(path, d)
            store = store_for(d)
            index = listing.ReportIndex(store)
            with mock.patch.object(store, "get", wraps=store.get) as get:
                index.refresh()
                self.assertEqual(get.call_count, 5)
                index.refresh()
                self.assertEqual(get.call_count, 5)
                publish.publish_file(FIXTURES[5], d)
                snapshot = index.refresh()
                self.assertEqual(get.call_count, 6)
                self.assertEqual(len(snapshot.entries), 6)
                os.unlink(d / (FIXTURES[0].stem + ".json"))
                self.assertEqual(len(index.refresh().entries), 5)
                self.assertEqual(get.call_count, 6)

    def test_a_replaced_file_is_read_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            report, rid = json.loads(FIXTURES[0].read_text()), FIXTURES[0].stem
            publish.publish(report, d, rid)
            index = listing.ReportIndex(store_for(d))
            self.assertEqual(index.refresh().entries[0].title, report["title"])
            os.unlink(d / (rid + ".json"))
            report["title"] = "Renamed report"
            publish.publish(report, d, rid)
            self.assertEqual(index.refresh().entries[0].title, "Renamed report")

    def test_snapshots_are_reused_until_they_are_old(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            publish.publish_file(FIXTURES[0], d)
            now = [100.0]
            index = listing.ReportIndex(store_for(d), clock=lambda: now[0], refresh_seconds=5)
            first = index.snapshot()
            publish.publish_file(FIXTURES[1], d)
            self.assertIs(index.snapshot(), first)
            now[0] += 5
            self.assertEqual(len(index.snapshot().entries), 2)

    def test_a_refresh_in_progress_is_not_waited_for(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            publish.publish_file(FIXTURES[0], d)
            now = [0.0]
            index = listing.ReportIndex(store_for(d), clock=lambda: now[0], refresh_seconds=5)
            first = index.snapshot()
            now[0] = 10
            with index._lock:  # another request is refreshing
                started = time.monotonic()
                self.assertIs(index.snapshot(), first)
                self.assertLess(time.monotonic() - started, 0.5)
                index._error = True  # ... and the last attempt failed: fail closed
                with self.assertRaises(listing.Unavailable):
                    index.snapshot()

    def test_concurrent_requests_build_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            for path in FIXTURES[:8]:
                publish.publish_file(path, d)
            store = store_for(d)
            index = listing.ReportIndex(store)
            results, errors = [], []
            with mock.patch.object(store, "get", wraps=store.get) as get:
                def work():
                    try:
                        results.append(index.snapshot())
                    except Exception as error:  # noqa: BLE001
                        errors.append(error)
                threads = [threading.Thread(target=work) for _ in range(12)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(30)
                self.assertEqual(errors, [])
                self.assertEqual(get.call_count, 8)
            self.assertTrue(all(r is None or len(r.entries) == 8 for r in results))
            self.assertTrue(any(r is not None for r in results))


class QueryTests(unittest.TestCase):
    def test_parse(self):
        q = listing.parse_query({"q": "  web-01\t\x00 ", "status": "ERROR", "severity": "high", "type": "routine",
                                 "order": "oldest", "page": "3"})
        self.assertEqual((q.q, q.status, q.severity, q.kind, q.order, q.page),
                         ("web-01", "ERROR", "high", "routine", "oldest", 3))
        self.assertEqual(q.active, 4)
        self.assertEqual(listing.parse_query({}), listing.Query())

    def test_params_leave_defaults_out(self):
        self.assertEqual(listing.Query().params(), [])
        self.assertEqual(listing.Query(q="a b", order="oldest", page=2).params(page=1), [("q", "a b"), ("order", "oldest")])

    def test_page_links(self):
        self.assertEqual(listing.page_links(1, 1), [1])
        self.assertEqual(listing.page_links(1, 4), [1, 2, 3, 4])
        self.assertEqual(listing.page_links(1, 120), [1, 2, 3, None, 120])
        self.assertEqual(listing.page_links(60, 120), [1, None, 58, 59, 60, 61, 62, None, 120])
        self.assertEqual(listing.page_links(120, 120), [1, None, 118, 119, 120])
        self.assertEqual(listing.page_links(4, 120), [1, 2, 3, 4, 5, 6, None, 120])


class ScaleTests(unittest.TestCase):
    """Several thousand reports: the first build runs once; later requests stay fast."""

    COUNT = 3000

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = directory(cls.tmp.name)
        cls.ids = reportgen.publish_many(cls.dir, cls.COUNT)
        cls.index = listing.ReportIndex(store_for(cls.dir))
        started = time.perf_counter()
        cls.snapshot = cls.index.refresh()
        cls.build_seconds = time.perf_counter() - started
        from tests_web.test_web import VALID_CONFIG
        from sakura_reports_web import config as cfg
        config = cfg.Config(**{**cfg.parse(VALID_CONFIG).__dict__, "publication_dir": cls.dir})
        cls.http = TestClient(create_app(config, Signed(), store_for(cls.dir), index=cls.index),
                              follow_redirects=False)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_every_report_is_listed_newest_first(self):
        self.assertEqual([e.report_id for e in self.snapshot.entries], self.ids)
        self.assertEqual(self.snapshot.unreadable, 0)
        # Generous bounds for a shared CI runner; locally about 2.5 s and 7 ms.
        self.assertLess(self.build_seconds, 60)
        started = time.perf_counter()
        self.index.refresh()
        self.assertLess(time.perf_counter() - started, 1.0)

    def test_pages_stay_fast(self):
        self.http.get("/reports")
        for params in ({}, {"page": "60"}, {"q": "web-01 security", "order": "severity"},
                       {"status": "ERROR", "type": "routine", "order": "oldest", "page": "3"}, {"q": "zz-no-match"}):
            with self.subTest(params):
                started = time.perf_counter()
                for _ in range(5):
                    response = self.http.get("/reports", params=params)
                elapsed = (time.perf_counter() - started) / 5
                self.assertEqual(response.status_code, 200)
                self.assertLess(elapsed, 0.5, f"{elapsed * 1000:.0f} ms per page")
                self.assertLessEqual(len(rows(response.text)), 25)

    def test_last_page_and_pager_window(self):
        page = self.http.get("/reports", params={"page": "120"}).text
        self.assertEqual(rows(page), self.ids[-25:])
        self.assertIn("Showing 2976 to 3000 of 3000 reports", page)
        self.assertIn('aria-label="Page 1"', page)
        self.assertIn('aria-label="Page 118"', page)
        self.assertNotIn('aria-label="Page 117"', page)
        self.assertLess(len(page), 120_000)


class ThemeTokenTests(unittest.TestCase):
    def test_the_system_dark_block_matches_the_chosen_dark_block(self):
        css = (PACKAGE / "static" / "css" / "tokens.css").read_text()
        chosen = re.search(r':root\[data-theme="dark"\] \{\n(.*?)\n\}', css, re.S).group(1)
        system = re.search(r'@media \(prefers-color-scheme: dark\) \{\n:root:not\(\[data-theme="light"\]\) \{\n(.*?)\n\}\n\}',
                           css, re.S).group(1)
        self.assertEqual(system, chosen)
        self.assertIn("color-scheme: dark", chosen)

    def test_the_light_tokens_match_the_approved_prototype(self):
        served = (PACKAGE / "static" / "css" / "tokens.css").read_text()
        proto = (PACKAGE.parent / "design" / "sakura-reports" / "prototype" / "css" / "tokens.css").read_text()
        block = lambda text: re.search(r"(:root \{.*?\n\})", text, re.S).group(1)  # noqa: E731
        self.assertEqual(block(served), block(proto))
        dark = lambda text: re.search(r'(:root\[data-theme="dark"\] \{.*?\n\})', text, re.S).group(1)  # noqa: E731
        self.assertEqual(dark(served), dark(proto))

    def test_scripts_are_small_and_have_no_network_or_html_injection(self):
        for name in ("theme.js", "app.js"):
            source = (PACKAGE / "static" / "js" / name).read_text()
            with self.subTest(name):
                self.assertLess(len(source), 8000)
                for banned in ("fetch(", "XMLHttpRequest", "innerHTML", "outerHTML", "insertAdjacentHTML",
                               "document.write", "eval(", "new Function", "http://", "https://", "import("):
                    self.assertNotIn(banned, source)


if __name__ == "__main__":
    unittest.main()


class ReviewFixTests(unittest.TestCase):
    """Fixes asked for before merging PR #52."""

    def client(self, d, index=None):
        return StateTests().client(d, index=index)

    def test_an_unsafe_directory_is_refused_even_with_a_fresh_cached_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            publish.publish_file(FIXTURES[0], d)
            index = listing.ReportIndex(store_for(d), refresh_seconds=3600)
            http = self.client(d, index=index)
            self.assertEqual(len(rows(http.get("/reports").text)), 1)
            for break_it, fix_it in ((lambda: os.chmod(d, 0o755), lambda: os.chmod(d, 0o750)),
                                     (lambda: os.chmod(d, 0o770), lambda: os.chmod(d, 0o750)),
                                     (lambda: os.rename(d, d.with_name("moved")), lambda: os.rename(d.with_name("moved"), d))):
                break_it()
                try:
                    with self.assertLogs("sakura.reports.web", "ERROR"):
                        response = http.get("/reports")
                finally:
                    fix_it()
                self.assertEqual(response.status_code, 503)
                self.assertEqual(rows(response.text), [])
                self.assertIn("The report list could not be loaded", response.text)
                self.assertEqual(len(rows(http.get("/reports").text)), 1)  # the same cache, once safe again

    def test_a_replaced_directory_is_refused_with_a_fresh_cached_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            publish.publish_file(FIXTURES[0], d)
            index = listing.ReportIndex(store_for(d), refresh_seconds=3600)
            index.refresh()
            os.rename(d, d.with_name("old"))
            directory(tmp)  # a new directory under the same name
            with self.assertLogs("sakura.reports.web", "ERROR"), self.assertRaises(listing.Unavailable):
                index.snapshot()

    def test_the_lock_is_held_from_the_check_to_the_end_of_the_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            publish.publish_file(FIXTURES[0], d)
            index = listing.ReportIndex(store_for(d))
            events, real_lock, real_rebuild = [], index._lock, index._rebuild

            class Recording:
                def acquire(self, blocking=True):
                    got = real_lock.acquire(blocking)
                    events.append(("acquire", got))
                    return got

                def release(self):
                    events.append(("release", None))
                    real_lock.release()

                def __enter__(self):
                    self.acquire()
                    return self

                def __exit__(self, *exc):
                    self.release()

            def rebuild():
                events.append(("rebuild", real_lock.locked()))
                return real_rebuild()
            index._lock, index._rebuild = Recording(), rebuild
            index.snapshot()
            self.assertEqual(events, [("acquire", True), ("rebuild", True), ("release", None)])

    def test_parallel_stale_requests_rebuild_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            publish.publish_file(FIXTURES[0], d)
            now = [0.0]
            index = listing.ReportIndex(store_for(d), clock=lambda: now[0], refresh_seconds=5)
            index.snapshot()
            now[0] = 100
            gate, entered, calls, real = threading.Event(), threading.Event(), [], index._rebuild

            def slow():
                calls.append(1)
                entered.set()
                gate.wait(10)
                return real()
            index._rebuild = slow
            first = threading.Thread(target=index.snapshot)
            first.start()
            self.assertTrue(entered.wait(10))
            results = [index.snapshot() for _ in range(5)]  # while the first one rebuilds
            gate.set()
            first.join(10)
            self.assertEqual(len(calls), 1)
            self.assertTrue(all(r is not None and len(r.entries) == 1 for r in results))

    def test_all_reports_invalid_is_not_shown_as_no_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            for n, body in enumerate((b'{"schema_version": 2}', b"not json")):
                path = d / f"20261201T120000-deadbeef000{n}.json"
                path.write_bytes(body)
                os.chmod(path, 0o640)
            with self.assertLogs("sakura.reports.web", "WARNING"):
                page = self.client(d).get("/reports").text
            self.assertIn("No published report could be read", page)
            self.assertIn("2 published reports were found, but none passed validation", page)
            self.assertNotIn("No reports published yet", page)
            self.assertNotIn('class="notice notice-warn list-notice"', page)  # said once, in the state
            self.assertNotIn("deadbeef", page)

    def test_custom_profiles_are_listed_and_filtered(self):
        source = next(p for p in FIXTURES if json.loads(p.read_text()).get("profile", {}).get("id") == "health")
        report = json.loads(source.read_text())
        report["profile"]["id"] = "custom-web-tier"
        report["profile"]["title"] = "Web tier checks"
        report["title"] = "Web tier checks"
        report["report_id"] = "20261210T101010-c0570a1e0001"
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            publish.publish(report, d, "20261210T101010-c0570a1e0001")
            publish.publish_file(source, d)
            http = self.client(d)
            page = http.get("/reports", params={"type": "custom"}).text
            self.assertEqual(rows(page), ["20261210T101010-c0570a1e0001"])
            self.assertIn("Custom profile, ID", page)
            self.assertIn('<option value="custom" selected>Custom profile</option>', page)
            self.assertEqual(rows(http.get("/reports", params={"type": "health"}).text), [source.stem])
            self.assertEqual(rows(http.get("/reports", params={"q": "custom-web-tier"}).text),
                             ["20261210T101010-c0570a1e0001"])
            self.assertEqual(rows(http.get("/reports", params={"type": "check"}).text), [])

    def test_every_built_in_profile_has_a_filter(self):
        import sakura_report_profiles as profiles
        self.assertEqual(set(profiles.PROFILES), set(listing.BUILT_IN_PROFILES))
        self.assertLessEqual(set(profiles.PROFILES), set(listing.KINDS))
        self.assertTrue(all(kind in listing.KIND_LABEL for kind in listing.KINDS))

    def test_commands_in_messages_parse_with_the_real_command_lines(self):
        import sakura_cli
        from sakura_reports_web import admin, cli as web_cli
        sources = list((PACKAGE / "templates").glob("*.html")) + list(PACKAGE.glob("*.py"))
        found = []
        for path in sources:
            for command in re.findall(r"<code>(sakura(?:-reports)? [^<{]+)</code>|'(sakura(?:-reports)? [a-z][^']+)'",
                                      path.read_text()):
                command = next(c for c in command if c)
                found.append((path.name, command))
                words = command.split()
                # The installed sakura-reports routes "user" to the account commands, "publication" to the
                # controller's and everything else to the administration commands (stage 11).
                if words[0] != "sakura-reports":
                    parser = sakura_cli.parser()
                elif words[1] == "user":
                    parser = web_cli._parser()
                elif words[1] == "publication":
                    parser, words = sakura_cli.parser(), ["sakura"] + words[1:]
                else:
                    parser = admin.parser()
                with self.subTest(command=command, file=path.name):
                    if words[1:] == ["install"]:  # named as the command; its required options follow
                        words += ["--controller-user", "ops", "--controller-root", "/srv/lab", "--domain", "a.example"]
                    if words[-1] in ("NAME", "add"):  # "user add" names the command; the account name follows
                        words = words + (["someone"] if words[-1] == "add" else [])
                        words = [w if w != "NAME" else "someone" for w in words]
                    try:
                        parser.parse_args(words[1:])
                    except SystemExit:
                        self.fail(f"{path.name}: {command!r} is not a valid command")
        self.assertIn(("reports.html", "sakura reports run health --target linux"), found)
        self.assertIn(("login.html", "sakura-reports user add"), found)
        self.assertIn(("admin.py", "sakura-reports rollback"), found)

    def test_search_has_a_visible_button(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = directory(tmp)
            publish.publish_file(FIXTURES[0], d)
            page = self.client(d).get("/reports").text
            self.assertRegex(page, r'<input class="input" id="q"[^>]*>\s*<button class="btn" type="submit" data-apply>Search</button>')
            css = (PACKAGE / "static" / "css" / "app.css").read_text()
            self.assertNotIn("[data-apply]:not(:focus)", css)  # never hidden
