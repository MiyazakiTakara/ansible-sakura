"""Stage 6: Keycloak sign-in (OIDC Authorization Code + PKCE) against an isolated test provider.

Run with the viewer's virtual environment (PyJWT and cryptography are needed):
    python -m unittest discover -s tests_web -t .
"""
from concurrent.futures import ThreadPoolExecutor
import logging
import os
from pathlib import Path
import re
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from sakura_reports_web import accounts as acc, auth, config as cfg, sessions as ses, sso
from tests_web.oidc_idp import CLIENT_ID, CLIENT_SECRET, ROLE, TestIdP, User
from tests_web.test_sessions import HOST, OTHER, PASSWORD, Viewer, notice
from tests_web.test_web import GOOD, VALID_CONFIG

CALLBACK = HOST + sso.CALLBACK_PATH


class OidcViewer(Viewer):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.idp = TestIdP().start()

    @classmethod
    def tearDownClass(cls):
        cls.idp.stop()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        self.idp.users = {"alice": User(), "carol": User()}
        self.idp.fault, self.idp.down = None, False
        self.idp.keys, self.idp.retired = self.idp.keys[-1:], []
        self.idp.codes, self.idp.refresh_tokens = {}, {}
        self.manager.oidc = sso.OidcSignIn(self.manager, self.provider())
        self.authenticator = auth.SessionAuthenticator(self.manager, (), ("local", "oidc"))

    def provider(self, **changes):
        values = dict(issuer=self.idp.issuer, client_id=CLIENT_ID, client_secret=CLIENT_SECRET, required_role=ROLE,
                      redirect_uri=CALLBACK, recheck_seconds=300, ca_file=self.idp.ca_file)
        return sso.Provider(sso.Settings(**{**values, **changes}))

    def start(self, client, next_path="/reports"):
        response = client.get("/auth/oidc/start", params={"next": next_path})
        self.assertEqual(response.status_code, 303)
        return response

    def sso_sign_in(self, client=None, user="alice", next_path="/reports"):
        client = client or self.app_client()
        response = self.start(client, next_path)
        if not response.headers["location"].startswith(self.idp.issuer):
            return client, response
        code, query = self.idp.authorize(response.headers["location"], user)
        return client, client.get(sso.CALLBACK_PATH, params={"state": query["state"], "code": code})

    def sso_signed_in(self, user="alice"):
        client, response = self.sso_sign_in(user=user)
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/reports"), response.headers)
        return client

    def recheck_due(self):
        self.clock.advance(300)


