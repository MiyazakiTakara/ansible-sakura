"""Stage 5: local sign-in and server-side sessions (issue #41).

Run with the viewer's virtual environment (argon2-cffi is needed):
    python -m unittest discover -s tests_web -t .
"""
from concurrent.futures import ThreadPoolExecutor
import logging
import os
from pathlib import Path
import random
import re
import sqlite3
import stat as stat_module
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from sakura_reports_web import accounts as acc, auth, config as cfg, sessions as ses
from sakura_reports_web.app import create_app
from tests_web.test_web import GOOD, VALID_CONFIG, Published

PASSWORD = "Correct-Horse-Battery-7"
OTHER = "Another-Long-Passphrase-9"
HOST = "https://testserver"


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Viewer(Published):
    """The real application with the real session manager on a private data directory."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        os.chmod(base, 0o700)
        self.data = base / "data"
        self.data.mkdir(mode=0o700)
        os.chmod(self.data, 0o700)
        with acc.AccountStore.open(self.data, create=True) as store:
            store.add("test", "alice", PASSWORD)
            store.add("test", "bob", PASSWORD)
        self.clock = Clock()
        self.manager = ses.SessionManager(self.data, 30, 12, 2, clock=self.clock)
        self.authenticator = auth.SessionAuthenticator(self.manager)

    def accounts(self):
        return acc.AccountStore.open(self.data)

    def app_client(self, authenticator=None, browser=True, **changes):
        """A client that sends what a browser sends with these forms, unless browser=False."""
        config = self.config(allowed_hosts=("testserver",), data_dir=self.data, **changes)
        app = create_app(config, authenticator or self.authenticator, self.store)
        headers = {"origin": "null", "sec-fetch-site": "same-origin"} if browser else {}
        return TestClient(app, base_url=HOST, follow_redirects=False, headers=headers)

    def csrf(self, client, next_path="/reports"):
        page = client.get("/login", params={"next": next_path})
        self.assertEqual(page.status_code, 200)
        return re.search(r'name="csrf" value="([0-9a-f]{64})"', page.text).group(1)

    def sign_in(self, client, username="alice", password=PASSWORD, next_path="/reports", headers=None):
        token = self.csrf(client, next_path)
        return client.post("/login", data={"username": username, "password": password, "csrf": token,
                                           "next": next_path}, headers=headers or {})

    def signed_in(self, username="alice"):
        client = self.app_client()
        response = self.sign_in(client, username)
        self.assertEqual(response.status_code, 303, response.text)
        self.assertEqual(response.headers["location"], "/reports")
        return client

    def form_token(self, client):
        page = client.get("/reports/" + GOOD)
        self.assertEqual(page.status_code, 200)
        return re.search(r'name="csrf" value="([0-9a-f]{64})"', page.text).group(1)

    def rows(self, sql, *args):
        with self.accounts() as store:
            return store.connection.execute(sql, args).fetchall()

    def events(self):
        return self.rows("SELECT method, account, outcome, client FROM login_events ORDER BY id")

    def on_disk(self):
        return b"".join(p.read_bytes() for p in self.data.iterdir())


def notice(response):
    return parse_qs(urlsplit(response.headers["location"]).query).get("error", [None])[0]


class SignInTests(Viewer):
    def test_deep_link_signs_in_and_returns_to_the_report(self):
        client = self.app_client()
        response = client.get("/reports/" + GOOD)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/login?next=/reports/" + GOOD)
        page = client.get(response.headers["location"])
        self.assertIn("Sign in to open report", page.text)
        self.assertIn(GOOD, page.text)
        response = self.sign_in(client, next_path="/reports/" + GOOD)
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/reports/" + GOOD))
        page = client.get("/reports/" + GOOD)
        self.assertEqual(page.status_code, 200)
        self.assertIn("Signed in as <strong>alice</strong>", page.text)

    def test_the_session_cookie(self):
        client = self.app_client()
        response = self.sign_in(client)
        cookies = response.headers.get_list("set-cookie")
        session = [c for c in cookies if c.startswith(auth.SESSION_COOKIE + "=")]
        self.assertEqual(len(session), 1)
        value, *flags = [part.strip() for part in session[0].split(";")]
        self.assertTrue(ses.valid_token(value.split("=", 1)[1]))
        self.assertEqual(set(flags), {"Path=/", "Secure", "HttpOnly", "SameSite=Lax"})
        self.assertNotIn("Domain", session[0])
        self.assertTrue(any(c.startswith(auth.LOGIN_COOKIE + "=;") and "Max-Age=0" in c for c in cookies))
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_only_a_digest_of_the_session_id_is_stored(self):
        client = self.signed_in()
        token = client.cookies.get(auth.SESSION_COOKIE)
        stored = self.rows("SELECT id_hash FROM sessions")
        self.assertEqual(stored, [(ses.digest(token),)])
        self.assertNotIn(token.encode(), self.on_disk())

    def test_session_ids_are_random_and_new_at_every_sign_in(self):
        tokens = set()
        for _ in range(3):
            client = self.signed_in()
            tokens.add(client.cookies.get(auth.SESSION_COOKIE))
        self.assertEqual(len(tokens), 3)
        with mock.patch.object(ses.secrets, "token_urlsafe", wraps=ses.secrets.token_urlsafe) as made:
            self.signed_in()
        made.assert_called_with(32)

    def test_no_session_fixation(self):
        planted = ses.new_token()
        client = self.app_client()
        client.cookies.set(auth.SESSION_COOKIE, planted)
        response = self.sign_in(client)
        issued = re.search(auth.SESSION_COOKIE + r"=([^;]+)", response.headers["set-cookie"]).group(1)
        self.assertNotEqual(issued, planted)
        self.assertEqual(self.rows("SELECT count(*) FROM sessions WHERE id_hash = ?", ses.digest(planted)),
                         [(0,)])
        attacker = self.app_client()
        attacker.cookies.set(auth.SESSION_COOKIE, planted)
        self.assertEqual(attacker.get("/reports").status_code, 303)

    def test_the_same_answer_for_wrong_password_unknown_and_disabled_accounts(self):
        with self.accounts() as store:
            store.disable("test", "bob")
        answers = []
        for username, password in (("alice", OTHER), ("nobody", PASSWORD), ("bob", PASSWORD),
                                   ("Not A Name!", PASSWORD)):
            client = self.app_client()
            response = self.sign_in(client, username, password)
            page = client.get(response.headers["location"])
            answers.append((response.status_code, response.headers["location"],
                            re.sub(r'name="csrf" value="[0-9a-f]+"', "", page.text).replace(username, "")))
            self.assertNotIn(auth.SESSION_COOKIE, response.headers.get("set-cookie", ""))
        self.assertEqual(len(set(answers)), 1, answers)
        self.assertEqual(notice(response), "invalid")
        self.assertIn("The username or password is incorrect, or the account is disabled.", page.text)

    def test_every_path_checks_one_password_hash(self):
        with self.accounts() as store:
            store.disable("test", "bob")
        for username in ("alice", "nobody", "bob", ""):
            with self.subTest(username), mock.patch.object(acc, "HASHER", mock.Mock(wraps=acc.HASHER)) as hasher:
                self.manager.sign_in(username, OTHER, "192.0.2.1")
                self.assertEqual(hasher.verify.call_count, 1)

    def test_the_post_sign_in_target_is_never_off_site(self):
        for given in ("https://evil.example/", "//evil.example", "/\\evil.example", "/reports/../admin",
                      "javascript:alert(1)", "/reports/" + GOOD + "#x", "/login", ""):
            with self.subTest(given):
                client = self.app_client()
                response = self.sign_in(client, next_path=given)
                self.assertEqual(response.headers["location"], "/reports")

    def test_missing_fields_are_flagged_on_the_form(self):
        client = self.app_client()
        token = self.csrf(client)
        response = client.post("/login", data={"username": "", "password": "", "csrf": token, "next": "/reports"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("Enter your username.", response.text)
        self.assertIn("Enter your password.", response.text)
        self.assertEqual(self.rows("SELECT count(*) FROM login_events"), [(0,)])

    def test_a_signed_in_visitor_skips_the_form(self):
        client = self.signed_in()
        response = client.get("/login", params={"next": "/reports/" + GOOD})
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/reports/" + GOOD))

    def test_the_page_follows_the_approved_design(self):
        page = self.app_client().get("/login")
        for part in ('<main class="login-shell"', 'class="panel login"', '<b>Sakura</b> Reports', "<h1>Sign in</h1>",
                     "Read-only access to reports saved by Sakura Ansible.", 'autocomplete="username"',
                     'type="password" autocomplete="current-password"', "Sign in with local account",
                     "There is no self-registration.", "<code>sakura-reports user add</code>"):
            self.assertIn(part, page.text)
        self.assertNotIn("Keycloak", page.text)  # stage 6
        # Only the two same-origin scripts (theme and enhancements); no inline script.
        self.assertEqual(re.findall(r"<script[^>]*>", page.text),
                         ['<script src="/static/js/theme.js">', '<script src="/static/js/app.js" defer>'])
        for error, title in (("invalid", "Sign-in failed"), ("rate_limited", "Too many sign-in attempts"),
                             ("expired", "Your session has ended"), ("signed_out", "You have signed out"),
                             ("revoked", "Your access has changed"), ("busy", "Sign-in is busy")):
            with self.subTest(error):
                self.assertIn(title, self.app_client().get("/login", params={"error": error}).text)
        self.assertNotIn("<strong>", self.app_client().get("/login", params={"error": "<b>x</b>"}).text)


class CsrfTests(Viewer):
    def test_sign_in_needs_the_form_token_of_this_browser(self):
        client = self.app_client()
        self.csrf(client)
        other = self.app_client()
        foreign = self.csrf(other)
        for token in ("", "0" * 64, foreign):
            with self.subTest(token):
                response = client.post("/login", data={"username": "alice", "password": PASSWORD, "csrf": token,
                                                       "next": "/reports"})
                self.assertEqual((response.status_code, notice(response)), (303, "form"))
                self.assertNotIn(auth.SESSION_COOKIE, response.headers.get("set-cookie", ""))
        fresh = self.app_client()
        response = fresh.post("/login", data={"username": "alice", "password": PASSWORD, "csrf": foreign,
                                              "next": "/reports"})
        self.assertEqual(notice(response), "form")
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])

    def test_cross_site_posts_are_refused(self):
        same = {"sec-fetch-site": "same-origin"}
        for headers in ({}, {"origin": "https://evil.example"}, {"origin": "null"}, {"origin": "http://testserver"},
                        {"origin": "https://testserver.evil.example"}, {"origin": "https://testserver:99999"},
                        {"origin": HOST + ":8443"}, {"origin": HOST + ":443"}, {"origin": HOST + "/"},
                        {"origin": "HTTPS://TESTSERVER"}, {"origin": "https://user@testserver"}, {"origin": ""},
                        {"sec-fetch-site": "cross-site"}, {"sec-fetch-site": "same-site"},
                        {"sec-fetch-site": "none"}, {"sec-fetch-site": ""}, {"origin": "null", "sec-fetch-site": "cross-site"},
                        {"origin": "https://evil.example", **same}, {"origin": HOST + ":8443", **same},
                        {"origin": HOST, "sec-fetch-site": "cross-site"}):
            with self.subTest(headers):
                client = self.app_client(browser=False)
                response = self.sign_in(client, headers=headers)
                self.assertEqual(response.status_code, 403)
                self.assertNotIn(auth.SESSION_COOKIE, response.headers.get("set-cookie", ""))
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])
        # What browsers send: Origin is null under Referrer-Policy: no-referrer.
        for headers in ({"origin": "null", **same}, same, {"origin": HOST, **same}, {"origin": HOST}):
            with self.subTest(headers):
                response = self.sign_in(self.app_client(browser=False), headers=headers)
                self.assertEqual(response.status_code, 303)

    def test_the_exact_origin_includes_the_port(self):
        config = cfg.parse(VALID_CONFIG.replace('"https://testserver"', '"https://testserver:8443"'))
        self.assertEqual(config.public_origin, HOST + ":8443")
        client = self.app_client(browser=False, public_origin=config.public_origin)
        self.assertEqual(self.sign_in(client, headers={"origin": HOST}).status_code, 403)
        client = self.app_client(browser=False, public_origin=config.public_origin)
        self.assertEqual(self.sign_in(client, headers={"origin": HOST + ":8443"}).status_code, 303)

    def test_public_url(self):
        for url, origin in (("https://testserver", HOST), ("https://testserver/", HOST),
                            ("https://testserver:443", HOST), ("https://testserver:8443", HOST + ":8443")):
            with self.subTest(url):
                self.assertEqual(cfg.parse(VALID_CONFIG.replace('"https://testserver"', f'"{url}"')).public_origin,
                                 origin)
        for url in ("http://testserver", "https://other.example", "https://testserver/reports", "https://testserver:0",
                    "https://testserver:65536", "https://testserver:080", "https://TESTSERVER", "testserver",
                    "https://user@testserver", "https://testserver?x", ""):
            with self.subTest(url), self.assertRaises(cfg.ConfigError):
                cfg.parse(VALID_CONFIG.replace('"https://testserver"', f'"{url}"'))
        with self.assertRaises(cfg.ConfigError):
            cfg.parse(VALID_CONFIG.replace('public_url = "https://testserver"\n', ""))

    def test_malformed_form_tokens_never_cause_an_error(self):
        client = self.signed_in()
        for token in ("é" * 64, "\u0000" * 64, "g" * 64, "A" * 64, "0" * 63, "0" * 65, "x" * 5000, " " + "0" * 63):
            with self.subTest(token=token[:8]):
                fresh = self.app_client()
                self.csrf(fresh)
                response = fresh.post("/login", data={"username": "alice", "password": PASSWORD, "csrf": token,
                                                      "next": "/reports"})
                self.assertEqual((response.status_code, notice(response)), (303, "form"))
                response = client.post("/logout", data={"csrf": token})
                self.assertEqual(response.status_code, 403)
        self.assertEqual(client.get("/reports").status_code, 200)
        self.assertFalse(ses.form_token_matches(None, "0" * 64))
        self.assertFalse(ses.form_token_matches(b"0" * 64, "0" * 64))

    def test_only_a_small_plain_form_is_accepted(self):
        client = self.app_client()
        token = self.csrf(client)
        base = {"username": "alice", "password": PASSWORD, "csrf": token, "next": "/reports"}
        bodies = (
            ("application/json", '{"username": "alice"}'),
            ("multipart/form-data; boundary=x", "--x--"),
            ("application/x-www-form-urlencoded", "username=alice&username=bob&password=x&csrf=" + token),
            ("application/x-www-form-urlencoded", "username=alice&extra=1&password=x&csrf=" + token),
            ("application/x-www-form-urlencoded", "a" * (9 * 1024)),
            ("application/x-www-form-urlencoded", "username=%ff&password=x&csrf=" + token),
        )
        for kind, body in bodies:
            with self.subTest(kind=kind, body=body[:40]):
                response = client.post("/login", content=body.encode("latin-1"), headers={"content-type": kind})
                self.assertEqual(response.status_code, 400)
        self.assertEqual(client.post("/login", data=base).status_code, 303)

    def test_sign_out_needs_the_session_form_token(self):
        client = self.signed_in()
        for data, headers in (({}, {}), ({"csrf": "0" * 64}, {}),
                              ({"csrf": self.form_token(client)}, {"origin": "https://evil.example"})):
            with self.subTest(data=data, headers=headers):
                response = client.post("/logout", data=data, headers=headers)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(client.get("/reports").status_code, 200)

    def test_the_form_token_is_bound_to_the_session(self):
        first, second = self.signed_in(), self.signed_in("bob")
        self.assertNotEqual(self.form_token(first), self.form_token(second))
        response = second.post("/logout", data={"csrf": self.form_token(first)})
        self.assertEqual(response.status_code, 403)


class SignOutTests(Viewer):
    def test_sign_out_ends_the_session_on_the_server(self):
        client = self.signed_in()
        token = client.cookies.get(auth.SESSION_COOKIE)
        response = client.post("/logout", data={"csrf": self.form_token(client)})
        self.assertEqual((response.status_code, notice(response)), (303, "signed_out"))
        self.assertIn(auth.SESSION_COOKIE + "=; Max-Age=0; Path=/; Secure; HttpOnly; SameSite=Lax",
                      response.headers["set-cookie"])
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])
        replay = self.app_client()
        replay.cookies.set(auth.SESSION_COOKIE, token)
        self.assertEqual(replay.get("/reports").status_code, 303)
        self.assertIn("You have signed out", client.get(response.headers["location"]).text)

    def test_signing_out_without_a_session_goes_to_sign_in(self):
        response = self.app_client().post("/logout", data={"csrf": "x"})
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers["location"].startswith("/login"))


class LifetimeTests(Viewer):
    def test_defaults_are_30_minutes_idle_and_12_hours_in_all(self):
        config = cfg.parse(VALID_CONFIG)
        self.assertEqual((config.idle_minutes, config.max_hours), (30, 12))

    def test_idle_timeout(self):
        client = self.signed_in()
        self.clock.advance(29 * 60)
        self.assertEqual(client.get("/reports").status_code, 200)  # activity moves last_seen
        self.clock.advance(29 * 60)
        self.assertEqual(client.get("/reports").status_code, 200)
        self.clock.advance(30 * 60 + 1)
        response = client.get("/reports")
        self.assertEqual((response.status_code, notice(response)), (303, "expired"))
        self.assertIn(auth.SESSION_COOKIE + "=; Max-Age=0", response.headers["set-cookie"])
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])
        self.assertIn("Your session has ended", client.get(response.headers["location"]).text)

    def test_absolute_lifetime(self):
        client = self.signed_in()
        for _ in range(12 * 3):
            self.clock.advance(20 * 60)
            response = client.get("/reports")
            if response.status_code != 200:
                break
        self.assertEqual((response.status_code, notice(response)), (303, "expired"))
        created = 1_800_000_000
        self.assertGreaterEqual(self.clock.now, created + 12 * 3600)
        self.assertLess(self.clock.now, created + 12 * 3600 + 20 * 60)

    def test_configured_limits(self):
        manager = ses.SessionManager(self.data, 5, 1, clock=self.clock)
        token = manager.sign_in("alice", PASSWORD, "192.0.2.1").token
        self.clock.advance(5 * 60 + 1)
        self.assertEqual(manager.resume(token, "192.0.2.1"), (None, "expired"))


class RevocationTests(Viewer):
    def check_revoked(self, change):
        client = self.signed_in()
        other = self.signed_in("bob")
        with self.accounts() as store:
            change(store)
        response = client.get("/reports/" + GOOD)
        self.assertEqual((response.status_code, notice(response)), (303, "revoked"))
        self.assertIn("Your access has changed", client.get(response.headers["location"]).text)
        self.assertEqual(client.get("/reports").status_code, 303)
        self.assertEqual(other.get("/reports").status_code, 200)  # other accounts keep their sessions

    def test_password_change(self):
        self.check_revoked(lambda store: store.passwd("test", "alice", OTHER))

    def test_disable(self):
        self.check_revoked(lambda store: store.disable("test", "alice"))

    def test_disable_then_enable_does_not_revive_the_session(self):
        self.check_revoked(lambda store: (store.disable("test", "alice"), store.enable("test", "alice")))

    def test_delete(self):
        self.check_revoked(lambda store: store.delete("test", "alice"))

    def test_delete_and_recreate_with_the_same_name_and_password(self):
        self.check_revoked(lambda store: (store.delete("test", "alice"), store.add("test", "alice", PASSWORD)))

    def test_a_change_during_sign_in_creates_no_session(self):
        real = acc.AccountStore.verify

        def verify_then_disable(store, username, password):
            verified = real(store, username, password)
            with self.accounts() as other:
                other.disable("test", "alice")
            return verified

        with mock.patch.object(acc.AccountStore, "verify", verify_then_disable):
            result = self.manager.sign_in("alice", PASSWORD, "192.0.2.1")
        self.assertEqual(result, ses.SignIn("failed"))
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])


class ThrottleTests(Viewer):
    def test_five_failures_pause_the_account_for_five_minutes(self):
        for _ in range(5):
            self.assertEqual(self.manager.sign_in("alice", OTHER, "192.0.2.1").outcome, "failed")
        with mock.patch.object(acc, "HASHER", mock.Mock(wraps=acc.HASHER)) as hasher:
            for client in ("192.0.2.1", "198.51.100.7"):
                self.assertEqual(self.manager.sign_in("alice", PASSWORD, client).outcome, "rate_limited")
            hasher.verify.assert_not_called()  # no hashing while paused
        self.assertEqual(self.manager.sign_in("bob", PASSWORD, "198.51.100.7").outcome, "signed_in")
        self.clock.advance(5 * 60)
        self.assertEqual(self.manager.sign_in("alice", PASSWORD, "192.0.2.1").outcome, "signed_in")

    def test_unknown_names_are_throttled_the_same_way(self):
        for _ in range(5):
            self.manager.sign_in("nobody", OTHER, "192.0.2.1")
        self.assertEqual(self.manager.sign_in("nobody", OTHER, "192.0.2.1").outcome, "rate_limited")

    def test_failures_outside_the_window_do_not_add_up(self):
        for _ in range(4):
            self.manager.sign_in("alice", OTHER, "192.0.2.1")
        self.clock.advance(15 * 60)
        for _ in range(4):
            self.assertEqual(self.manager.sign_in("alice", OTHER, "192.0.2.1").outcome, "failed")
        self.assertEqual(self.manager.sign_in("alice", PASSWORD, "192.0.2.1").outcome, "signed_in")

    def test_one_address_trying_many_names_is_paused(self):
        with mock.patch.object(ses, "ACCOUNT_LIMIT", 1000):
            for i in range(20):
                self.manager.sign_in(f"guess{i}", OTHER, "203.0.113.9")
        self.assertEqual(self.manager.sign_in("alice", PASSWORD, "203.0.113.9").outcome, "rate_limited")
        self.assertEqual(self.manager.sign_in("alice", PASSWORD, "192.0.2.1").outcome, "signed_in")
        self.clock.advance(15 * 60)
        self.assertEqual(self.manager.sign_in("alice", PASSWORD, "203.0.113.9").outcome, "signed_in")

    def test_the_browser_sees_the_pause(self):
        for _ in range(5):
            self.sign_in(self.app_client(), "alice", OTHER)
        client = self.app_client()
        response = self.sign_in(client)
        self.assertEqual(notice(response), "rate_limited")
        self.assertIn("Too many sign-in attempts", client.get(response.headers["location"]).text)

    def test_attempted_names_are_not_stored(self):
        self.manager.sign_in("secret-looking-name", OTHER, "192.0.2.1")
        self.manager.sign_in("alice", "Hunter2-but-longer", "192.0.2.1")
        disk = self.on_disk()
        for text in (b"secret-looking-name", b"Hunter2-but-longer", OTHER.encode()):
            self.assertNotIn(text, disk)


class HashLimitTests(Viewer):
    def test_argon2id_runs_are_limited(self):
        manager = ses.SessionManager(self.data, max_concurrent_hashes=2, clock=self.clock)
        running, peak, lock = 0, 0, threading.Lock()
        real = acc.HASHER

        class Counting:
            def verify(self, stored, password):
                nonlocal running, peak
                with lock:
                    running += 1
                    peak = max(peak, running)
                try:
                    return real.verify(stored, password)
                finally:
                    with lock:
                        running -= 1

            def __getattr__(self, name):
                return getattr(real, name)

        with mock.patch.object(acc, "HASHER", Counting()), ThreadPoolExecutor(6) as pool:
            outcomes = list(pool.map(lambda i: manager.sign_in("alice" if i % 2 else "bob", PASSWORD,
                                                               f"192.0.2.{i}").outcome, range(6)))
        self.assertEqual(outcomes, ["signed_in"] * 6)
        self.assertLessEqual(peak, 2)

    def test_busy_when_no_slot_frees_in_time(self):
        manager = ses.SessionManager(self.data, max_concurrent_hashes=1, clock=self.clock)
        manager.hashing.acquire()
        self.addCleanup(manager.hashing.release)
        with mock.patch.object(ses, "HASH_WAIT", 0.05), \
                mock.patch.object(acc, "HASHER", mock.Mock(wraps=acc.HASHER)) as hasher:
            self.assertEqual(manager.sign_in("alice", PASSWORD, "192.0.2.1").outcome, "busy")
            hasher.verify.assert_not_called()
        client = self.app_client(auth.SessionAuthenticator(manager))
        with mock.patch.object(ses, "HASH_WAIT", 0.05):
            self.assertEqual(notice(self.sign_in(client)), "busy")


class SignInLogTests(Viewer):
    def test_the_log_records_outcomes_without_secrets(self):
        client = self.signed_in()
        self.sign_in(self.app_client(), "alice", OTHER)
        self.sign_in(self.app_client(), "nobody", OTHER)
        client.post("/logout", data={"csrf": self.form_token(client)})
        # The test client's peer is not an IP address, so it is logged as "unknown".
        self.assertTrue(all(client == "unknown" for *_, client in self.events()))
        outcomes = [(account, outcome) for _, account, outcome, _ in self.events()]
        self.assertEqual(outcomes, [("alice", "signed_in"), ("alice", "failed"), ("(unknown account)", "failed"),
                                    ("alice", "signed_out")])
        disk = self.on_disk()
        for secret in (PASSWORD, OTHER, "nobody"):
            self.assertNotIn(secret.encode(), disk)

    def test_expiry_and_revocation_are_logged(self):
        client = self.signed_in()
        self.clock.advance(31 * 60)
        client.get("/reports")
        client = self.signed_in()
        with self.accounts() as store:
            store.disable("test", "alice")
        client.get("/reports")
        self.assertEqual([o for _, _, o, _ in self.events()], ["signed_in", "expired", "signed_in", "revoked"])

    def test_old_entries_are_removed(self):
        with self.accounts() as store, store.transaction() as c:
            c.execute("INSERT INTO login_events (at, method, account, outcome, client) VALUES "
                      "('2000-01-01T00:00:00+00:00', 'local', 'alice', 'failed', '192.0.2.1')")
        self.signed_in()
        self.assertNotIn("2000-01-01T00:00:00+00:00", [r[0] for r in self.rows("SELECT at FROM login_events")])


class FailClosedTests(Viewer):
    def broken(self, how):
        client = self.signed_in()
        how()
        return client

    def check(self, client):
        for response in (client.get("/reports"), client.get("/reports/" + GOOD), client.get("/login"),
                         self.sign_in_raw(client)):
            self.assertEqual(response.status_code, 503)
            self.assertIn("Sign-in unavailable", response.text)
            self.assertNotIn("550c618a9261</h1>", response.text)
            self.assertEqual(response.headers["cache-control"], "no-store")

    def sign_in_raw(self, client):
        cookie = ses.new_token()
        client.cookies.set(auth.LOGIN_COOKIE, cookie)
        return client.post("/login", data={"username": "alice", "password": PASSWORD,
                                           "csrf": ses.form_token(cookie, b"login form"), "next": "/reports"})

    def test_unsafe_data_directory(self):
        self.check(self.broken(lambda: os.chmod(self.data, 0o755)))
        os.chmod(self.data, 0o700)

    def test_missing_database(self):
        def remove():
            for path in self.data.iterdir():
                path.unlink()
        self.check(self.broken(remove))

    def test_corrupt_database(self):
        def corrupt():
            path = self.data / acc.DB_NAME
            for extra in acc.AUXILIARY:
                (self.data / (acc.DB_NAME + extra)).unlink(missing_ok=True)
            path.write_bytes(b"not a database" * 100)
        self.check(self.broken(corrupt))

    def test_sqlite_errors(self):
        client = self.signed_in()
        with mock.patch.object(acc.AccountStore, "open", side_effect=sqlite3.OperationalError("locked")):
            self.check(client)

    def test_unexpected_authenticator_errors_are_a_sign_out_not_an_open_door(self):
        client = self.signed_in()
        with mock.patch.object(self.manager, "resume", side_effect=RuntimeError("bug")):
            self.assertEqual(client.get("/reports/" + GOOD).status_code, 303)


# CI runs the storage churn for longer (SAKURA_STORAGE_CHURN_SECONDS): before the fix about one open in
# 6,000 was refused here, with -wal or -shm caught by lstat while SQLite deleted it.
CHURN_SECONDS = float(os.environ.get("SAKURA_STORAGE_CHURN_SECONDS", "3"))


class AuxiliaryFileRaceTests(Viewer):
    """SQLite deletes -wal and -shm when the last connection closes; a check in that moment sees no link."""

    def stat_with(self, suffix, nlink, again=None):
        real = os.lstat

        def lstat(path, *args, **kwargs):
            info = real(path, *args, **kwargs)
            if str(path).endswith(acc.DB_NAME + suffix):
                calls.append(path)
                links = nlink if len(calls) == 1 or again is None else again
                fields = list(info)
                fields[stat_module.ST_NLINK] = links
                return os.stat_result(fields)
            return info
        calls = []
        return mock.patch.object(acc.os, "lstat", side_effect=lstat), calls

    def test_a_file_being_deleted_counts_as_absent(self):
        with acc.AccountStore.open(self.data):  # -wal and -shm exist while a connection is open
            for suffix in ("-wal", "-shm"):
                for again in (0, None):
                    with self.subTest(suffix=suffix, again=again):
                        patch, calls = self.stat_with(suffix, 0, again)
                        with patch:
                            acc.check_files(self.data)
                        self.assertEqual(len(calls), 2)

    def test_a_link_count_other_than_one_is_still_refused(self):
        with acc.AccountStore.open(self.data):
            for suffix, nlink, again in (("-shm", 2, None), ("-wal", 0, 2), ("", 0, None), ("", 2, None)):
                with self.subTest(suffix=suffix, nlink=nlink, again=again):
                    patch, _ = self.stat_with(suffix, nlink, again)
                    with patch, self.assertRaises(acc.UnsafeStorage):
                        acc.check_files(self.data)

    def test_sessions_survive_connections_closing_and_opening(self):
        """The real race: short pauses let the last connection close, so SQLite deletes -wal and -shm."""
        stop = time.monotonic() + CHURN_SECONDS
        refused, calls = [], [0]

        def work():
            while time.monotonic() < stop:
                time.sleep(random.random() * 0.002)
                try:
                    self.manager.resume("A" * 43, "client")
                    calls[0] += 1
                except ses.Unavailable as error:
                    refused.append(str(error))

        threads = [threading.Thread(target=work) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertGreater(calls[0], 0)
        self.assertEqual(refused, [], f"{len(refused)} of {calls[0] + len(refused)} opens refused")


class UnavailableDiagnosticsTests(Viewer):
    """A 503 names the part that refused (account database, report index, report store) and the step,
    never a path, a statement, a token or an account name."""

    def logged(self, client, path="/reports"):
        with self.assertLogs("sakura.reports.web", "ERROR") as logs:
            self.assertEqual(client.get(path).status_code, 503)
        return "\n".join(logs.output)

    def test_account_database_steps(self):
        client = self.signed_in()
        token = client.cookies.get(auth.SESSION_COOKIE)
        secret = str(self.data)
        error = sqlite3.OperationalError(f"unable to open database file {secret}")
        with mock.patch.object(acc.sqlite3, "connect", side_effect=error):
            text = self.logged(client)
        self.assertIn("account database: connect: OperationalError", text)
        os.chmod(self.data, 0o755)
        try:
            text += self.logged(client)
        finally:
            os.chmod(self.data, 0o700)
        self.assertIn("account database: data directory: UnsafeStorage (data_dir must have mode 0700)", text)
        with mock.patch.object(ses.SessionManager, "_resume", side_effect=sqlite3.OperationalError("SELECT secret")):
            text += self.logged(client)
        self.assertIn("account database: query: OperationalError", text)
        for private in (secret, token, "alice", "SELECT"):
            self.assertNotIn(private, text)

    def test_a_busy_read_is_not_reported_as_an_unsupported_schema(self):
        with acc.AccountStore.open(self.data) as store:
            busy = mock.Mock(wraps=store.connection)
            busy.execute.side_effect = sqlite3.OperationalError("database is locked")
            store.connection = busy
            with self.assertRaises(sqlite3.OperationalError):
                store._version()
            store.connection = busy._mock_wraps
        stage, reason = acc.storage_error(acc._tagged(sqlite3.OperationalError("database is locked"), "schema"))
        self.assertEqual((stage, reason), ("schema", "OperationalError"))

    def test_a_missing_meta_table_is_still_an_unknown_layout(self):
        with acc.AccountStore.open(self.data) as store, store.transaction() as c:
            c.execute("DROP TABLE meta")
        with self.assertRaisesRegex(acc.UnsafeStorage, "unknown layout"):
            acc.AccountStore.open(self.data)

    def test_opening_never_changes_the_process_umask(self):
        with mock.patch.object(acc.os, "umask", side_effect=AssertionError("umask changed")):
            acc.AccountStore.open(self.data).close()
            self.signed_in().get("/reports")

    def test_report_index_and_store(self):
        client = self.signed_in()
        os.chmod(self.dir, 0o755)
        try:
            index = self.logged(client)
            store = self.logged(client, "/reports/" + GOOD)
        finally:
            os.chmod(self.dir, 0o750)
        self.assertIn("report index: publication directory refused", index)
        self.assertIn("report store: publication directory refused", store)
        self.assertNotIn("account database", index + store)


class Recorded(logging.Handler):
    """Every log record of the viewer, so a failed concurrency run says which part refused."""

    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(f"{record.levelname} {record.getMessage()}")


# CI runs this test again with SAKURA_CONCURRENCY_ROUNDS set: an intermittent refusal has to show up
# there with its logged cause, not pass on a rerun.
ROUNDS = max(1, int(os.environ.get("SAKURA_CONCURRENCY_ROUNDS", "1")))


class ConcurrencyTests(Viewer):
    def setUp(self):
        super().setUp()
        self.log = Recorded()
        logger = logging.getLogger("sakura.reports.web")
        logger.addHandler(self.log)
        self.addCleanup(logger.removeHandler, self.log)

    def test_concurrent_sign_ins_and_requests(self):
        for round_no in range(ROUNDS):
            if round_no:
                self.tearDown_round()
            self.one_round(round_no)

    def tearDown_round(self):
        with self.accounts() as store, store.transaction() as c:
            c.execute("DELETE FROM sessions")
            c.execute("DELETE FROM login_throttle")
            c.execute("DELETE FROM login_attempts")

    def one_round(self, round_no):
        def one(i):
            client = self.signed_in("alice" if i % 2 else "bob")
            return client.cookies.get(auth.SESSION_COOKIE), [client.get("/reports").status_code for _ in range(3)]

        with ThreadPoolExecutor(6) as pool:
            results = list(pool.map(one, range(6)))
        logged = [line for line in self.log.lines if "Unavailable" in line]
        self.assertEqual(len({token for token, _ in results}), 6)
        self.assertTrue(all(codes == [200, 200, 200] for _, codes in results),
                        f"round {round_no + 1} of {ROUNDS}: {results}; logged: {logged or 'nothing'}")
        self.assertEqual(logged, [])
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(6,)])

    def test_requests_racing_a_password_change(self):
        clients = [self.signed_in() for _ in range(4)]
        start = threading.Barrier(5)

        def browse(client):
            start.wait()
            return [client.get("/reports").status_code for _ in range(5)]

        def change():
            start.wait()
            with self.accounts() as store:
                store.passwd("test", "alice", OTHER)

        with ThreadPoolExecutor(5) as pool:
            futures = [pool.submit(browse, c) for c in clients] + [pool.submit(change)]
            results = [f.result() for f in futures[:4]]
        for codes in results:
            # Once refused, never served again.
            self.assertEqual(codes, sorted(codes), codes)
        for client in clients:
            self.assertEqual(client.get("/reports").status_code, 303)


class GatedHasher:
    """Wraps the real hasher; every verify waits at a gate, so tests decide when hashing ends."""

    def __init__(self):
        self.real = acc.HASHER
        self.gate = threading.Event()
        self.started = threading.Semaphore(0)
        self.calls = 0
        self.lock = threading.Lock()

    def verify(self, stored, password):
        with self.lock:
            self.calls += 1
        self.started.release()
        if not self.gate.wait(30):
            raise AssertionError("gate never opened")
        return self.real.verify(stored, password)

    def wait_started(self, n):
        for _ in range(n):
            if not self.started.acquire(timeout=30):
                raise AssertionError("verification did not start")

    def __getattr__(self, name):
        return getattr(self.real, name)


class ParallelThrottleTests(Viewer):
    """Review of PR #50, points 1 and 2."""

    def manager_with(self, hashes=8):
        return ses.SessionManager(self.data, 30, 12, hashes, clock=self.clock)

    def account_key(self, name="alice"):
        return ses.SessionManager._keys(name, "192.0.2.1")[0][0]

    def throttle(self, key):
        return self.rows("SELECT failures, window_start, locked_until FROM login_throttle WHERE key = ?", key)

    def test_parallel_attempts_cannot_exceed_the_limit(self):
        manager, hasher = self.manager_with(), GatedHasher()
        with mock.patch.object(acc, "HASHER", hasher), ThreadPoolExecutor(10) as pool:
            futures = [pool.submit(manager.sign_in, "alice", OTHER, f"192.0.2.{i}") for i in range(10)]
            hasher.wait_started(ses.ACCOUNT_LIMIT)
            for _ in range(3000):  # the other five are refused without waiting for the gate
                if sum(f.done() for f in futures) == 10 - ses.ACCOUNT_LIMIT:
                    break
                threading.Event().wait(0.01)
            refused = [f.result(timeout=30).outcome for f in futures if f.done()]
            hasher.gate.set()
            outcomes = sorted(f.result(timeout=30).outcome for f in futures)
        self.assertEqual(sorted(refused), ["rate_limited"] * 5)
        self.assertEqual(hasher.calls, ses.ACCOUNT_LIMIT)
        self.assertEqual(outcomes, ["failed"] * 5 + ["rate_limited"] * 5)
        self.assertEqual(self.rows("SELECT count(*) FROM login_attempts"), [(0,)])
        (failures, _, locked_until), = self.throttle(self.account_key())
        self.assertEqual((failures, locked_until), (0, int(self.clock.now) + ses.ACCOUNT_PAUSE))
        self.assertEqual(manager.sign_in("alice", PASSWORD, "198.51.100.1").outcome, "rate_limited")

    def test_the_pause_is_checked_again_after_waiting_for_argon2id(self):
        manager = self.manager_with(hashes=1)
        manager.hashing.acquire()  # someone else is hashing
        with ThreadPoolExecutor(1) as pool, mock.patch.object(acc, "HASHER", mock.Mock(wraps=acc.HASHER)) as hasher:
            future = pool.submit(manager.sign_in, "alice", PASSWORD, "192.0.2.1")
            for _ in range(300):  # until the attempt holds its reservation
                if self.rows("SELECT count(*) FROM login_attempts") == [(2,)]:
                    break
                threading.Event().wait(0.01)
            with self.accounts() as store, store.transaction() as c:
                c.execute("INSERT INTO login_throttle VALUES (?, 0, ?, ?)",
                          (self.account_key(), int(self.clock.now), int(self.clock.now) + 300))
            manager.hashing.release()
            self.assertEqual(future.result(timeout=30).outcome, "rate_limited")
            hasher.verify.assert_not_called()
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])
        self.assertEqual(self.rows("SELECT count(*) FROM login_attempts"), [(0,)])

    def test_a_pause_set_during_hashing_stops_a_correct_password(self):
        manager, hasher = self.manager_with(), GatedHasher()
        with mock.patch.object(acc, "HASHER", hasher), ThreadPoolExecutor(1) as pool:
            future = pool.submit(manager.sign_in, "alice", PASSWORD, "192.0.2.1")
            hasher.wait_started(1)
            until = int(self.clock.now) + 300
            with self.accounts() as store, store.transaction() as c:
                c.execute("INSERT INTO login_throttle VALUES (?, 0, ?, ?)", (self.account_key(), 0, until))
            hasher.gate.set()
            self.assertEqual(future.result(timeout=30).outcome, "rate_limited")
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])
        self.assertEqual(self.throttle(self.account_key())[0][2], until)  # the pause is untouched

    def test_no_attempt_shortens_or_removes_a_pause(self):
        key, now = self.account_key(), int(self.clock.now)
        far = now + 3600
        with self.accounts() as store, store.transaction() as c:
            c.execute("INSERT INTO login_throttle VALUES (?, 4, ?, ?)", (key, now, far))
        with self.accounts() as store, store.transaction():
            ses.SessionManager._failure(store, key, now, 5, 900, 300)  # would pause until now + 300
        self.assertEqual(self.throttle(key)[0][2], far)
        with self.accounts() as store, store.transaction():
            ses.SessionManager._failure(store, key, now + 2000, 5, 900, 300)  # outside the window
        self.assertEqual(self.throttle(key)[0][2], far)

    def test_a_success_does_not_clear_another_keys_pause(self):
        for i in range(5):
            self.manager.sign_in("alice", OTHER, "192.0.2.1")
        self.assertEqual(self.manager.sign_in("bob", PASSWORD, "198.51.100.1").outcome, "signed_in")
        self.assertEqual(self.manager.sign_in("alice", PASSWORD, "198.51.100.1").outcome, "rate_limited")

    def test_a_crash_during_hashing_releases_the_reservation(self):
        with mock.patch.object(acc.AccountStore, "verify", side_effect=RuntimeError("worker died")):
            with self.assertRaises(RuntimeError):
                self.manager.sign_in("alice", PASSWORD, "192.0.2.1")
        self.assertEqual(self.rows("SELECT count(*) FROM login_attempts"), [(0,)])

    def test_a_reservation_left_behind_expires(self):
        key = self.account_key()
        with self.accounts() as store, store.transaction() as c:
            c.executemany("INSERT INTO login_attempts (key, expires_at) VALUES (?, ?)",
                          [(key, int(self.clock.now) + ses.RESERVATION)] * ses.ACCOUNT_LIMIT)
        self.assertEqual(self.manager.sign_in("alice", PASSWORD, "192.0.2.1").outcome, "rate_limited")
        self.clock.advance(ses.RESERVATION)
        self.assertEqual(self.manager.sign_in("alice", PASSWORD, "192.0.2.1").outcome, "signed_in")

    def test_busy_releases_the_reservation(self):
        manager = self.manager_with(hashes=1)
        manager.hashing.acquire()
        self.addCleanup(manager.hashing.release)
        with mock.patch.object(ses, "HASH_WAIT", 0.01):
            for _ in range(ses.ACCOUNT_LIMIT + 2):
                self.assertEqual(manager.sign_in("alice", PASSWORD, "192.0.2.1").outcome, "busy")
        self.assertEqual(self.rows("SELECT count(*) FROM login_attempts"), [(0,)])


