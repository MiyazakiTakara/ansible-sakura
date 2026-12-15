"""Regression tests for the PR #48 review (issue #41, stage 3). Viewer venv only."""
import contextlib
import copy
import json
import logging
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import threading
import time
import unittest
from unittest import mock

from fastapi.testclient import TestClient

import sakura_report_publish as publish
import sakura_report_rules as rules
import sakura_reports_view as view
from sakura_reports_web import __main__ as launcher
from sakura_reports_web import config as cfg, store as store_module
from sakura_reports_web.app import create_app
from sakura_reports_web.security import CSP
from sakura_reports_web.store import INVALID, MISSING, OK, UNAVAILABLE, ReportStore, UnsafeDirectory

from tests_web.test_web import EXPECTED_HEADERS, FIXTURES, VALID_CONFIG, Published, Signed

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "design" / "sakura-reports" / "fixtures" / "reports"
BIG = json.loads((REPORTS / "20261214T054005-550c618a9261.json").read_text())
APP = json.loads((REPORTS / "20261210T210650-e57b93f3cfc7.json").read_text())
SECRET = "ghp_" + "a1" * 15


def rid(n):
    return "20260202T000000-%012x" % n


def operations(report):
    return [e for run in report["runs"] for e in run["events"] if e.get("type") == "operations"]


def censored_cases():
    """Saved reports whose publication withholds each kind of value, one kind at a time."""
    cases = {}

    def case(name, base, change):
        report = copy.deepcopy(base)
        change(report)
        cases[name] = report

    def secret_metric(r):
        event, key = next((e, k) for e in operations(r) for k, v in e["metrics"].items() if isinstance(v, str))
        event["metrics"][key] += " " + SECRET
    case("metric withheld as a suspected secret", BIG, secret_metric)
    case("metric withheld as invalid", BIG, lambda r: operations(r)[0]["metrics"].update(sneaky=1))
    case("metric withheld for a contract version", BIG,
         lambda r: r["runs"][2].update(metric_contract_version=999))
    case("metrics of an unregistered playbook", BIG, lambda r: r["runs"].append(
        {"run_id": "run-0099", "task": "custom", "playbook": "custom-check.yml", "rc": 0, "events": [
            {"type": "operations", "host": "web-02", "status": "OK", "metrics": {"x": 1}},
            {"type": "operations", "host": "web-02", "metrics": {"x": 1}}]}))
    case("unknown event withheld", BIG, lambda r: r["runs"][0]["events"].append({"type": "bogus", "host": "web-02"}))
    case("host-less event withheld", BIG, lambda r: r["runs"][1]["events"].append(
        {"type": "operations", "status": "OK", "metrics": {}}))
    case("free-text note withheld", BIG, lambda r: r["runs"][0].update(note="Traceback in /etc/app/secret.conf"))
    case("secret-like title withheld", BIG, lambda r: r.update(title="token=" + SECRET))
    case("unknown recommendation withheld", BIG,
         lambda r: r["assessment"]["findings"][0].update(recommendation="Call the on-call engineer"))
    case("finding metric withheld", BIG, lambda r: r["assessment"]["findings"][0].update(metric="not-a-key"))

    def policies(r):
        snapshot = rules.assessment(r)
        good = snapshot["policies"]
        assert good, "the fixture applies at least one policy"
        good[0]["title"] = "Locally renamed policy"
        good.append({"name": "nonsense", "unit": "parsecs", "direction": "higher_is_worse", "warning": 1, "high": 2})
        good.append(dict(good[0]))  # a duplicate name is withheld
        r["assessment"] = snapshot
    case("policies withheld and a policy title withheld", BIG, policies)
    case("Before/After metrics withheld as invalid", APP,
         lambda r: r["application_checks"][0]["metrics"].update({"unknown metric": 5}))
    case("Before/After metrics withheld as a suspected secret", APP,
         lambda r: r["application_checks"][1]["metrics"].update({next(iter(r["application_checks"][1]["metrics"])):
                                                                  "password=" + SECRET}))
    case("Before/After note withheld", APP, lambda r: r["application_checks"][1].update(note="free text"))
    case("Before/After of an unregistered check", APP, lambda r: r["application_checks"].append(
        {"host": "web-02", "playbook": "custom gate", "phase": "After", "status": "OK", "note": "",
         "metrics": {"x": 1}}))

    def everything(r):
        secret_metric(r)
        r["runs"][2]["metric_contract_version"] = 999
        r["runs"][0]["note"] = "free text"
        r["runs"][0]["events"].append({"type": "bogus", "host": "web-02"})
        r["title"] = "token=" + SECRET
        r["assessment"]["findings"][0]["recommendation"] = "Call me"
        r["application_checks"] = copy.deepcopy(APP["application_checks"])
        r["application_checks"][0]["metrics"]["unknown metric"] = 5
    case("all of them together", BIG, everything)
    return cases