class FlowTests(OidcViewer):
    def test_sign_in_returns_to_the_report(self):
        client = self.app_client()
        response = client.get("/reports/" + GOOD)
        page = client.get(response.headers["location"])
        self.assertIn("Sign in with Keycloak SSO", page.text)
        self.assertIn('href="/auth/oidc/start?next=/reports/' + GOOD + '"', page.text)
        client, response = self.sso_sign_in(client, next_path="/reports/" + GOOD)
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/reports/" + GOOD))
        cookies = response.headers.get_list("set-cookie")
        self.assertTrue(any(c.startswith(auth.SESSION_COOKIE + "=") and "Secure; HttpOnly; SameSite=Lax" in c
                            for c in cookies))
        self.assertTrue(any(c.startswith(auth.OIDC_COOKIE + "=;") and "Max-Age=0" in c for c in cookies))
        self.assertTrue(any(c.startswith(auth.LOGIN_COOKIE + "=;") and "Max-Age=0" in c for c in cookies))
        page = client.get("/reports/" + GOOD)
        self.assertEqual(page.status_code, 200)
        self.assertIn("Signed in as <strong>alice</strong> via Keycloak", page.text)
        (method, user_id, subject), = self.rows("SELECT method, user_id, subject FROM sessions")
        self.assertEqual((method, user_id, subject), ("oidc", None, self.idp.users["alice"].sub))
        self.assertEqual(self.events()[-1][:3], ("oidc", "alice", "signed_in"))

    def test_the_authorisation_request(self):
        client = self.app_client()
        response = self.start(client)
        location = response.headers["location"]
        self.assertTrue(location.startswith(self.idp.issuer + "/protocol/openid-connect/auth?"))
        query = {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}
        self.assertEqual({k: query[k] for k in ("response_type", "client_id", "redirect_uri", "scope",
                                                "code_challenge_method")},
                         {"response_type": "code", "client_id": CLIENT_ID, "redirect_uri": CALLBACK,
                          "scope": "openid", "code_challenge_method": "S256"})
        for name in ("state", "nonce", "code_challenge"):
            self.assertRegex(query[name], r"^[A-Za-z0-9_-]{43}$")
        (verifier, state_hash), = self.rows("SELECT verifier, state_hash FROM oidc_requests")
        self.assertEqual(sso.pkce_challenge(verifier), query["code_challenge"])
        self.assertEqual(state_hash, ses.digest(query["state"]))
        self.assertNotIn(query["state"].encode(), self.on_disk())
        binding = [c for c in response.headers.get_list("set-cookie") if c.startswith(auth.OIDC_COOKIE)]
        self.assertEqual(len(binding), 1)
        self.assertIn("Max-Age=600; Path=/; Secure; HttpOnly; SameSite=Lax", binding[0])

    def test_the_provider_enforces_pkce(self):
        client = self.app_client()
        response = self.start(client)
        code, query = self.idp.authorize(response.headers["location"], "alice")
        self.idp.codes[code]["challenge"] = sso.pkce_challenge("another-verifier")
        response = client.get(sso.CALLBACK_PATH, params={"state": query["state"], "code": code})
        self.assertEqual(notice(response), "sso_failed")
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])

    def test_a_redirect_uri_the_provider_did_not_see_fails(self):
        client = self.app_client()
        response = self.start(client)
        code, query = self.idp.authorize(response.headers["location"], "alice")
        self.idp.codes[code]["redirect_uri"] = "https://evil.example/callback"
        response = client.get(sso.CALLBACK_PATH, params={"state": query["state"], "code": code})
        self.assertEqual(notice(response), "sso_failed")

    def test_previous_session_ends(self):
        client = self.signed_in()  # local
        first = client.cookies.get(auth.SESSION_COOKIE)
        self.sso_sign_in(client)
        self.assertEqual(self.rows("SELECT method FROM sessions"), [("oidc",)])
        self.assertNotEqual(client.cookies.get(auth.SESSION_COOKIE), first)

    def test_sign_out_ends_the_application_session_only(self):
        client = self.sso_signed_in()
        token = self.form_token(client)
        response = client.post("/logout", data={"csrf": token})
        self.assertEqual(notice(response), "signed_out")
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])
        self.assertEqual(self.rows("SELECT count(*) FROM oidc_sessions"), [(0,)])
        self.assertEqual(self.events()[-1][:3], ("oidc", "alice", "signed_out"))
        # Documented: the Keycloak session is not ended by the viewer's sign-out.
        self.assertEqual(len(self.idp.refresh_tokens), 1)

    def test_the_secret_and_tokens_stay_out_of_the_page_and_the_log(self):
        records = []
        handler = logging.Handler()
        handler.emit = lambda record: records.append(record.getMessage())
        logger = logging.getLogger()
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        client = self.sso_signed_in()
        for fault in ("bad_signature", "discovery_issuer"):
            self.idp.fault = fault
            self.manager.oidc = sso.OidcSignIn(self.manager, self.provider())
            self.sso_sign_in()
        self.idp.fault = None
        refresh = list(self.idp.refresh_tokens)
        text = "\n".join(records) + client.get("/reports").text
        for secret in [CLIENT_SECRET] + refresh:
            self.assertNotIn(secret, text)
        self.assertNotIn(CLIENT_SECRET.encode(), self.on_disk())
        self.assertNotIn(CLIENT_SECRET, repr(self.manager.oidc.provider.settings))


class StateTests(OidcViewer):
    def started(self, client=None):
        client = client or self.app_client()
        response = self.start(client)
        code, query = self.idp.authorize(response.headers["location"], "alice")
        return client, code, query["state"]

    def callback(self, client, **params):
        return client.get(sso.CALLBACK_PATH, params=params)

    def test_a_state_is_used_once(self):
        client, code, state = self.started()
        self.assertEqual(self.callback(client, state=state, code=code).headers["location"], "/reports")
        self.assertEqual(notice(self.callback(client, state=state, code=code)), "sso_failed")  # replayed

    def test_the_callback_must_come_back_to_the_browser_that_started(self):
        _, code, state = self.started()
        attacker_victim = self.app_client()  # login CSRF: a callback URL opened in another browser
        self.assertEqual(notice(self.callback(attacker_victim, state=state, code=code)), "sso_failed")
        other = self.app_client()
        self.start(other)  # has its own binding cookie
        self.assertEqual(notice(self.callback(other, state=state, code=code)), "sso_failed")
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])

    def test_unknown_malformed_and_expired_states(self):
        client, code, state = self.started()
        for params in ({"state": "x" * 43, "code": code}, {"state": "<script>", "code": code}, {"code": code},
                       {"state": state + "a", "code": code}, {}):
            with self.subTest(params):
                self.assertEqual(notice(self.callback(client, **params)), "sso_failed")
        client, code, state = self.started()
        self.clock.advance(sso.REQUEST_LIFETIME)
        self.assertEqual(notice(self.callback(client, state=state, code=code)), "sso_failed")

    def test_provider_errors_and_odd_parameters(self):
        for extra in ({"error": "access_denied"}, {"code": "x" * 3000}, {"code": "bad code\n"}):
            with self.subTest(extra):
                client, code, state = self.started()
                params = {"state": state, "code": code, **extra}
                response = self.callback(client, **params)
                self.assertEqual(notice(response), "sso_failed")
                self.assertNotIn("access_denied", response.headers["location"])
        client, code, state = self.started()
        response = client.get(sso.CALLBACK_PATH + f"?state={state}&state={state}&code={code}")
        self.assertEqual(notice(response), "sso_failed")

    def test_the_target_is_kept_on_the_server_and_checked(self):
        for given, kept in (("/reports/" + GOOD, "/reports/" + GOOD), ("https://evil.example", "/reports"),
                            ("//evil.example", "/reports"), ("/reports/../admin", "/reports")):
            with self.subTest(given):
                client, response = self.sso_sign_in(next_path=given)
                self.assertEqual(response.headers["location"], kept)

    def test_pending_requests_are_limited_per_client(self):
        client = self.app_client()
        for _ in range(20):
            self.assertTrue(self.start(client).headers["location"].startswith(self.idp.issuer))
        self.assertEqual(notice(self.start(client)), "sso_failed")