class CleanupTests(Viewer):
    """Review of PR #50, point 6."""

    def fill(self, n):
        now = int(self.clock.now)
        with self.accounts() as store, store.transaction() as c:
            c.executemany("INSERT INTO sessions VALUES (?, 'local', 1, 'alice', 0, ?, ?, ?)",
                          [(f"{i:064x}", now - 99999, now - 99999, now - 1) for i in range(n)])
            c.executemany("INSERT INTO login_events (at, method, account, outcome, client) VALUES "
                          "('2001-01-01T00:00:00+00:00', 'local', 'alice', 'failed', '192.0.2.1')", [()] * n)
            c.executemany("INSERT INTO login_attempts (key, expires_at) VALUES (?, ?)", [("a" * 64, now)] * n)
            c.executemany("INSERT INTO login_throttle VALUES (?, 1, 0, 0)", [(f"{i:064x}",) for i in range(n)])

    def counts(self):
        return [self.rows(f"SELECT count(*) FROM {t}")[0][0]
                for t in ("sessions", "login_events", "login_attempts", "login_throttle")]

    def test_cleanup_is_bounded_and_regular(self):
        self.fill(1200)
        with self.accounts() as store:
            self.assertTrue(self.manager.maintain(store, force=True))
        self.assertEqual(self.counts(), [700] * 4)
        with self.accounts() as store:
            self.assertFalse(self.manager.maintain(store))  # not again within MAINTAIN_EVERY
            self.clock.advance(ses.MAINTAIN_EVERY)
            self.assertTrue(self.manager.maintain(store))
            self.clock.advance(ses.MAINTAIN_EVERY)
            self.assertTrue(self.manager.maintain(store))
        self.assertEqual(self.counts(), [0] * 4)

    def test_any_request_cleans_up_not_only_a_sign_in(self):
        client = self.signed_in()
        self.fill(10)
        self.clock.advance(ses.MAINTAIN_EVERY)
        self.assertEqual(client.get("/reports").status_code, 200)
        self.assertEqual(self.counts()[0], 1)  # only the live session is left
        self.assertEqual(self.counts()[1:], [1, 0, 0])  # the sign-in event is recent

    def test_live_rows_are_kept(self):
        client = self.signed_in()
        for i in range(3):
            self.manager.sign_in("bob", OTHER, "192.0.2.1")
        with self.accounts() as store:
            self.manager.maintain(store, force=True)
        self.assertEqual(self.counts()[0], 1)
        self.assertGreaterEqual(self.counts()[3], 1)
        self.assertEqual(client.get("/reports").status_code, 200)

    def test_cleanup_runs_in_the_background_without_traffic(self):
        self.fill(5)
        stop = threading.Event()
        thread = threading.Thread(target=self.manager.maintenance_loop, args=(stop, 0.01))
        thread.start()
        try:
            for _ in range(500):
                if self.counts() == [0, 0, 0, 0]:
                    break
                threading.Event().wait(0.01)
        finally:
            stop.set()
            thread.join(5)
        self.assertEqual(self.counts(), [0, 0, 0, 0])

    def test_the_application_runs_the_background_cleanup(self):
        with mock.patch.object(ses, "MAINTAIN_EVERY", 0.01), \
                mock.patch.object(ses.SessionManager, "maintenance_loop", autospec=True) as loop:
            with self.app_client():
                pass
        loop.assert_called_once()


