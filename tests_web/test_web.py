"""Stage 3 (issue #41): the viewer skeleton. Runs in the viewer's own venv only.

    python3 -m venv /tmp/sakura-web
    /tmp/sakura-web/bin/pip install --require-hashes --no-deps -r sakura_reports_web/requirements.lock \
        -r sakura_reports_web/requirements-test.lock
    /tmp/sakura-web/bin/python -m unittest discover -s tests_web -t .
"""
import hashlib
import importlib.metadata
import grp
import json
import os
import pwd
from pathlib import Path
import re
import stat
import tempfile
import unittest
from unittest import mock

from fastapi.testclient import TestClient

import sakura_report_publish as publish
from sakura_reports_web import __main__ as launcher
from sakura_reports_web import auth, config as cfg, store as store_module
from sakura_reports_web.app import FailClosed, create_app, create_from_config
from sakura_reports_web.auth import Principal
from sakura_reports_web.security import CSP, json_script
from sakura_reports_web.store import INVALID, MISSING, OK, REMOVED, ReportStore, UnsafeDirectory

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "sakura_reports_web"
FIXTURES = sorted((ROOT / "design" / "sakura-reports" / "fixtures" / "reports").glob("*.json")) + sorted(
    (ROOT / "design" / "sakura-reports" / "fixtures" / "scale").glob("*.json"))
GOOD = "20261214T054005-550c618a9261"
VALID_CONFIG = """
publication_dir = "/srv/published"
publication_owner = "sakura"
publication_group = "sakura-reports"
data_dir = "/var/lib/sakura-reports"
allowed_hosts = ["testserver"]
public_url = "https://testserver"

[auth]
methods = ["local"]
"""


class Signed:
    """Test authenticator: signed in unless the request carries ``x-test-signed-out``."""

    def __init__(self, fail=False):
        self.fail = fail

    def authenticate(self, request):
        if self.fail:
            raise RuntimeError("broken")
        if request.headers.get("x-test-signed-out"):
            return None
        return Principal("reviewer <b>", "local")

    def sign_in(self, request, username, password):
        from sakura_reports_web.sessions import SignIn
        return SignIn("failed")

    def sign_out(self, request):
        pass