class TokenTests(OidcViewer):
    FAULTS = ("wrong_aud", "wrong_iss", "expired", "nonce", "no_nonce", "azp", "no_sub", "access_token_typ",
              "bad_signature", "unknown_kid", "hs256", "alg_none", "no_id_token")

    def test_invalid_tokens_create_no_session(self):
        for fault in self.FAULTS:
            with self.subTest(fault):
                self.idp.fault = fault
                client, response = self.sso_sign_in()
                self.assertEqual(notice(response), "sso_failed")
                self.assertNotIn(auth.SESSION_COOKIE + "=", response.headers.get("set-cookie", "").replace(
                    auth.SESSION_COOKIE + "=;", ""))
                self.assertEqual(client.get("/reports").status_code, 303)
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])
        self.assertTrue(all(e[2] == "sso_failed" for e in self.events()))

    def test_the_role_is_required(self):
        self.idp.users["alice"].roles = {"some-other-role"}
        client, response = self.sso_sign_in()
        self.assertEqual(notice(response), "no_role")
        self.assertIn("lacks the sakura-reports-viewer role", client.get(response.headers["location"]).text)
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])
        self.assertEqual(self.events()[-1][2], "no_role")

    def test_a_realm_role_or_another_clients_role_is_not_enough(self):
        provider = self.manager.oidc.provider
        for claims in ({"realm_access": {"roles": [ROLE]}}, {"resource_access": {"account": {"roles": [ROLE]}}},
                       {"resource_access": {CLIENT_ID: {"roles": ROLE}}}, {"resource_access": [ROLE]},
                       {"resource_access": {CLIENT_ID: [ROLE]}}, {"resource_access": {CLIENT_ID: None}},
                       {"roles": [ROLE]}):
            with self.subTest(claims), mock.patch.object(provider, "validate", return_value={"sub": "s", **claims}):
                with self.assertRaises(sso.OidcError) as raised:
                    provider._identity({"id_token": "t", "refresh_token": "r"})
                self.assertEqual(raised.exception.reason, "no_role")

    @mock.patch.object(sso.Provider, "JWKS_LIFESPAN", 0.05)
    def test_a_key_published_before_use_is_picked_up_with_the_cached_set(self):
        self.manager.oidc = sso.OidcSignIn(self.manager, self.provider())
        self.sso_signed_in()
        self.idp.rotate_keys(keep_old=True)  # Keycloak's normal rotation: the new key is published first
        time.sleep(0.1)                      # the cached key set is renewed (every 5 minutes in production)
        self.sso_signed_in("carol")
        self.idp.keys = self.idp.keys[1:]
        self.sso_signed_in()

    @mock.patch.object(sso.Provider, "JWKS_COOLDOWN", 0)
    def test_key_rotation(self):
        self.manager.oidc = sso.OidcSignIn(self.manager, self.provider())
        self.sso_signed_in()
        fetched = self.idp.calls["jwks"]
        self.idp.rotate_keys()  # the old key disappears from the JWKS
        self.sso_signed_in("carol")
        self.assertGreater(self.idp.calls["jwks"], fetched)
        self.recheck_due()
        client = self.sso_signed_in()
        self.recheck_due()
        self.idp.rotate_keys(keep_old=True)
        self.assertEqual(client.get("/reports").status_code, 200)

    @mock.patch.object(sso.Provider, "JWKS_LIFESPAN", 0.05)
    def test_a_token_signed_by_a_retired_key_is_refused(self):
        self.manager.oidc = sso.OidcSignIn(self.manager, self.provider())
        self.sso_signed_in()
        self.idp.rotate_keys()
        time.sleep(0.1)  # the cached key set has expired
        self.idp.fault = "retired_key"
        self.assertEqual(notice(self.sso_sign_in()[1]), "sso_failed")

    def test_discovery_must_match_the_issuer_and_stay_on_its_origin(self):
        for fault in ("discovery_issuer", "discovery_http", "discovery_origin"):
            with self.subTest(fault):
                self.idp.fault = fault
                self.manager.oidc = sso.OidcSignIn(self.manager, self.provider())
                client, response = self.sso_sign_in()
                self.assertEqual(notice(response), "sso_failed")
                self.assertEqual(self.rows("SELECT count(*) FROM oidc_requests"), [(0,)])

    def test_a_certificate_the_viewer_does_not_trust_is_refused(self):
        self.manager.oidc = sso.OidcSignIn(self.manager, self.provider(ca_file=None))
        client, response = self.sso_sign_in()
        self.assertEqual(notice(response), "sso_failed")