class PreviousSessionTests(Viewer):
    """Review of PR #50, point 7. A signed-in browser posts the form again (e.g. from an open tab)."""

    def sign_in(self, client, username="alice", password=PASSWORD, next_path="/reports", headers=None):
        cookie = ses.new_token()
        client.cookies.set(auth.LOGIN_COOKIE, cookie)
        return client.post("/login", data={"username": username, "password": password, "next": next_path,
                                           "csrf": ses.form_token(cookie, b"login form")})

    def test_signing_in_again_ends_the_session_this_browser_presented(self):
        client = self.signed_in()
        first = client.cookies.get(auth.SESSION_COOKIE)
        self.assertEqual(self.sign_in(client).status_code, 303)
        second = client.cookies.get(auth.SESSION_COOKIE)
        self.assertNotEqual(first, second)
        self.assertEqual(self.rows("SELECT id_hash FROM sessions"), [(ses.digest(second),)])
        replay = self.app_client()
        replay.cookies.set(auth.SESSION_COOKIE, first)
        self.assertEqual(replay.get("/reports").status_code, 303)
        self.assertEqual(client.get("/reports").status_code, 200)

    def test_also_when_another_account_signs_in(self):
        client = self.signed_in("alice")
        self.assertEqual(self.sign_in(client, "bob").status_code, 303)
        self.assertEqual([r[0] for r in self.rows("SELECT subject FROM sessions")], ["bob"])

    def test_a_failed_sign_in_keeps_the_current_session(self):
        client = self.signed_in()
        self.sign_in(client, "alice", OTHER)
        self.assertEqual(client.get("/reports").status_code, 200)

    def test_other_browsers_keep_their_sessions(self):
        first, second = self.signed_in(), self.signed_in()
        self.sign_in(first)
        self.assertEqual(second.get("/reports").status_code, 200)