class Published(unittest.TestCase):
    """A temporary publication directory filled by the real publication module."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name) / "published"
        cls.dir.mkdir(mode=0o750)
        os.chmod(cls.dir, 0o750)
        for path in FIXTURES:
            assert publish.publish_file(path, cls.dir) == "published"
        cls.owner, cls.group = os.getuid(), os.stat(cls.dir).st_gid
        cls.store = ReportStore(cls.dir, cls.owner, cls.group, strict=False)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def config(self, **changes):
        base = cfg.parse(VALID_CONFIG)
        return cfg.Config(**{**base.__dict__, "publication_dir": self.dir, **changes})

    def client(self, authenticator=None, **changes):
        app = create_app(self.config(**changes), authenticator or Signed(), self.store)
        return TestClient(app, follow_redirects=False)


class ConfigTests(unittest.TestCase):
    def test_a_valid_configuration(self):
        c = cfg.parse(VALID_CONFIG)
        self.assertEqual((str(c.publication_dir), c.allowed_hosts, c.host, c.port, c.auth_methods, c.hsts,
                          c.publication_owner, c.publication_group),
                         ("/srv/published", ("testserver",), "127.0.0.1", 8470, ("local",), False, "sakura",
                          "sakura-reports"))

    def test_fail_closed_on_every_unsafe_or_unknown_setting(self):
        cases = {
            "no auth": VALID_CONFIG.replace('[auth]\nmethods = ["local"]', ""),
            "empty methods": VALID_CONFIG.replace('["local"]', "[]"),
            "anonymous": VALID_CONFIG.replace('["local"]', '["anonymous"]'),
            "duplicate method": VALID_CONFIG.replace('["local"]', '["local", "local"]'),
            "public bind": VALID_CONFIG + '[listen]\nhost = "0.0.0.0"\n',
            "host name bind": VALID_CONFIG + '[listen]\nhost = "localhost"\n',
            "low port": VALID_CONFIG + "[listen]\nport = 80\n",
            "string port": VALID_CONFIG + '[listen]\nport = "8470"\n',
            "wildcard host": VALID_CONFIG.replace('["testserver"]', '["*"]'),
            "no hosts": VALID_CONFIG.replace('["testserver"]', "[]"),
            "relative directory": VALID_CONFIG.replace('"/srv/published"', '"srv/published"'),
            "unnormalised directory": VALID_CONFIG.replace('"/srv/published"', '"/srv/../etc"'),
            "unknown key": VALID_CONFIG + 'debug = true\n',
            "unknown auth key": VALID_CONFIG + 'allow_anonymous = true\n',
            "hsts not bool": VALID_CONFIG + '[security]\nhsts = "yes"\n',
            "not toml": "publication_dir = ",
        }
        for name, text in cases.items():
            with self.subTest(name), self.assertRaises(cfg.ConfigError):
                cfg.parse(text)

    def test_the_file_must_be_private_and_real(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(VALID_CONFIG)
            os.chmod(path, 0o600)
            self.assertEqual(cfg.load(path).auth_methods, ("local",))
            os.chmod(path, 0o620)
            with self.assertRaises(cfg.ConfigError):
                cfg.load(path)
            os.chmod(path, 0o600)
            link = Path(tmp) / "link.toml"
            link.symlink_to(path)
            with self.assertRaises(cfg.ConfigError):
                cfg.load(link)
            with self.assertRaises(cfg.ConfigError):
                cfg.load(Path(tmp) / "missing.toml")
            with self.assertRaises(cfg.ConfigError):
                cfg.load("relative.toml")


class FailClosedTests(Published):
    def test_no_authenticator_no_application(self):
        for authenticator in (None, object()):
            with self.subTest(authenticator), self.assertRaises(FailClosed):
                create_app(self.config(), authenticator, self.store)

    def test_oidc_without_its_settings_is_refused(self):
        for methods in (("oidc",), ("local", "oidc")):
            with self.subTest(methods), self.assertRaises(auth.NotAvailable):
                auth.from_config(self.config(auth_methods=methods))

    def test_local_sign_in_needs_a_usable_account_database(self):
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(auth.Unavailable):
            auth.from_config(self.config(auth_methods=("local",), data_dir=Path(tmp) / "missing"))

    def test_the_launcher_refuses_to_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(VALID_CONFIG.replace("/srv/published", str(self.dir))
                            .replace('"sakura"', '"%s"' % pwd.getpwuid(self.owner).pw_name)
                            .replace('"sakura-reports"', '"%s"' % grp.getgrgid(self.group).gr_name))
            os.chmod(path, 0o600)
            with self.assertRaises(UnsafeDirectory):  # this (test) account is the publishing account
                create_from_config(path)
            # The data directory in VALID_CONFIG does not exist here: no accounts, no start.
            with mock.patch.object(store_module, "check_directory"), self.assertRaises(auth.Unavailable):
                create_from_config(path)
            with mock.patch("sys.stderr") as err:
                self.assertEqual(launcher.main(["--config", str(path)]), 2)
                self.assertIn("refusing to start", "".join(c.args[0] for c in err.write.call_args_list))
            with mock.patch("sys.stderr"):
                self.assertEqual(launcher.main(["--config", str(Path(tmp) / "missing.toml")]), 2)
            with mock.patch("uvicorn.run") as run, mock.patch("sys.stderr"):
                launcher.main(["--config", str(path)])
                run.assert_not_called()


class StoreTests(Published):
    def write(self, name, data, mode=0o640):
        path = self.dir / name
        path.write_bytes(data)
        os.chmod(path, mode)
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        return path

    def good_bytes(self):
        return (self.dir / (GOOD + ".json")).read_bytes()

    def test_every_published_fixture_reads_back(self):
        for path in FIXTURES:
            with self.subTest(path.stem):
                state, projection = self.store.get(path.stem)
                self.assertEqual(state, OK)
                self.assertEqual(projection["report_id"], path.stem)

    def test_missing_removed_and_malformed_ids(self):
        self.assertEqual(self.store.get("20260101T000000-000000000000"), (MISSING, None))
        self.write("20260101T000000-00000000000a.removed", b"")
        self.assertEqual(self.store.get("20260101T000000-00000000000a"), (REMOVED, None))
        for bad in ("../" + GOOD, GOOD.upper(), GOOD + ".json", "", "x" * 300, None, GOOD[:-1]):
            self.assertEqual(self.store.get(bad), (MISSING, None))

    def test_tampered_files_are_invalid(self):
        good = json.loads(self.good_bytes())
        rid = "20260101T000000-0000000000aa"

        def as_published(value):
            value = dict(value, report_id=rid)
            return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode() + b"\n"

        unregistered = json.loads(json.dumps(good))
        event = next(e for r in unregistered["runs"] for e in r["events"] if e["type"] == "operations")
        event["metrics"]["Api token"] = "abc"
        cases = {
            "secret-like title": as_published(dict(good, title="password=Hunter2Hunter2Hunter2")),
            "unregistered metric": as_published(unregistered),
            "extra key": as_published(dict(good, stdout="secret")),
            "wrong id": self.good_bytes(),
            "wrong version": as_published(dict(good, publication_version=2)),
            "duplicate key": b'{"report_id":"' + rid.encode() + b'","report_id":"' + rid.encode() + b'"}',
            "nan": as_published(good).replace(b'"rc":0', b'"rc":NaN', 1),
            "not utf-8": b"\xff\xfe",
            "not an object": b"[]",
            "withheld negative": as_published(dict(good, withheld={"invalid": -1})),
            "deep nesting": b"[" * 100000 + b"]" * 100000,
        }
        for name, data in cases.items():
            with self.subTest(name):
                self.write(rid + ".json", data)
                self.assertEqual(self.store.get(rid), (INVALID, None))
        self.write(rid + ".json", as_published(good))
        self.assertEqual(self.store.get(rid)[0], OK)  # the untouched copy passes
        # Trust boundary: a value publication itself allows, written by the publishing
        # account, cannot be told apart from a genuine one. Only that account can write.
        edited = json.loads(json.dumps(good))
        edited["runs"][0]["rc"] = 99
        self.write(rid + ".json", as_published(edited))
        self.assertEqual(self.store.get(rid)[0], OK)

    def test_unsafe_files_are_invalid(self):
        rid = "20260101T000000-0000000000bb"
        target = self.write("elsewhere.json", self.good_bytes())
        link = self.dir / (rid + ".json")
        link.symlink_to(target)
        self.addCleanup(lambda: link.unlink(missing_ok=True))
        self.assertEqual(self.store.get(rid), (INVALID, None))
        link.unlink()
        os.link(target, link)  # a second hard link
        self.assertEqual(self.store.get(rid), (INVALID, None))
        link.unlink()
        self.write(rid + ".json", self.good_bytes(), mode=0o660)
        self.assertEqual(self.store.get(rid), (INVALID, None))
        (self.dir / (rid + ".json")).unlink()
        fifo = self.dir / (rid + ".json")
        os.mkfifo(fifo, 0o640)
        self.addCleanup(lambda: fifo.unlink(missing_ok=True))
        self.assertEqual(self.store.get(rid), (INVALID, None))

    def test_the_directory_must_be_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            open_dir = Path(tmp) / "open"
            open_dir.mkdir()
            os.chmod(open_dir, 0o777)
            with self.assertRaises(UnsafeDirectory):
                ReportStore(open_dir, self.owner, os.stat(open_dir).st_gid, strict=False)
            link = Path(tmp) / "link"
            link.symlink_to(self.dir)
            with self.assertRaises(UnsafeDirectory):
                ReportStore(link, self.owner, self.group, strict=False)
            with self.assertRaises(UnsafeDirectory):
                ReportStore(self.dir, self.owner, self.group)  # the viewer may not be the publisher
            with self.assertRaises(UnsafeDirectory):
                ReportStore("relative/dir", self.owner, self.group, strict=False)


EXPECTED_HEADERS = {
    "content-security-policy": CSP,
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-resource-policy": "same-origin",
}


class AppTests(Published):
    def assert_headers(self, response, cache="no-store"):
        for name, value in EXPECTED_HEADERS.items():
            self.assertEqual(response.headers.get(name), value, name)
        self.assertIn("camera=()", response.headers["permissions-policy"])
        # Retired features make current browsers log an error on every page.
        self.assertNotIn("interest-cohort", response.headers["permissions-policy"])
        self.assertEqual(response.headers.get("cache-control"), cache)
        self.assertNotIn("server", response.headers)
        self.assertNotIn("strict-transport-security", response.headers)

    def test_csp_is_strict(self):
        for directive in ("default-src 'none'", "script-src 'self'", "style-src 'self'", "frame-ancestors 'none'",
                          "object-src 'none'", "base-uri 'none'", "form-action 'self'"):
            self.assertIn(directive, CSP)
        self.assertNotIn("unsafe", CSP)
        self.assertNotIn("http", CSP)

    def test_a_report_page_for_a_signed_in_user(self):
        client = self.client()
        for path in FIXTURES:
            with self.subTest(path.stem):
                response = client.get("/reports/" + path.stem)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.headers["content-type"].startswith("text/html"))
                self.assert_headers(response)
                self.assertIn(path.stem, response.text)
                self.assertNotIn("publication_version", response.text)  # never the raw projection
                self.assertNotIn("<script>", response.text)
                self.assertNotIn(" style=", response.text)  # CSP allows no inline style

    def test_no_anonymous_access(self):
        client = self.client()
        signed_out = {"x-test-signed-out": "1"}
        response = client.get("/reports/" + GOOD, headers=signed_out)
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/login?next=/reports/" + GOOD))
        self.assert_headers(response)
        self.assertEqual(client.get("/reports/../../etc/passwd", headers=signed_out).status_code, 404)  # no route
        for path in ("/reports", "/reports/20260101T000000-000000000000",
                     "/reports/not-an-id"):
            with self.subTest(path):
                response = client.get(path, headers=signed_out)
                self.assertEqual(response.status_code, 303)
                self.assertTrue(response.headers["location"].startswith("/login?next=/reports"))
                self.assertNotIn("not-an-id", response.headers["location"])
        # A failing authenticator is a signed-out visitor, never an open door.
        broken = self.client(Signed(fail=True))
        self.assertEqual(broken.get("/reports/" + GOOD).status_code, 303)

    def test_invalid_ids_and_unknown_reports_are_404(self):
        client = self.client()
        for path in ("/reports/not-an-id", "/reports/" + GOOD.upper(), "/reports/" + GOOD + ".json",
                     "/reports/" + GOOD[:-1], "/reports/%2e%2e%2fetc%2fpasswd", "/reports/" + "1" * 5000,
                     "/reports/20260101T000000-000000000000", "/reports/" + GOOD + "/x", "/nothing"):
            with self.subTest(path):
                response = client.get(path)
                self.assertEqual(response.status_code, 404)
                self.assertTrue(response.headers["content-type"].startswith("text/html"))
                self.assert_headers(response)

    def test_removed_and_invalid_reports(self):
        rid = "20260101T000000-0000000000cc"
        removed = self.dir / (rid + ".removed")
        removed.write_bytes(b"")
        self.addCleanup(removed.unlink)
        response = self.client().get("/reports/" + rid)
        self.assertEqual(response.status_code, 410)
        self.assertIn("Report removed", response.text)
        self.assert_headers(response)
        rid = "20260101T000000-0000000000dd"
        bad = self.dir / (rid + ".json")
        bad.write_bytes(b'{"publication_version":1}')
        os.chmod(bad, 0o640)
        self.addCleanup(bad.unlink)
        with self.assertLogs("sakura.reports.web", "WARNING") as logs:
            response = self.client().get("/reports/" + rid)
        self.assertEqual(response.status_code, 500)
        self.assertIn("Report cannot be shown", response.text)
        self.assertNotIn("publication_version", response.text)
        self.assertNotIn("publication_version", "".join(logs.output))
        self.assert_headers(response)

    def test_no_route_serves_json(self):
        client = self.client()
        for path in ("/openapi.json", "/docs", "/redoc", "/docs/oauth2-redirect", "/reports.json",
                     "/reports/" + GOOD + ".json", "/static/../" + GOOD + ".json"):
            with self.subTest(path):
                response = client.get(path)
                self.assertEqual(response.status_code, 404)
                self.assertFalse(response.headers["content-type"].startswith("application/json"))
        app = client.app
        for route in app.routes:
            if getattr(route, "path", "").startswith("/static"):
                continue
            self.assertIn(route.path, ("/healthz", "/", "/login", "/logout", "/reports", "/reports/{report_id}"))
        for path in ("/healthz", "/", "/login", "/reports", "/reports/" + GOOD):
            response = client.get(path)
            self.assertNotIn("json", response.headers.get("content-type", ""))

    def test_methods_other_than_get_are_refused(self):
        client = self.client()
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            response = client.request(method, "/reports/" + GOOD)
            self.assertEqual(response.status_code, 405)
            self.assertTrue(response.headers["content-type"].startswith("text/html"))
            self.assert_headers(response)

    def test_unknown_host_is_refused(self):
        response = self.client().get("/reports/" + GOOD, headers={"host": "evil.example"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.headers["content-security-policy"], CSP)

    def test_hsts_only_when_configured(self):
        response = self.client(hsts=True).get("/reports/" + GOOD)
        self.assertEqual(response.headers["strict-transport-security"], "max-age=31536000; includeSubDomains")

    def test_sign_in_page_and_next(self):
        client = self.client()
        for given, kept in (("/reports/" + GOOD, "/reports/" + GOOD), ("https://evil.example", "/reports"),
                            ("//evil.example", "/reports"), ("/reports/../admin", "/reports"),
                            ("/reports/" + GOOD + "?x=1", "/reports"), ("javascript:alert(1)", "/reports")):
            with self.subTest(given):
                self.assertEqual(auth.safe_next(given), kept)
                response = client.get("/login", params={"next": given}, headers={"x-test-signed-out": "1"})
                self.assertEqual(response.status_code, 200)
                self.assertIn('name="next" value="' + kept + '"', response.text)
                self.assert_headers(response)
                # Already signed in: straight to the target, never anywhere else.
                response = client.get("/login", params={"next": given}, follow_redirects=False)
                self.assertEqual((response.status_code, response.headers["location"]), (303, kept))

    def test_templates_escape_everything(self):
        response = self.client().get("/reports/" + GOOD)
        self.assertIn("reviewer &lt;b&gt;", response.text)
        self.assertNotIn("reviewer <b>", response.text)

    def test_a_hostile_published_title_is_escaped(self):
        rid = "20260101T000000-0000000000ee"
        good = json.loads((self.dir / (GOOD + ".json")).read_bytes())
        hostile = "<script>alert(1)</script><img src=x onerror=alert(2)>"
        value = dict(good, report_id=rid, title=hostile)
        path = self.dir / (rid + ".json")
        path.write_bytes(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())
        os.chmod(path, 0o640)
        self.addCleanup(path.unlink)
        response = self.client().get("/reports/" + rid)
        self.assertEqual(response.status_code, 200)  # publication allows the characters in a title
        self.assertNotIn("<script>alert", response.text)
        self.assertNotIn("<img src=x", response.text)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", response.text)

    def test_json_data_blocks_cannot_break_out(self):
        block = str(json_script({"t": "</script><script>alert(1)</script>&\u2028"}, 'x"><'))
        self.assertNotIn("</script><script>", block)
        self.assertIn("\\u003c/script\\u003e", block)
        self.assertIn("\\u2028", block)
        self.assertIn('id="x&#34;&gt;&lt;"', block)
        self.assertEqual(block.count("</script>"), 1)

    def test_static_assets_are_local_and_safe(self):
        client = self.client()
        for path, kind in (("/static/css/tokens.css", "text/css"), ("/static/css/app.css", "text/css"),
                           ("/static/fonts/ibm-plex-sans-latin-400-normal.woff2", "font/woff2"),
                           ("/static/vendor/echarts/echarts.sakura.min.js", "javascript")):
            with self.subTest(path):
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(kind, response.headers["content-type"])
                self.assert_headers(response, cache="public, max-age=3600")
        for path in ("/static/../app.py", "/static/%2e%2e/app.py", "/static/", "/static/css/",
                     "/static/vendor/echarts/missing.js"):
            with self.subTest(path):
                self.assertEqual(client.get(path).status_code, 404)

    def test_pages_reference_only_local_resources(self):
        for path in list((PACKAGE / "templates").glob("*.html")) + list((PACKAGE / "static" / "css").glob("*.css")):
            text = path.read_text()
            self.assertNotRegex(text, r"(?i)(https?:)?//[a-z0-9.-]+\.[a-z]{2,}/", path.name)
            # Scripts: only the same-origin files below, never inline code.
            for tag in re.findall(r"(?i)<script(?![^>]*application/json)[^>]*>", text):
                self.assertIn(tag, ('<script src="/static/js/theme.js">', '<script src="/static/js/app.js" defer>',
                                    '<script src="/static/vendor/echarts/echarts.sakura.min.js" defer>',
                                    '<script src="/static/js/charts.js" defer>',
                                    '<script src="/static/js/report.js" defer>'), path.name)
            self.assertNotRegex(text, r"(?i)\sstyle=|\son[a-z]+=", path.name)


class AssetAndDependencyTests(unittest.TestCase):
    ECHARTS = "f8e9aa3e05856444b2622e09404815d6f27a722697a6d809c076a43a752d230f"
    # Reviewed licence of every pinned distribution (production lock, then test-only lock).
    LICENCES = {
        "annotated-doc": "MIT", "annotated-types": "MIT", "anyio": "MIT", "click": "BSD-3-Clause",
        "fastapi": "MIT", "h11": "MIT", "idna": "BSD-3-Clause", "jinja2": "BSD-3-Clause",
        "markupsafe": "BSD-3-Clause", "opentelemetry-api": "Apache-2.0", "pydantic": "MIT", "pydantic-core": "MIT",
        "starlette": "BSD-3-Clause", "typing-extensions": "PSF-2.0", "typing-inspection": "MIT",
        "uvicorn": "BSD-3-Clause", "argon2-cffi": "MIT", "argon2-cffi-bindings": "MIT", "cffi": "MIT-0",
        "pycparser": "BSD-3-Clause", "pyjwt": "MIT", "cryptography": "Apache-2.0 OR BSD-3-Clause",
        "certifi": "MPL-2.0", "httpcore": "BSD-3-Clause", "httpx": "BSD-3-Clause",
    }
    CLASSIFIERS = {"MIT License": "MIT", "BSD License": "BSD-3-Clause",
                   "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0"}

    def test_the_vendored_echarts_bundle_is_the_reviewed_one(self):
        bundle = PACKAGE / "static" / "vendor" / "echarts" / "echarts.sakura.min.js"
        self.assertEqual(hashlib.sha256(bundle.read_bytes()).hexdigest(), self.ECHARTS)
        reviewed = ROOT / "design" / "sakura-reports" / "prototype" / "vendor" / "echarts"
        for name in ("LICENSE", "LICENSE-zrender", "LICENSE-tslib", "NOTICE"):
            self.assertEqual((bundle.parent / name).read_bytes(), (reviewed / name).read_bytes())

    def test_fonts_ship_with_their_licence(self):
        fonts = PACKAGE / "static" / "fonts"
        self.assertIn("SIL OPEN FONT LICENSE", (fonts / "OFL-IBM-Plex.txt").read_text().upper())
        reviewed = ROOT / "design" / "sakura-reports" / "prototype" / "fonts"
        for font in fonts.glob("*.woff2"):
            self.assertEqual(font.read_bytes(), (reviewed / font.name).read_bytes())

    def lock(self, name):
        text = (PACKAGE / name).read_text()
        entries = re.findall(r"^([a-z0-9-]+)==([^\s;\\]+)[^\n]*\\\n((?:\s+--hash=sha256:[0-9a-f]{64}\s*\\?\n?)+)",
                             text, re.M)
        names = re.findall(r"^([a-z0-9-]+)==", text, re.M)
        self.assertEqual(len(entries), len(names), name)  # every requirement is pinned with hashes
        return {n: v for n, v, _ in entries}

    def test_every_dependency_is_pinned_with_hashes(self):
        prod = self.lock("requirements.lock")
        test = self.lock("requirements-test.lock")
        self.assertLessEqual({"fastapi", "uvicorn", "jinja2", "starlette"}, set(prod))
        self.assertNotIn("httpx", prod)  # test-only packages never reach production
        for name, version in test.items():
            if name in prod:
                self.assertEqual(version, prod[name], name)
        self.assertEqual(set(prod) | set(test), set(self.LICENCES))

    def test_installed_licences_match_the_reviewed_list(self):
        for name, expected in self.LICENCES.items():
            with self.subTest(name):
                meta = importlib.metadata.metadata(name)
                declared = meta.get("License-Expression") or (meta.get("License") or "").strip()
                if declared not in self.LICENCES.values():
                    classifiers = [c.split(" :: ")[-1] for c in meta.get_all("Classifier") or []
                                   if c.startswith("License ::")]
                    declared = next((self.CLASSIFIERS[c] for c in classifiers if c in self.CLASSIFIERS), declared)
                self.assertEqual(declared, expected)

    def test_installed_versions_match_the_lock(self):
        for name, version in {**self.lock("requirements-test.lock"), **self.lock("requirements.lock")}.items():
            with self.subTest(name):
                self.assertEqual(importlib.metadata.version(name), version)


if __name__ == "__main__":
    unittest.main()