class RecheckTests(OidcViewer):
    def test_the_role_is_checked_again_at_the_interval(self):
        client = self.sso_signed_in()
        refreshed = self.idp.calls["refresh"]
        self.clock.advance(299)
        self.assertEqual(client.get("/reports").status_code, 200)
        self.assertEqual(self.idp.calls["refresh"], refreshed)
        self.clock.advance(1)
        self.assertEqual(client.get("/reports").status_code, 200)
        self.assertEqual(self.idp.calls["refresh"], refreshed + 1)
        (checked,), = self.rows("SELECT checked_at FROM oidc_sessions")
        self.assertEqual(checked, int(self.clock.now))

    def test_a_removed_role_ends_access_at_the_next_check(self):
        client = self.sso_signed_in()
        self.idp.users["alice"].roles = set()
        self.clock.advance(60)
        self.assertEqual(client.get("/reports").status_code, 200)  # within the documented interval
        self.clock.advance(240)
        response = client.get("/reports/" + GOOD)
        self.assertEqual((response.status_code, notice(response)), (303, "no_role"))
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])
        self.assertEqual(self.events()[-1][2], "no_role")

    def test_a_disabled_keycloak_account_ends_access(self):
        client = self.sso_signed_in()
        self.idp.users["alice"].enabled = False
        self.recheck_due()
        response = client.get("/reports")
        self.assertEqual(notice(response), "revoked")

    def test_an_ended_keycloak_session_ends_access(self):
        client = self.sso_signed_in()
        self.idp.refresh_tokens.clear()
        self.recheck_due()
        self.assertEqual(notice(client.get("/reports")), "revoked")

    def test_a_different_subject_ends_access(self):
        client = self.sso_signed_in()
        self.idp.users["alice"].sub = "someone-else"
        self.recheck_due()
        self.assertEqual(notice(client.get("/reports")), "sso_failed")

    def test_an_unreachable_provider_ends_sso_sessions_but_not_local_ones(self):
        sso_client = self.sso_signed_in()
        local_client = self.signed_in("bob")
        self.idp.down = True
        self.recheck_due()
        response = sso_client.get("/reports")
        self.assertEqual(notice(response), "sso_failed")
        self.assertEqual(local_client.get("/reports").status_code, 200)
        self.assertEqual(self.sign_in(self.app_client(), "alice").status_code, 303)
        self.assertEqual(self.sign_in(self.app_client(), "alice").headers["location"], "/reports")
        self.assertEqual(notice(self.sso_sign_in()[1]), "sso_failed")

    def test_invalid_tokens_at_the_check_end_access(self):
        for fault in ("bad_signature", "wrong_aud", "expired", "no_id_token"):
            with self.subTest(fault):
                self.idp.fault = None
                client = self.sso_signed_in()
                self.idp.fault = fault
                self.recheck_due()
                self.assertEqual(notice(client.get("/reports")), "sso_failed")

    def test_the_interval_is_configurable(self):
        self.manager.oidc = sso.OidcSignIn(self.manager, self.provider(recheck_seconds=60))
        client = self.sso_signed_in()
        self.idp.users["alice"].roles = set()
        self.clock.advance(60)
        self.assertEqual(notice(client.get("/reports")), "no_role")

    def test_parallel_requests_share_one_check(self):
        client = self.sso_signed_in()
        self.recheck_due()
        before = self.idp.calls["refresh"]
        with ThreadPoolExecutor(8) as pool:
            codes = list(pool.map(lambda _: client.get("/reports").status_code, range(8)))
        self.assertEqual(codes, [200] * 8)
        self.assertEqual(self.idp.calls["refresh"], before + 1)


class IdentityTests(OidcViewer):
    def test_local_and_keycloak_identities_are_never_linked(self):
        local = self.signed_in("alice")      # local account alice
        remote = self.sso_signed_in("alice")  # Keycloak user alice, same name
        rows = self.rows("SELECT method, user_id, subject FROM sessions ORDER BY method")
        self.assertEqual([r[0] for r in rows], ["local", "oidc"])
        self.assertIsNone(rows[1][1])
        self.assertNotEqual(rows[1][2], "alice")
        with self.accounts() as store:
            store.disable("test", "alice")
        self.assertEqual(notice(local.get("/reports")), "revoked")
        self.assertEqual(remote.get("/reports").status_code, 200)  # the local account is not the SSO user
        self.idp.users["alice"].roles = set()
        self.recheck_due()
        self.assertEqual(notice(remote.get("/reports")), "no_role")
        with self.accounts() as store:
            store.enable("test", "alice")
        self.assertEqual(self.sign_in(self.app_client(), "alice").headers["location"], "/reports")

    def test_an_unusual_username_is_not_shown(self):
        self.idp.users["<b>x</b>"] = User()
        client = self.sso_signed_in("<b>x</b>")
        page = client.get("/reports").text
        self.assertNotIn("<b>x</b>", page)
        self.assertRegex(page, r"Signed in as <strong>sso-[^<]{1,12}</strong> via Keycloak")