class BoundaryTests(Viewer):
    """Review of PR #50, point 8: one rule, now >= limit means ended, for requests and cleanup alike."""

    def session_at(self, created):
        self.clock.now = created
        return self.manager.sign_in("alice", PASSWORD, "192.0.2.1").token

    def test_idle_limit_boundary(self):
        start = 1_800_000_000
        token = self.session_at(start)
        self.clock.now = start + 30 * 60 - 1
        self.assertIsNotNone(self.manager.resume(token, "x")[0])  # also records activity
        token = self.session_at(start + 10_000)
        self.clock.now = start + 10_000 + 30 * 60
        self.assertEqual(self.manager.resume(token, "x"), (None, "expired"))

    def test_absolute_limit_boundary(self):
        start = 1_800_000_000
        token = self.session_at(start)
        for at in range(start + 25 * 60, start + 12 * 3600, 25 * 60):
            self.clock.now = at
            self.assertIsNotNone(self.manager.resume(token, "x")[0])
        self.clock.now = start + 12 * 3600 - 1
        self.assertIsNotNone(self.manager.resume(token, "x")[0])
        self.clock.now = start + 12 * 3600
        self.assertEqual(self.manager.resume(token, "x"), (None, "expired"))

    def test_cleanup_and_requests_agree(self):
        idle = self.manager.idle
        connection = sqlite3.connect(":memory:")
        for last_seen, expires_at, now in ((0, 10**6, idle - 1), (0, 10**6, idle), (0, 10**6, idle + 1),
                                           (0, 100, 99), (0, 100, 100), (0, 100, 101), (50, 100, 100)):
            with self.subTest(last_seen=last_seen, expires_at=expires_at, now=now):
                in_sql = connection.execute(
                    "SELECT " + ses.ENDED_SQL.replace("expires_at", "?").replace("last_seen", "?"),
                    (expires_at, now, last_seen, idle, now)).fetchone()[0]
                self.assertEqual(bool(in_sql), self.manager.ended(last_seen, expires_at, now))

    def test_the_lifetime_starts_at_sign_in(self):
        start = 1_800_000_000
        self.session_at(start)
        (created, last_seen, expires_at), = self.rows("SELECT created_at, last_seen, expires_at FROM sessions")
        self.assertEqual((created, last_seen, expires_at), (start, start, start + 12 * 3600))