class CensoredReportTests(Published):
    """Point 1: reports with withheld values read back, unchanged, and render."""

    def test_censored_reports_read_back_and_render(self):
        client = self.client()
        for n, (name, report) in enumerate(censored_cases().items(), 1):
            with self.subTest(name):
                report_id = rid(n)
                report = dict(report, report_id=report_id)
                self.assertEqual(publish.publish(report, self.dir, report_id), "published")
                published = json.loads((self.dir / (report_id + ".json")).read_bytes())
                self.assertGreater(sum(published["withheld"].values()), 0, "the case withholds something")
                state, projection = self.store.get(report_id)
                self.assertEqual(state, OK)
                self.assertEqual(projection, published)
                view.build(projection)
                response = client.get("/reports/" + report_id)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(SECRET, response.text)

    def test_re_projection_keeps_every_marker(self):
        for name, report in censored_cases().items():
            with self.subTest(name):
                published = json.loads(publish.encode(publish.project(report, report["report_id"])))
                source = {k: v for k, v in published.items() if k not in ("publication_version", "report_id",
                                                                           "withheld")}
                again = publish.project(source, report["report_id"], published=True)
                counted = again.pop("withheld")
                self.assertEqual(again, {k: v for k, v in published.items() if k != "withheld"})
                for key, value in counted.items():
                    self.assertLessEqual(value, published["withheld"][key], key)

    def test_markers_are_accepted_only_in_published_mode(self):
        # A producer cannot pass a marker off as a withheld value: publication ignores it.
        report = copy.deepcopy(BIG)
        event = operations(report)[0]
        event.pop("metrics")
        event["withheld"] = "suspected_secret"
        out = publish.project(report, BIG["report_id"])
        marker = next(e for e in operations(out) if e.get("host") == event["host"] and "withheld" in e)
        self.assertEqual(marker["withheld"], "invalid")