class MethodTests(OidcViewer):
    def client_with(self, methods):
        return self.app_client(auth.SessionAuthenticator(self.manager, (), methods))

    def test_both_methods(self):
        page = self.client_with(("local", "oidc")).get("/login").text
        self.assertLess(page.index("Sign in with Keycloak SSO"), page.index("or use a local account"))
        self.assertLess(page.index("or use a local account"), page.index('name="password"'))
        self.assertIn('class="btn btn-block" type="submit">Sign in with local account', page)

    def test_keycloak_only(self):
        client = self.client_with(("oidc",))
        page = client.get("/login").text
        self.assertIn("Sign in with Keycloak SSO", page)
        self.assertNotIn('name="password"', page)
        self.assertNotIn("or use a local account", page)
        self.assertNotIn(auth.LOGIN_COOKIE, client.get("/login").headers.get("set-cookie", ""))
        cookie = ses.new_token()
        client.cookies.set(auth.LOGIN_COOKIE, cookie)
        response = client.post("/login", data={"username": "alice", "password": PASSWORD, "next": "/reports",
                                               "csrf": ses.form_token(cookie, b"login form")})
        self.assertEqual(response.status_code, 405)
        self.assertEqual(self.sso_sign_in(client)[1].headers["location"], "/reports")

    def test_local_only(self):
        client = self.client_with(("local",))
        page = client.get("/login").text
        self.assertNotIn("Keycloak", page)
        self.assertIn('class="btn btn-primary btn-block" type="submit"', page)
        self.assertEqual(client.get("/auth/oidc/start").status_code, 404)
        self.assertEqual(client.get(sso.CALLBACK_PATH).status_code, 404)

    def test_failures_show_the_approved_messages(self):
        client = self.app_client()
        for error, title in (("no_role", "Your SSO account has no access to Sakura Reports"),
                             ("sso_failed", "SSO sign-in could not be completed")):
            with self.subTest(error):
                self.assertIn(title, client.get("/login", params={"error": error}).text)


class SecretFileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def secret(self, text="s" * 32, mode=0o600, name="secret"):
        path = self.dir / name
        path.write_text(text)
        os.chmod(path, mode)
        return path

    def test_a_private_file_is_read(self):
        self.assertEqual(sso.read_secret(self.secret("A1b2C3d4E5f6G7h8I9\n")), "A1b2C3d4E5f6G7h8I9")
        self.assertEqual(sso.read_secret(self.secret(mode=0o400)), "s" * 32)

    def test_unsafe_or_odd_files_are_refused(self):
        link = self.dir / "link"
        link.symlink_to(self.secret(name="target"))
        cases = [self.secret(mode=0o640), self.secret(mode=0o604), self.secret(mode=0o644), link,
                 self.dir / "missing", self.dir, self.secret("short"), self.secret("two words here 1234"),
                 self.secret("x" * 600), self.secret("ąęś" * 10), self.secret("line1-xxxxxxxxxx\nline2-xxxxxx")]
        for path in cases:
            with self.subTest(str(path)), self.assertRaises(ValueError):
                sso.read_secret(path)

    def test_the_viewer_does_not_start_without_a_usable_secret(self):
        base = cfg.parse(VALID_CONFIG)
        data = self.dir / "data"
        data.mkdir(mode=0o700)
        os.chmod(self.dir, 0o700)
        acc.AccountStore.open(data, create=True).close()
        oidc = cfg.OidcConfig("https://sso.example.edu/realms/x", client_secret_file=self.secret(mode=0o644))
        config = cfg.Config(**{**base.__dict__, "data_dir": data, "auth_methods": ("local", "oidc"), "oidc": oidc})
        with self.assertRaises(auth.NotAvailable) as raised:
            auth.from_config(config)
        self.assertNotIn("s" * 32, str(raised.exception))
        os.chmod(oidc.client_secret_file, 0o600)
        authenticator = auth.from_config(config)  # the provider is not contacted at start
        self.assertEqual(authenticator.methods, ("local", "oidc"))