def old_database(data, version):
    """An account database of an earlier ``version``, created as that version did."""
    with mock.patch.object(acc, "SCHEMA_VERSION", version), \
            mock.patch.object(acc, "EXPECTED_OBJECTS", acc.EXPECTED[version]):
        with acc.AccountStore.open(data, create=True) as store:
            store.add("test", "alice", PASSWORD)
            if version >= 2:
                with store.transaction() as c:
                    c.execute("INSERT INTO login_events (at, method, account, outcome, client) "
                              "VALUES ('2026-12-01T00:00:00+00:00', 'local', 'alice', 'failed', '192.0.2.1')")


class MigrationTests(unittest.TestCase):
    def data_dir(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data = Path(tmp.name) / "data"
        data.mkdir(mode=0o700)
        os.chmod(Path(tmp.name), 0o700)
        os.chmod(data, 0o700)
        return data

    def test_older_databases_are_upgraded_step_by_step(self):
        for version in (1, 2):
            with self.subTest(version=version):
                data = self.data_dir()
                old_database(data, version)
                with self.assertRaises(acc.UnsafeStorage):  # read-only commands do not migrate
                    acc.AccountStore.open(data, read_only=True)
                with acc.AccountStore.open(data) as store:
                    self.assertEqual(store._version(), str(acc.SCHEMA_VERSION))
                    self.assertEqual(store._objects(), acc.EXPECTED_OBJECTS)
                    self.assertIsNotNone(store.account("alice"))
                    events = store.connection.execute("SELECT account, outcome FROM login_events").fetchall()
                    self.assertEqual(events, [("alice", "failed")] if version == 2 else [])
                manager = ses.SessionManager(data)
                self.assertEqual(manager.sign_in("alice", PASSWORD, "192.0.2.1").outcome, "signed_in")

    def test_a_new_database_equals_an_upgraded_one(self):
        self.assertEqual(acc.EXPECTED[3], acc.EXPECTED_OBJECTS)
        self.assertIn(("table", "oidc_sessions"), acc.EXPECTED_OBJECTS)
        self.assertNotIn(("table", "login_events_v2"), acc.EXPECTED_OBJECTS)
        self.assertNotIn(("table", "oidc_sessions"), acc.EXPECTED[2])

    def test_a_version_that_does_not_match_its_structure_is_refused(self):
        data = self.data_dir()
        old_database(data, 2)
        connection = sqlite3.connect(data / acc.DB_NAME)
        connection.execute("UPDATE meta SET value = '1'")
        connection.commit()
        connection.close()
        with self.assertRaises(acc.UnsafeStorage):
            acc.AccountStore.open(data)

    def test_a_changed_session_table_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir(mode=0o700)
            os.chmod(Path(tmp), 0o700)
            os.chmod(data, 0o700)
            acc.AccountStore.open(data, create=True).close()
            connection = sqlite3.connect(data / acc.DB_NAME)
            connection.execute("DROP INDEX sessions_user")
            connection.commit()
            connection.close()
            with self.assertRaises(ses.Unavailable):
                ses.SessionManager(data).check()


class ProxyTests(unittest.TestCase):
    def request(self, peer, *forwarded):
        request = mock.Mock()
        request.client = mock.Mock(host=peer) if peer else None
        request.headers.getlist.return_value = list(forwarded)
        return request

    def test_forwarded_for_is_believed_only_from_trusted_proxies(self):
        trusted = frozenset(("127.0.0.1", "10.0.0.2"))
        cases = (
            (("198.51.100.7", "203.0.113.1"), "198.51.100.7"),          # peer not trusted: header ignored
            (("127.0.0.1",), "127.0.0.1"),                              # trusted, no header
            (("127.0.0.1", "203.0.113.1"), "203.0.113.1"),
            (("127.0.0.1", "6.6.6.6, 203.0.113.1"), "203.0.113.1"),     # spoofed left part ignored
            (("127.0.0.1", "203.0.113.1, 10.0.0.2"), "203.0.113.1"),    # skip trusted hops from the right
            (("127.0.0.1", "6.6.6.6", "203.0.113.1"), "203.0.113.1"),   # several headers: same order
            (("127.0.0.1", "not-an-ip"), "127.0.0.1"),                  # malformed: the peer
            (("127.0.0.1", "203.0.113.1, "), "127.0.0.1"),
            (("127.0.0.1", "10.0.0.2"), "127.0.0.1"),                   # only proxies: the peer
            (("127.0.0.1", ",".join(["203.0.113.1"] * 40)), "127.0.0.1"),
            ((None,), "unknown"),
            (("::ffff:127.0.0.1", "203.0.113.1"), "203.0.113.1"),       # IPv4-mapped peer
            (("127.0.0.1", "::ffff:203.0.113.1"), "203.0.113.1"),
        )
        for args, expected in cases:
            with self.subTest(args):
                self.assertEqual(auth.client_address(self.request(*args), trusted), expected)

    def test_proxy_configuration(self):
        base = cfg.parse(VALID_CONFIG)
        self.assertEqual(base.trusted_proxies, ())
        c = cfg.parse(VALID_CONFIG + '\n[proxy]\ntrusted = ["127.0.0.1", "::1"]\n')
        self.assertEqual(c.trusted_proxies, ("127.0.0.1", "::1"))
        for bad in ('["10.0.0.0/8"]', '["proxy.local"]', '"127.0.0.1"', '["127.0.0.1", "127.0.0.1"]', "[1]",
                    '["*"]'):
            with self.subTest(bad), self.assertRaises(cfg.ConfigError):
                cfg.parse(VALID_CONFIG + f"\n[proxy]\ntrusted = {bad}\n")

    def test_session_configuration(self):
        c = cfg.parse(VALID_CONFIG + "\n[sessions]\nidle_minutes = 15\nmax_hours = 8\n")
        self.assertEqual((c.idle_minutes, c.max_hours), (15, 8))
        for bad in ("idle_minutes = 4", "idle_minutes = 241", "max_hours = 0", "max_hours = 25",
                    'idle_minutes = "30"', "max_hours = 12.0", "idle_minutes = true", "unknown = 1",
                    "idle_minutes = 120\nmax_hours = 1"):
            with self.subTest(bad), self.assertRaises(cfg.ConfigError):
                cfg.parse(VALID_CONFIG + f"\n[sessions]\n{bad}\n")
        for bad in ("max_concurrent_hashes = 0", "max_concurrent_hashes = 9", 'max_concurrent_hashes = "2"'):
            with self.subTest(bad), self.assertRaises(cfg.ConfigError):
                cfg.parse(VALID_CONFIG.replace('methods = ["local"]', 'methods = ["local"]\n' + bad))


if __name__ == "__main__":
    unittest.main()