class TamperedMarkerTests(Published):
    """Points 1 and 2: markers and counts outside publication format 1 make the file invalid."""

    def published(self, report):
        return json.loads(publish.encode(publish.project(report, report["report_id"])))

    def check(self, value, expected):
        report_id = value["report_id"]
        path = self.dir / (report_id + ".json")
        path.unlink(missing_ok=True)
        path.write_bytes(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())
        os.chmod(path, publish.FILE_MODE)
        self.addCleanup(path.unlink, missing_ok=True)
        self.assertEqual(self.store.get(report_id)[0], expected)

    def test_tampered_markers(self):
        cases = censored_cases()
        base = self.published(dict(cases["all of them together"], report_id=rid(100)))
        self.check(base, OK)

        def marker_event(value):
            return next(e for e in operations(value) if e.get("withheld") == "suspected_secret")

        changes = {
            "unknown reason": lambda v: marker_event(v).update(withheld="other"),
            "unregistered on a registered check": lambda v: marker_event(v).update(withheld="unregistered"),
            "metrics next to a marker": lambda v: marker_event(v).update(metrics={"x": 1}),
            "extra key in a marker": lambda v: marker_event(v).update(stdout="x"),
            "bad status in a marker": lambda v: marker_event(v).update(status="FINE"),
            "Before/After marker with metrics": lambda v: v["application_checks"][0].update(metrics={"x": 1}),
            "Before/After unknown reason": lambda v: v["application_checks"][0].update(withheld="suspected_secret"),
            "Before/After extra key": lambda v: v["application_checks"][0].update(stdout="x"),
            "fewer withheld metrics than markers": lambda v: v["withheld"].update(metrics=0),
            "fewer withheld events than markers": lambda v: v["withheld"].update(events=0),
            "fewer withheld notes than shown": lambda v: v["withheld"].update(notes=0),
        }
        for name, change in changes.items():
            with self.subTest(name):
                value = copy.deepcopy(base)
                change(value)
                self.check(value, INVALID)

    def test_withheld_keeps_to_the_versioned_contract(self):
        base = self.published(dict(BIG, report_id=rid(101)))
        self.assertEqual(set(base["withheld"]), set(publish.WITHHELD_KEYS))
        self.check(base, OK)
        cases = {
            "missing key": lambda w: w.pop("titles"),
            "unknown key": lambda w: w.update(secrets=0),
            "renamed key": lambda w: w.update(invalid=w.pop("metrics")),
            "boolean": lambda w: w.update(events=True),
            "float": lambda w: w.update(events=1.0),
            "string": lambda w: w.update(events="1"),
            "negative": lambda w: w.update(events=-1),
            "too large": lambda w: w.update(events=10**9 + 1),
            "null": lambda w: w.update(events=None),
        }
        for name, change in cases.items():
            with self.subTest(name):
                value = copy.deepcopy(base)
                change(value["withheld"])
                self.check(value, INVALID)
        for name, withheld in (("list", []), ("null", None), ("missing", ...)):
            with self.subTest(name):
                value = copy.deepcopy(base)
                if withheld is ...:
                    value.pop("withheld")
                else:
                    value["withheld"] = withheld
                self.check(value, INVALID)
        larger = copy.deepcopy(base)
        larger["withheld"]["events"] = 5  # counts may exceed the markers left in the file
        self.check(larger, OK)