class ConfigTests(unittest.TestCase):
    def parse(self, methods='["local", "oidc"]', oidc='issuer = "https://sso.example.edu/realms/amkl"\n'):
        text = VALID_CONFIG.replace('methods = ["local"]', f"methods = {methods}")
        return cfg.parse(text + ("\n[oidc]\n" + oidc if oidc is not None else ""))

    def test_defaults(self):
        o = self.parse().oidc
        self.assertEqual((o.client_id, o.required_role, o.recheck_minutes, str(o.client_secret_file), o.ca_file),
                         ("sakura-reports", "sakura-reports-viewer", 5, "/etc/sakura-reports/oidc-client-secret",
                          None))
        self.assertEqual(self.parse('["oidc"]').auth_methods, ("oidc",))

    def test_the_section_follows_the_methods(self):
        with self.assertRaises(cfg.ConfigError):
            self.parse(oidc=None)
        with self.assertRaises(cfg.ConfigError):
            self.parse('["local"]')
        self.assertIsNone(self.parse('["local"]', None).oidc)

    def test_invalid_values(self):
        for line in ('issuer = "http://sso.example.edu/realms/x"', 'issuer = "https://sso.example.edu/realms/x/"',
                     'issuer = "https://sso.example.edu/realms/x?a=1"', 'issuer = "https://*.example.edu/x"',
                     'issuer = "https://user@sso.example.edu/x"', 'issuer = "https://sso.example.edu/x#f"',
                     "issuer = 1", 'issuer = "https://SSO.example.edu/x"',
                     'issuer = "https://sso.example.edu/realms/x"\nrecheck_minutes = 0',
                     'issuer = "https://sso.example.edu/realms/x"\nrecheck_minutes = 61',
                     'issuer = "https://sso.example.edu/realms/x"\nrecheck_minutes = "5"',
                     'issuer = "https://sso.example.edu/realms/x"\nclient_id = "a b"',
                     'issuer = "https://sso.example.edu/realms/x"\nrequired_role = ""',
                     'issuer = "https://sso.example.edu/realms/x"\nclient_secret_file = "relative"',
                     'issuer = "https://sso.example.edu/realms/x"\nca_file = "/a/../b"',
                     'issuer = "https://sso.example.edu/realms/x"\nclient_secret = "inline"'):
            with self.subTest(line), self.assertRaises(cfg.ConfigError):
                self.parse(oidc=line + "\n")

    def test_settings(self):
        o = self.parse(oidc='issuer = "https://sso.example.edu:8443/realms/amkl"\nrecheck_minutes = 15\n'
                            'client_id = "reports-test"\nrequired_role = "viewer"\nca_file = "/etc/ca.pem"\n').oidc
        self.assertEqual((o.issuer, o.recheck_minutes, o.client_id, o.required_role, str(o.ca_file)),
                         ("https://sso.example.edu:8443/realms/amkl", 15, "reports-test", "viewer", "/etc/ca.pem"))


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- review fixes before merge (PR #51)

class GatedRefresh:
    """Holds every refresh at a gate, so the order of parallel events is fixed by the test, not by timing."""

    def __init__(self, provider, outcome=None):
        self.real, self.outcome = provider.refresh, outcome
        self.entered, self.release = threading.Event(), threading.Event()
        self.calls = 0
        provider.refresh = self

    def __call__(self, refresh_token, subject):
        self.calls += 1
        self.entered.set()
        assert self.release.wait(10), "the test never released the refresh"
        if self.outcome is not None:
            raise sso.OidcError(self.outcome)
        return self.real(refresh_token, subject)


def wait_until(predicate, timeout=10):
    end = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > end:
            raise AssertionError("condition not reached")
        time.sleep(0.005)


class MethodTurnedOffTests(OidcViewer):
    def test_turning_oidc_off_ends_keycloak_sessions(self):
        client = self.sso_signed_in()
        local = self.signed_in("bob")
        off = self.app_client(auth.SessionAuthenticator(self.manager, (), ("local",)))
        off.cookies.set(auth.SESSION_COOKIE, client.cookies.get(auth.SESSION_COOKIE))
        self.assertEqual(notice(off.get("/reports")), "revoked")
        self.assertEqual(local.get("/reports").status_code, 200)
        self.assertEqual(self.rows("SELECT method FROM sessions"), [("local",)])
        self.assertEqual(self.events()[-1][:3], ("oidc", "alice", "revoked"))

    def test_turning_local_off_ends_local_sessions(self):
        local = self.signed_in("bob")
        sso_client = self.sso_signed_in()
        self.app_client(auth.SessionAuthenticator(self.manager, (), ("oidc",)))  # the viewer restarts without local
        self.assertEqual(notice(local.get("/reports")), "revoked")
        self.assertEqual(sso_client.get("/reports").status_code, 200)

    def test_cleanup_removes_sessions_of_a_method_turned_off_without_a_request(self):
        self.sso_signed_in()
        self.signed_in("bob")
        auth.SessionAuthenticator(self.manager, (), ("local",))
        self.manager.check()  # at start, and every minute in the background
        self.assertEqual(self.rows("SELECT method FROM sessions"), [("local",)])
        self.assertEqual(self.rows("SELECT count(*) FROM oidc_sessions"), [(0,)])


class SettingsBindingTests(OidcViewer):
    def test_changing_issuer_client_or_role_ends_earlier_sessions_at_once(self):
        for change in ({"issuer": "https://127.0.0.1:1/realms/other"}, {"client_id": "another-client"},
                       {"required_role": "another-role"}):
            with self.subTest(change):
                self.manager.oidc = sso.OidcSignIn(self.manager, self.provider())
                client = self.sso_signed_in()
                refreshed = self.idp.calls["refresh"]
                self.manager.oidc = sso.OidcSignIn(self.manager, self.provider(**change))  # the viewer restarts
                self.assertEqual(notice(client.get("/reports")), "revoked")  # within the recheck interval
                self.assertEqual(self.idp.calls["refresh"], refreshed)  # decided without the provider
                self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])

    def test_the_same_settings_keep_sessions(self):
        client = self.sso_signed_in()
        self.manager.oidc = sso.OidcSignIn(self.manager, self.provider())
        self.assertEqual(client.get("/reports").status_code, 200)
        (stored,), = self.rows("SELECT settings_hash FROM oidc_sessions")
        self.assertEqual(stored, self.manager.oidc.settings_hash)


class ParallelRecheckTests(OidcViewer):
    PARALLEL = 6

    def failing_recheck(self, make_failure, expected):
        client = self.sso_signed_in()
        token = client.cookies.get(auth.SESSION_COOKIE)
        oidc = self.manager.oidc
        make_failure()
        gate = GatedRefresh(oidc.provider)
        seen_at_unlock = []
        unlock = oidc._unlock

        def checked_unlock(key, entry):
            if entry.ended:  # the lock is released only after the session is gone
                seen_at_unlock.append(self.rows("SELECT count(*) FROM sessions")[0][0])
            unlock(key, entry)
        oidc._unlock = checked_unlock
        self.recheck_due()

        def request(_):
            c = self.app_client()
            c.cookies.set(auth.SESSION_COOKIE, token)
            return c.get("/reports/" + GOOD)
        with ThreadPoolExecutor(self.PARALLEL) as pool:
            futures = [pool.submit(request, i) for i in range(self.PARALLEL)]
            self.assertTrue(gate.entered.wait(10))
            wait_until(lambda: oidc._locks and next(iter(oidc._locks.values())).users == self.PARALLEL)
            gate.release.set()
            responses = [f.result() for f in futures]
        self.assertEqual(gate.calls, 1)
        self.assertEqual([(r.status_code, notice(r)) for r in responses], [(303, expected)] * self.PARALLEL)
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])
        self.assertEqual(self.rows("SELECT count(*) FROM oidc_sessions"), [(0,)])
        self.assertTrue(seen_at_unlock and set(seen_at_unlock) == {0}, seen_at_unlock)
        self.assertEqual([e[2] for e in self.events()].count(expected), 1)  # ended and recorded once
        self.assertEqual(oidc._locks, {})

    def test_role_removed(self):
        self.failing_recheck(lambda: setattr(self.idp.users["alice"], "roles", set()), "no_role")

    def test_provider_unreachable(self):
        self.failing_recheck(lambda: setattr(self.idp, "down", True), "sso_failed")

    def test_invalid_token(self):
        self.failing_recheck(lambda: setattr(self.idp, "fault", "bad_signature"), "sso_failed")

    def test_account_disabled(self):
        self.failing_recheck(lambda: setattr(self.idp.users["alice"], "enabled", False), "revoked")

    def test_a_successful_check_is_shared(self):
        client = self.sso_signed_in()
        token = client.cookies.get(auth.SESSION_COOKIE)
        oidc = self.manager.oidc
        gate = GatedRefresh(oidc.provider)
        self.recheck_due()

        def request(_):
            c = self.app_client()
            c.cookies.set(auth.SESSION_COOKIE, token)
            return c.get("/reports").status_code
        with ThreadPoolExecutor(self.PARALLEL) as pool:
            futures = [pool.submit(request, i) for i in range(self.PARALLEL)]
            self.assertTrue(gate.entered.wait(10))
            wait_until(lambda: oidc._locks and next(iter(oidc._locks.values())).users == self.PARALLEL)
            gate.release.set()
            self.assertEqual([f.result() for f in futures], [200] * self.PARALLEL)
        self.assertEqual(gate.calls, 1)
        (stored,), = self.rows("SELECT refresh_token FROM oidc_sessions")
        self.assertIn(stored, self.idp.refresh_tokens)  # the rotated token, the only one still valid
        self.assertEqual(len(self.idp.refresh_tokens), 1)