class DirectoryTests(unittest.TestCase):
    """Point 3: owner, group, mode, links, parents and replacement, checked at start and on every read."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        os.chmod(self.base, 0o750)
        self.dir = self.base / "published"
        self.dir.mkdir(mode=0o750)
        os.chmod(self.dir, 0o750)
        self.owner, self.group = os.getuid(), os.stat(self.dir).st_gid
        self.report_id = FIXTURES[-1].stem
        publish.publish_file(FIXTURES[-1], self.dir)

    def store(self, **changes):
        args = {"owner": self.owner, "group": self.group, "strict": False, **changes}
        return ReportStore(self.dir, args["owner"], args["group"], args["strict"])

    def test_start_requires_owner_group_and_mode(self):
        self.assertEqual(self.store().get(self.report_id)[0], OK)
        with self.assertRaisesRegex(UnsafeDirectory, "publishing account"):
            self.store(owner=self.owner + 1)
        with self.assertRaisesRegex(UnsafeDirectory, "publication group"):
            self.store(group=self.group + 1)
        for mode, reason in ((0o770, "group write"), (0o755, "access for others"), (0o751, "access for others"),
                             (0o710, "readable"), (0o700, "readable")):
            with self.subTest(oct(mode)):
                os.chmod(self.dir, mode)
                with self.assertRaises(UnsafeDirectory):
                    self.store()
        os.chmod(self.dir, 0o750)

    def test_parents_must_not_be_replaceable(self):
        for mode in (0o770, 0o757):
            with self.subTest(oct(mode)):
                os.chmod(self.base, mode)
                with self.assertRaisesRegex(UnsafeDirectory, "parent"):
                    self.store()
        os.chmod(self.base, 0o1777)  # sticky, like /tmp: others cannot rename our entries
        self.store()
        os.chmod(self.base, 0o750)
        with mock.patch.object(store_module.os, "lstat", side_effect=lambda p, *a, **k: _with_uid(p, 12345)):
            with self.assertRaisesRegex(UnsafeDirectory, "owned by root or the publishing account"):
                self.store()

    def test_viewer_account_rules_in_strict_mode(self):
        with self.assertRaisesRegex(UnsafeDirectory, "publishing account"):
            self.store(strict=True)  # this test runs as the publishing account
        other = self.owner + 1
        with mock.patch.object(store_module.os, "geteuid", return_value=0):
            with self.assertRaisesRegex(UnsafeDirectory, "root"):
                self.store(strict=True)
        with mock.patch.object(store_module.os, "geteuid", return_value=other), \
                mock.patch.object(store_module.os, "getegid", return_value=self.group + 1), \
                mock.patch.object(store_module.os, "getgroups", return_value=[]):
            with self.assertRaisesRegex(UnsafeDirectory, "not in the publication group"):
                self.store(strict=True)
        with mock.patch.object(store_module.os, "geteuid", return_value=other), \
                mock.patch.object(store_module.os, "getgroups", return_value=[self.group]), \
                mock.patch.object(store_module.os, "access", side_effect=lambda p, m: p == str(self.dir)):
            with self.assertRaisesRegex(UnsafeDirectory, "writable by the viewer"):
                self.store(strict=True)
        with mock.patch.object(store_module.os, "geteuid", return_value=other), \
                mock.patch.object(store_module.os, "getgroups", return_value=[self.group]), \
                mock.patch.object(store_module.os, "access", side_effect=lambda p, m: p == str(self.base)):
            with self.assertRaisesRegex(UnsafeDirectory, "parent"):
                self.store(strict=True)
        with mock.patch.object(store_module.os, "geteuid", return_value=other), \
                mock.patch.object(store_module.os, "getgroups", return_value=[self.group]), \
                mock.patch.object(store_module.os, "access", return_value=False):
            self.assertEqual(self.store(strict=True).get(self.report_id)[0], OK)

    def test_a_replaced_or_changed_directory_is_unavailable(self):
        store = self.store()
        self.assertEqual(store.get(self.report_id)[0], OK)
        moved = self.base / "moved"
        os.rename(self.dir, moved)
        shutil.copytree(moved, self.dir)  # same path, same content, another directory
        os.chmod(self.dir, 0o750)
        self.assertEqual(store.get(self.report_id), (UNAVAILABLE, None))
        shutil.rmtree(self.dir)
        os.symlink(moved, self.dir)  # the original, reached through a link
        self.assertEqual(store.get(self.report_id), (UNAVAILABLE, None))
        os.unlink(self.dir)
        os.rename(moved, self.dir)
        self.assertEqual(store.get(self.report_id)[0], OK)
        os.chmod(self.dir, 0o770)
        with self.assertLogs("sakura.reports.web", "ERROR"):
            self.assertEqual(store.get(self.report_id), (UNAVAILABLE, None))
        os.chmod(self.dir, 0o750)
        os.chmod(self.base, 0o777)
        self.assertEqual(store.get(self.report_id), (UNAVAILABLE, None))
        os.chmod(self.base, 0o750)
        self.assertEqual(store.get(self.report_id)[0], OK)

    def test_unavailable_directory_is_a_503_page_with_headers(self):
        store = self.store()
        config = cfg.Config(**{**cfg.parse(VALID_CONFIG).__dict__, "publication_dir": self.dir})
        client = TestClient(create_app(config, Signed(), store), follow_redirects=False)
        os.chmod(self.dir, 0o755)
        response = client.get("/reports/" + self.report_id)
        os.chmod(self.dir, 0o750)
        self.assertEqual(response.status_code, 503)
        self.assertIn("Reports unavailable", response.text)
        for name, value in EXPECTED_HEADERS.items():
            self.assertEqual(response.headers.get(name), value)

    def test_file_owner_group_and_mode(self):
        store = self.store()
        path = self.dir / (self.report_id + ".json")
        for mode in (0o600, 0o644, 0o660, 0o440, 0o4640):
            with self.subTest(oct(mode)):
                os.chmod(path, mode)
                self.assertEqual(store.get(self.report_id), (INVALID, None))
        os.chmod(path, publish.FILE_MODE)
        self.assertEqual(store.get(self.report_id)[0], OK)
        real = os.fstat
        for field in ("st_uid", "st_gid"):
            with self.subTest(field):
                def fake(fd, field=field):
                    info = real(fd)
                    if not stat.S_ISREG(info.st_mode):
                        return info
                    values = list(info)
                    values[{"st_uid": 4, "st_gid": 5}[field]] += 1
                    return os.stat_result(values)
                with mock.patch.object(store_module.os, "fstat", side_effect=fake):
                    self.assertEqual(store.get(self.report_id), (INVALID, None))

    def test_a_file_that_changes_while_read_is_not_used(self):
        store = self.store()
        with mock.patch.object(store_module, "_changed", return_value=True), \
                self.assertLogs("sakura.reports.web", "WARNING") as logs:
            self.assertEqual(store.get(self.report_id), (INVALID, None))
        self.assertIn("changed while read", "".join(logs.output))
        calls = []
        real_stat = os.stat

        def swapped(name, *args, **kwargs):  # the name points elsewhere once, then settles
            info = real_stat(name, *args, **kwargs)
            calls.append(name)
            if len(calls) == 1 and str(name).endswith(".json"):
                values = list(info)
                values[1] += 1
                return os.stat_result(values)
            return info
        with mock.patch.object(store_module.os, "stat", side_effect=swapped):
            self.assertEqual(store.get(self.report_id)[0], OK)
        self.assertEqual(len([c for c in calls if str(c).endswith(".json")]), 2)


def _with_uid(path, uid):
    info = os.stat(path, follow_symlinks=False)
    if str(path) != "/":
        return info
    values = list(info)
    values[4] = uid
    return os.stat_result(values)


class AllowedHostsTests(unittest.TestCase):
    """Point 4."""

    def parse(self, hosts):
        text = VALID_CONFIG.replace('["testserver"]', json.dumps(hosts))
        if hosts and isinstance(hosts[0], str) and re.fullmatch(r"[a-z0-9.-]+", hosts[0]):
            text = text.replace('"https://testserver"', json.dumps("https://" + hosts[0]))
        return cfg.parse(text)

    def test_valid_names(self):
        hosts = ["reports.example.edu", "testserver", "127.0.0.1", "xn--bcher-kva.example", "a-b.c-d.example",
                 "a" * 63 + ".example"]
        self.assertEqual(self.parse(hosts).allowed_hosts, tuple(hosts))

    def test_wildcards_and_invalid_names(self):
        bad = ["*", "*.example.edu", "reports.*", "rep*rts.example.edu", ".example.edu", "example.edu.",
               "Reports.example.edu", "reports.example.edu:443", "[::1]", "::1", "-bad.example", "bad-.example",
               "a..b", "", " ", "re ports.example", "re_ports.example", "999.1.1.1", "1.2.3", "01.2.3.4",
               "bücher.example", "a" * 64 + ".example", ("a" * 60 + ".") * 5, "example.123",
               "reports.example.edu/", "user@reports.example.edu", "%2a.example"]
        for host in bad:
            with self.subTest(host), self.assertRaises(cfg.ConfigError):
                self.parse([host])
        for hosts in ([], ["testserver", "testserver"], ["h%d" % i for i in range(17)], [5], [None], [["x"]]):
            with self.subTest(hosts), self.assertRaises(cfg.ConfigError):
                self.parse(hosts)
        with self.assertRaisesRegex(cfg.ConfigError, "wildcard"):
            self.parse(["ok.example", "*.example"])


TOML_VALUES = ('"text"', '""', "1", "0", "-1", "8470", "1.5", "nan", "inf", "true", "false",
               "1979-05-27T07:32:00Z", "1979-05-27", "07:32:00", "[]", '["local"]', '[1, "a"]', "[[1]]",
               "[{a = 1}]", "{a = 1}", "{}", '"/srv/published"', '"127.0.0.1"', '"*"', '"root"')


class ConfigTypeTests(unittest.TestCase):
    """Point 7: every setting given every TOML type gives a ConfigError or a valid config, nothing else."""

    SETTINGS = (
        (None, "publication_dir"), (None, "publication_owner"), (None, "publication_group"), (None, "data_dir"),
        (None, "allowed_hosts"), (None, "public_url"), ("listen", "host"), ("listen", "port"), ("auth", "methods"),
        ("security", "hsts"), (None, "listen"), (None, "auth"), (None, "security"),
    )
    VALID = {("security", "hsts"): {"true", "false"}, ("listen", "port"): {"8470"},
             ("listen", "host"): {'"127.0.0.1"'}, ("auth", "methods"): {'["local"]'}, (None, "allowed_hosts"): {'["local"]'},
             (None, "publication_dir"): {'"/srv/published"'}, (None, "publication_owner"): {'"text"'},
             (None, "publication_group"): {'"text"'}, (None, "security"): {"{}"}, (None, "listen"): {"{}"}}

    @staticmethod
    def text(section, key, literal):
        top = {"publication_dir": '"/srv/published"', "publication_owner": '"sakura"',
               "publication_group": '"sakura-reports"', "data_dir": '"/var/lib/sakura-reports"',
               "allowed_hosts": '["testserver", "local"]', "public_url": '"https://local"'}
        tables = {"listen": {"host": '"127.0.0.1"', "port": "8470"}, "auth": {"methods": '["local"]'},
                  "security": {"hsts": "false"}}
        if section is None and key in tables:
            tables.pop(key)
            top[key] = literal
        elif section is None:
            top[key] = literal
        else:
            tables[section][key] = literal
        lines = [f"{k} = {v}" for k, v in top.items()]
        for name, values in tables.items():
            lines.append(f"[{name}]")
            lines += [f"{k} = {v}" for k, v in values.items()]
        return "\n".join(lines) + "\n"

    def test_every_type_for_every_setting(self):
        for section, key in self.SETTINGS:
            for literal in TOML_VALUES + ("[1]", "[true]", '["local", 1]', '[["local"]]', "[{}]"):
                text = self.text(section, key, literal)
                with self.subTest(setting=f"{section}.{key}", value=literal):
                    if literal in self.VALID.get((section, key), ()):
                        self.assertIsInstance(cfg.parse(text), cfg.Config)
                    else:
                        with self.assertRaises(cfg.ConfigError):
                            cfg.parse(text)
        for elements in ("[[1]]", "[{a = 1}]", '[["local"]]', "[true]", "[1.5]"):
            with self.subTest(methods=elements), self.assertRaises(cfg.ConfigError):
                cfg.parse(self.text("auth", "methods", elements))

    def test_unreadable_files_are_refused_too(self):
        for data in (b"\xff\xfe", b"", b"\x00", "publication_dir = \"x\"\n" * 5000, b"a = 1\na = 2\n",
                     b"[listen]\n[listen]\n", b"= 1"):
            with self.subTest(data[:20]), self.assertRaises(cfg.ConfigError):
                cfg.parse(data)

    def test_the_launcher_refuses_every_bad_type_with_one_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            for literal in ("[[1]]", "1979-05-27", "{a = 1}", "nan", "true"):
                with self.subTest(literal):
                    path.write_text(self.text("auth", "methods", literal))
                    os.chmod(path, 0o600)
                    with mock.patch("sys.stderr") as err, mock.patch("uvicorn.run") as run:
                        self.assertEqual(launcher.main(["--config", str(path)]), 2)
                    run.assert_not_called()
                    written = "".join(c.args[0] for c in err.write.call_args_list)
                    self.assertTrue(written.startswith("sakura-reports-web: refusing to start:"))
                    self.assertNotIn("Traceback", written)
            # An unexpected failure is a refusal too, and its text is not shown.
            path.write_text(VALID_CONFIG)
            os.chmod(path, 0o600)
            with mock.patch.object(cfg, "account_ids", side_effect=RuntimeError(SECRET)), \
                    mock.patch("sys.stderr") as err:
                self.assertEqual(launcher.main(["--config", str(path)]), 2)
            written = "".join(c.args[0] for c in err.write.call_args_list)
            self.assertIn("unexpected RuntimeError", written)
            self.assertNotIn(SECRET, written)


class ErrorHeaderTests(Published):
    """Point 5: headers on unhandled 500s, routing errors and middleware responses."""

    def assert_headers(self, response):
        for name, value in EXPECTED_HEADERS.items():
            self.assertEqual(response.headers.get(name), value, name)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertNotIn("server", response.headers)

    def test_unhandled_exceptions(self):
        class Exploding:
            def get(self, report_id):
                raise RuntimeError("password=" + SECRET + " on web-02")
        for where, store, authenticator in (
                ("store", Exploding(), Signed()),
                ("template", self.store, Signed()),
        ):
            with self.subTest(where):
                app = create_app(self.config(), authenticator, store)
                client = TestClient(app, follow_redirects=False)
                patch = (mock.patch("fastapi.templating.Jinja2Templates.TemplateResponse",
                                    side_effect=KeyError(SECRET))
                         if where == "template" else contextlib.nullcontext())
                with patch, self.assertLogs("sakura.reports.web", "ERROR") as logs:
                    response = client.get("/reports/" + FIXTURES[-1].stem)
                self.assertEqual(response.status_code, 500)
                self.assertTrue(response.headers["content-type"].startswith("text/html"))
                self.assertIn("Something went wrong", response.text)
                self.assertNotIn(SECRET, response.text)
                self.assert_headers(response)
                self.assertNotIn(SECRET, "".join(logs.output))
                self.assertTrue(all(r.exc_info is None for r in logs.records))

    def test_routing_and_middleware_responses(self):
        client = self.client()
        cases = {
            "/nothing": 404, "/reports/": 307, "/static/missing.css": 404, "/login/": 307,
            "/reports/" + FIXTURES[-1].stem + "/": 307,
        }
        for path, status in cases.items():
            with self.subTest(path):
                response = client.get(path)
                self.assertEqual(response.status_code, status)
                self.assert_headers(response)
        for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS"):
            with self.subTest(method):
                response = client.request(method, "/reports")
                self.assertEqual(response.status_code, 405)
                self.assert_headers(response)
        response = client.get("/reports", headers={"host": "evil.example"})  # TrustedHostMiddleware
        self.assertEqual(response.status_code, 400)
        self.assert_headers(response)
        response = client.get("/reports", headers={"host": "*.example"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.headers["content-security-policy"], CSP)


class LogTests(Published):
    """Point 6: no report data or secret reaches the log, through exception text or otherwise."""

    def test_invalid_reports_log_id_and_reason_only(self):
        report_id = rid(200)
        path = self.dir / (report_id + ".json")
        cases = {
            "not json": ("password=" + SECRET).encode(),
            "bad utf-8": b"\xff" + SECRET.encode(),
            "duplicate key": ('{"x":"%s","x":1}' % SECRET).encode(),
            "extra key": json.dumps(dict(json.loads((self.dir / (FIXTURES[-1].stem + ".json")).read_bytes()),
                                         report_id=report_id, stdout=SECRET)).encode(),
            "deep": b"[" * 100000 + SECRET.encode(),
        }
        for name, data in cases.items():
            with self.subTest(name):
                path.unlink(missing_ok=True)
                path.write_bytes(data)
                os.chmod(path, publish.FILE_MODE)
                with self.assertLogs("sakura.reports.web", "WARNING") as logs:
                    self.assertEqual(self.store.get(report_id), (INVALID, None))
                text = "".join(logs.output)
                self.assertNotIn(SECRET, text)
                self.assertIn(report_id, text)
                self.assertTrue(all(r.exc_info is None for r in logs.records))
        path.unlink()

    def test_configuration_errors_quote_no_values(self):
        for text in (f'publication_dir = "{SECRET}', f'"{SECRET} = x" = 1\n' + VALID_CONFIG,
                     VALID_CONFIG + f'\ntoken = "{SECRET}"\n', f'publication_dir = "{SECRET}"\n'):
            with self.subTest(text[:30]):
                with self.assertRaises(cfg.ConfigError) as caught:
                    cfg.parse(text)
                self.assertNotIn(SECRET, str(caught.exception))

    def test_view_model_failure_logs_the_type_only(self):
        with mock.patch("sakura_reports_web.app.view.build", side_effect=ValueError(SECRET)), \
                self.assertLogs("sakura.reports.web", "ERROR") as logs:
            response = self.client().get("/reports/" + FIXTURES[-1].stem)
        self.assertEqual(response.status_code, 500)
        self.assertIn("ValueError", "".join(logs.output))
        self.assertNotIn(SECRET, "".join(logs.output))
        self.assertTrue(all(r.exc_info is None for r in logs.records))


class ConcurrencyTests(unittest.TestCase):
    """Point 8: reading while publication writes, including its temporary second link."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "published"
        self.dir.mkdir(mode=0o750)
        os.chmod(self.dir, 0o750)
        self.store = ReportStore(self.dir, os.getuid(), os.stat(self.dir).st_gid, strict=False)

    def test_a_temporary_second_link_is_waited_for(self):
        report_id = FIXTURES[-1].stem
        publish.publish_file(FIXTURES[-1], self.dir)
        temp = self.dir / ("." + report_id + ".0123456789abcdef.tmp")
        os.link(self.dir / (report_id + ".json"), temp)
        timer = threading.Timer(0.15, temp.unlink)
        timer.start()
        started = time.monotonic()
        state, _ = self.store.get(report_id)
        timer.join()
        self.assertEqual(state, OK)
        self.assertGreater(time.monotonic() - started, 0.1)

    def test_a_lasting_second_link_is_refused(self):
        report_id = FIXTURES[-1].stem
        publish.publish_file(FIXTURES[-1], self.dir)
        os.link(self.dir / (report_id + ".json"), self.dir / "copy")
        with self.assertLogs("sakura.reports.web", "WARNING") as logs:
            self.assertEqual(self.store.get(report_id), (INVALID, None))
        self.assertIn("second link", "".join(logs.output))

    def test_readers_during_concurrent_publication(self):
        real_unlink = os.unlink

        def slow_unlink(path, *args, **kwargs):  # widen publication's two-link window
            if str(path).endswith(".tmp"):
                time.sleep(0.03)
            return real_unlink(path, *args, **kwargs)

        paths = FIXTURES[:12]
        ids = [p.stem for p in paths]
        seen, errors = [], []
        done = threading.Event()

        def publisher():
            try:
                for path in paths:
                    publish.publish_file(path, self.dir)
                    publish.publish_file(path, self.dir)  # a second writer: "unchanged"
            except Exception as error:  # pragma: no cover - reported below
                errors.append(error)
            finally:
                done.set()

        def reader():
            while not done.is_set():
                for report_id in ids:
                    seen.append(self.store.get(report_id)[0])

        waits = []
        real_sleep = time.sleep

        def counted_sleep(seconds):
            waits.append(seconds)
            real_sleep(seconds)

        with mock.patch.object(os, "unlink", slow_unlink), \
                mock.patch.object(store_module.time, "sleep", counted_sleep):
            threads = [threading.Thread(target=publisher)] + [threading.Thread(target=reader) for _ in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(60)
        self.assertEqual(errors, [])
        self.assertTrue(seen)
        self.assertLessEqual(set(seen), {OK, MISSING})
        self.assertIn(OK, seen)
        self.assertTrue(waits, "readers met publication's two-link window")
        for report_id in ids:
            self.assertEqual(self.store.get(report_id)[0], OK)


if __name__ == "__main__":
    unittest.main()