class RefreshRaceTests(OidcViewer):
    def blocked_request(self, client):
        gate = GatedRefresh(self.manager.oidc.provider)
        self.recheck_due()
        pool = ThreadPoolExecutor(1)
        self.addCleanup(pool.shutdown)
        future = pool.submit(client.get, "/reports")
        self.assertTrue(gate.entered.wait(10))
        return gate, future

    def test_sign_out_during_the_refresh(self):
        client = self.sso_signed_in()
        token = client.cookies.get(auth.SESSION_COOKIE)
        other_tab = self.app_client()
        other_tab.cookies.set(auth.SESSION_COOKIE, token)
        csrf = self.form_token(client)
        gate, future = self.blocked_request(client)
        self.assertEqual(notice(other_tab.post("/logout", data={"csrf": csrf})), "signed_out")
        gate.release.set()
        response = future.result()
        self.assertEqual((response.status_code, notice(response)), (303, "expired"))
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])
        self.assertEqual(self.rows("SELECT count(*) FROM oidc_sessions"), [(0,)])  # nothing written back
        self.assertEqual(notice(other_tab.get("/reports")), "expired")

    def test_expiry_during_the_refresh(self):
        client = self.sso_signed_in()
        gate, future = self.blocked_request(client)
        self.clock.advance(12 * 3600)  # the maximum lifetime passes while the provider answers
        gate.release.set()
        response = future.result()
        self.assertEqual(notice(response), "expired")
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])
        self.assertEqual(self.events()[-1][:3], ("oidc", "alice", "expired"))

    def test_a_token_refreshed_elsewhere_is_not_overwritten(self):
        client = self.sso_signed_in()
        gate, future = self.blocked_request(client)
        with self.accounts() as store, store.transaction() as c:
            c.execute("UPDATE oidc_sessions SET refresh_token = 'newer'")  # another process won the race
        gate.release.set()
        self.assertEqual(notice(future.result()), "expired")
        self.assertEqual(self.rows("SELECT refresh_token FROM oidc_sessions"), [("newer",)])

    def test_a_session_removed_by_cleanup_during_the_refresh(self):
        client = self.sso_signed_in()
        gate, future = self.blocked_request(client)
        with self.accounts() as store, store.transaction() as c:
            c.execute("DELETE FROM sessions")
        gate.release.set()
        self.assertEqual(notice(future.result()), "expired")
        self.assertEqual(self.rows("SELECT count(*) FROM oidc_sessions"), [(0,)])


class ProviderTransportTests(OidcViewer):
    def test_the_key_set_is_downloaded_by_the_guarded_client(self):
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("PyJWT's own download was used")):
            self.sso_signed_in()
        self.assertGreater(self.idp.calls["jwks"], 0)
        self.assertIsInstance(self.manager.oidc.provider._jwks, sso._KeySet)

    def test_unsafe_responses_are_refused(self):
        for fault in ("jwks_redirect", "jwks_huge", "jwks_slow", "token_redirect"):
            with self.subTest(fault), mock.patch.object(sso, "DEADLINE", 0.5):
                self.manager.oidc = sso.OidcSignIn(self.manager, self.provider())
                self.idp.fault = fault
                started = time.monotonic()
                self.assertEqual(notice(self.sso_sign_in()[1]), "sso_failed")
                self.assertLess(time.monotonic() - started, 5)
                self.assertNotIn("elsewhere", self.idp.calls)  # a redirect is never followed
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])

    def test_only_https_on_the_issuer_origin_is_contacted(self):
        provider = self.provider()
        for url in ("http://127.0.0.1:%d/realms/test/protocol/openid-connect/certs" % self.idp.port,
                    "https://localhost:%d/realms/test/protocol/openid-connect/certs" % self.idp.port,
                    "https://127.0.0.1:1/realms/test/protocol/openid-connect/certs", "file:///etc/passwd"):
            with self.subTest(url), self.assertRaises(sso.OidcError):
                provider._get(url)
        calls = dict(self.idp.calls)
        self.assertEqual(provider._get(self.idp.issuer + "/protocol/openid-connect/certs").keys(), {"keys"})
        self.assertEqual(self.idp.calls["jwks"], calls["jwks"] + 1)


class SecretLocationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def secret(self, directory):
        directory.mkdir(exist_ok=True)
        path = directory / "secret"
        path.write_text("s" * 32)
        os.chmod(path, 0o600)
        return path

    def test_a_directory_others_can_change_is_refused(self):
        shared = self.dir / "shared"
        path = self.secret(shared)
        for mode in (0o770, 0o777, 0o730):
            with self.subTest(oct(mode)):
                os.chmod(shared, mode)
                with self.assertRaises(ValueError):
                    sso.read_secret(path)
        os.chmod(shared, 0o750)
        self.assertEqual(sso.read_secret(path), "s" * 32)

    def test_links_and_relative_paths_are_refused(self):
        path = self.secret(self.dir / "real")
        (self.dir / "linked").symlink_to(self.dir / "real")
        hard = self.dir / "real" / "hard"
        os.link(path, hard)
        for candidate in (self.dir / "linked" / "secret", hard, Path("relative/secret"),
                          Path(str(self.dir) + "/real/../real/secret")):
            with self.subTest(str(candidate)), self.assertRaises(ValueError):
                sso.read_secret(candidate)


class SignOutWithoutProviderTests(OidcViewer):
    def test_sign_out_never_waits_for_or_needs_the_provider(self):
        client = self.sso_signed_in()
        csrf = self.form_token(client)
        self.idp.down = True
        self.recheck_due()
        refreshed = self.idp.calls["refresh"]
        self.assertEqual(notice(client.post("/logout", data={"csrf": csrf})), "signed_out")
        self.assertEqual(self.idp.calls["refresh"], refreshed)
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])
        self.assertEqual([e[2] for e in self.events()].count("signed_out"), 1)

    def test_sign_out_still_needs_the_form_token(self):
        client = self.sso_signed_in()
        self.recheck_due()
        self.assertEqual(client.post("/logout", data={"csrf": "0" * 64}).status_code, 403)
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(1,)])
