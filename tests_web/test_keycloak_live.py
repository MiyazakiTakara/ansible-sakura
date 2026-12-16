"""Stage 6 against a real Keycloak (25.0.6) in an isolated container.

Skipped unless ``SAKURA_KEYCLOAK_URL`` is set. ``tests_web/keycloak-live.sh``
starts a throw-away Keycloak on 127.0.0.1 with a generated certificate, sets
the variables and runs this module; CI runs it the same way. It never talks to
a production Keycloak: the realm, client, role and users are created here and
the container is removed afterwards.

What it proves with the real server: the client and role set up as in
docs/keycloak-setup.md, the User Client Role mapper puts the role in the ID
token (and, with "Full scope allowed" off, nothing else), PKCE and the exact
redirect URI are enforced by Keycloak, refresh works with refresh-token
rotation, and removing the role, disabling the user or ending the user's
Keycloak sessions ends the viewer session at the next check.
"""
import html
import http.cookiejar
import json
import os
import re
import secrets
import ssl
import unittest
from urllib import error as urlerror, request as urlrequest
from urllib.parse import parse_qs, urlencode, urlsplit

from sakura_reports_web import auth, sso
from tests_web.test_sessions import HOST, Viewer, notice
from tests_web.test_web import GOOD

URL = os.environ.get("SAKURA_KEYCLOAK_URL", "")
CA = os.environ.get("SAKURA_KEYCLOAK_CA")
ADMIN = os.environ.get("SAKURA_KEYCLOAK_ADMIN", "admin")
ADMIN_PASSWORD = os.environ.get("SAKURA_KEYCLOAK_ADMIN_PASSWORD", "")
REALM = "sakura-test"
CLIENT = "sakura-reports"
ROLE = "sakura-reports-viewer"
CALLBACK = HOST + sso.CALLBACK_PATH


class _Keep(urlrequest.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Keycloak:
    """The admin REST API and a browser stand-in for the Keycloak sign-in form."""

    def __init__(self):
        self.context = ssl.create_default_context(cafile=CA)
        self.issuer = f"{URL}/realms/{REALM}"

    def call(self, method, path, body=None, token=None, form=None):
        headers = {"Accept": "application/json"}
        data = None
        if form is not None:
            data = urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = "Bearer " + token
        req = urlrequest.Request(URL + path, data=data, method=method, headers=headers)
        try:
            with urlrequest.urlopen(req, context=self.context, timeout=30) as response:
                raw = response.read()
                return response.status, (json.loads(raw) if raw else None), response.headers
        except urlerror.HTTPError as error:
            raw = error.read()
            try:
                return error.code, json.loads(raw), error.headers
            except ValueError:
                return error.code, raw.decode(errors="replace"), error.headers

    def admin(self, method, path, body=None):
        status, data, headers = self.call(method, "/admin/realms" + path, body, token=self.token)
        assert status < 300, (method, path, status, data)
        return data, headers

    def set_up(self):
        status, data, _ = self.call("POST", "/realms/master/protocol/openid-connect/token",
                                    form={"grant_type": "password", "client_id": "admin-cli", "username": ADMIN,
                                          "password": ADMIN_PASSWORD})
        assert status == 200, data
        self.token = data["access_token"]
        self.call("DELETE", f"/admin/realms/{REALM}", token=self.token)
        # Refresh-token rotation on, as the guide supports: each refresh token works once.
        self.admin("POST", "", {"realm": REALM, "enabled": True, "revokeRefreshToken": True,
                                "refreshTokenMaxReuse": 0, "ssoSessionIdleTimeout": 1800})
        # The client exactly as docs/keycloak-setup.md describes it.
        self.admin("POST", f"/{REALM}/clients", {
            "clientId": CLIENT, "name": "Sakura Reports", "protocol": "openid-connect", "enabled": True,
            "publicClient": False, "clientAuthenticatorType": "client-secret",
            "standardFlowEnabled": True, "directAccessGrantsEnabled": False, "implicitFlowEnabled": False,
            "serviceAccountsEnabled": False, "fullScopeAllowed": False,
            "redirectUris": [CALLBACK], "webOrigins": [], "rootUrl": HOST,
            "attributes": {"pkce.code.challenge.method": "S256", "post.logout.redirect.uris": ""},
            "protocolMappers": [{
                "name": "sakura-reports roles in ID token", "protocol": "openid-connect",
                "protocolMapper": "oidc-usermodel-client-role-mapper",
                "config": {"usermodel.clientRoleMapping.clientId": CLIENT,
                           "claim.name": "resource_access.${client_id}.roles", "jsonType.label": "String",
                           "multivalued": "true", "id.token.claim": "true", "access.token.claim": "true",
                           "userinfo.token.claim": "false"}}]})
        clients, _ = self.admin("GET", f"/{REALM}/clients?clientId={CLIENT}")
        self.client_uuid = clients[0]["id"]
        secret, _ = self.admin("GET", f"/{REALM}/clients/{self.client_uuid}/client-secret")
        self.secret = secret["value"]
        self.admin("POST", f"/{REALM}/clients/{self.client_uuid}/roles", {"name": ROLE})
        self.role, _ = self.admin("GET", f"/{REALM}/clients/{self.client_uuid}/roles/{ROLE}")
        # A realm role that must never reach the viewer's token (Full scope allowed is off).
        self.admin("POST", f"/{REALM}/roles", {"name": "realm-wide-role"})

    def user(self, name, role=True):
        password = secrets.token_urlsafe(18)
        _, headers = self.admin("POST", f"/{REALM}/users", {
            "username": name, "enabled": True, "email": f"{name}@example.test", "emailVerified": True,
            "firstName": name.title(), "lastName": "Test",
            "credentials": [{"type": "password", "value": password, "temporary": False}]})
        uid = headers["Location"].rsplit("/", 1)[1]
        realm_role, _ = self.admin("GET", f"/{REALM}/roles/realm-wide-role")
        self.admin("POST", f"/{REALM}/users/{uid}/role-mappings/realm", [realm_role])
        if role:
            self.grant(uid)
        return uid, password

    def grant(self, uid):
        self.admin("POST", f"/{REALM}/users/{uid}/role-mappings/clients/{self.client_uuid}", [self.role])

    def revoke(self, uid):
        self.admin("DELETE", f"/{REALM}/users/{uid}/role-mappings/clients/{self.client_uuid}", [self.role])

    def browser(self):
        jar = http.cookiejar.CookieJar()
        return urlrequest.build_opener(urlrequest.HTTPCookieProcessor(jar),
                                       urlrequest.HTTPSHandler(context=self.context), _Keep())

    def open(self, opener, url, form=None):
        data = urlencode(form).encode() if form is not None else None
        try:
            with opener.open(urlrequest.Request(url, data=data), timeout=30) as response:
                return response.status, response.read().decode(), response.headers
        except urlerror.HTTPError as error:
            return error.code, error.read().decode(errors="replace"), error.headers

    def sign_in_at_keycloak(self, location, username, password):
        """What the person does on Keycloak's page: the query of the redirect back to the viewer."""
        opener = self.browser()
        status, page, _ = self.open(opener, location)
        assert status == 200, (status, page[:500])
        action = re.search(r'<form[^>]+id="kc-form-login"[^>]+action="([^"]+)"', page)
        assert action, page[:2000]
        status, page, headers = self.open(opener, html.unescape(action.group(1)),
                                          {"username": username, "password": password, "credentialId": ""})
        assert status == 302, (status, page[:2000])
        back = headers["Location"]
        assert back.startswith(CALLBACK + "?"), back
        return {k: v[0] for k, v in parse_qs(urlsplit(back).query).items()}


@unittest.skipUnless(URL, "set SAKURA_KEYCLOAK_URL (see tests_web/keycloak-live.sh) to run against Keycloak")
class KeycloakLiveTests(Viewer):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.kc = Keycloak()
        cls.kc.set_up()
        cls.kasia = cls.kc.user("kasia")
        cls.nora = cls.kc.user("nora", role=False)

    def setUp(self):
        super().setUp()
        self.claims = []
        provider = sso.Provider(sso.Settings(self.kc.issuer, CLIENT, self.kc.secret, ROLE, CALLBACK, 300, CA))
        validate = provider.validate

        def recording(token, nonce=None):
            claims = validate(token, nonce)
            self.claims.append(claims)
            return claims
        provider.validate = recording
        self.manager.oidc = sso.OidcSignIn(self.manager, provider)
        self.authenticator = auth.SessionAuthenticator(self.manager, (), ("local", "oidc"))

    def sso(self, user, next_path="/reports"):
        uid, password = user
        client = self.app_client()
        start = client.get("/auth/oidc/start", params={"next": next_path})
        self.assertEqual(start.status_code, 303)
        username = "kasia" if user is self.kasia else "nora"
        query = self.kc.sign_in_at_keycloak(start.headers["location"], username, password)
        self.assertEqual(query.get("iss"), self.kc.issuer)
        return client, client.get(sso.CALLBACK_PATH, params={"state": query["state"], "code": query["code"]})

    def test_the_role_mapper_puts_only_this_role_in_the_id_token(self):
        client, response = self.sso(self.kasia, "/reports/" + GOOD)
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/reports/" + GOOD))
        self.assertIn("Signed in as <strong>kasia</strong> via Keycloak", client.get("/reports").text)
        claims = self.claims[-1]
        self.assertEqual(claims["resource_access"], {CLIENT: {"roles": [ROLE]}})
        self.assertNotIn("realm-wide-role", json.dumps(claims))  # Full scope allowed is off
        self.assertEqual((claims["iss"], claims["aud"], claims["azp"]), (self.kc.issuer, CLIENT, CLIENT))
        self.assertEqual(self.rows("SELECT method, user_id FROM sessions"), [("oidc", None)])

    def test_the_report_link_from_email_returns_to_the_report(self):
        # Stage 10: the controller's own link, opened without a session, through real Keycloak.
        import sakura_report_link as report_link
        target = urlsplit(report_link.normalise("https://reports.example.invalid") + "/reports/" + GOOD).path
        client = self.app_client()
        response = client.get(target)
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/login?next=" + target))
        start = re.search(r'href="(/auth/oidc/start\?next=[^"]+)"', client.get(response.headers["location"]).text)
        self.assertEqual(start.group(1), "/auth/oidc/start?next=" + target)
        response = client.get(start.group(1))
        query = self.kc.sign_in_at_keycloak(response.headers["location"], "kasia", self.kasia[1])
        response = client.get(sso.CALLBACK_PATH, params={"state": query["state"], "code": query["code"]})
        self.assertEqual((response.status_code, response.headers["location"]), (303, target))
        page = client.get(target)
        self.assertEqual(page.status_code, 200)
        self.assertIn(GOOD, page.text)

    def test_a_user_without_the_role_gets_no_session(self):
        _, response = self.sso(self.nora)
        self.assertEqual(notice(response), "no_role")
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])

    def test_keycloak_enforces_pkce_and_the_exact_redirect_uri(self):
        opener = self.kc.browser()
        base = self.kc.issuer + "/protocol/openid-connect/auth?"
        good = {"response_type": "code", "client_id": CLIENT, "redirect_uri": CALLBACK, "scope": "openid",
                "state": "s" * 43, "nonce": "n" * 43}
        for query, expected in ((good, "code_challenge"),
                                ({**good, "code_challenge": "c" * 43, "code_challenge_method": "plain"},
                                 "code_challenge_method"),
                                ({**good, "redirect_uri": CALLBACK + "x", "code_challenge": "c" * 43,
                                  "code_challenge_method": "S256"}, "redirect_uri")):
            with self.subTest(expected):
                status, page, headers = self.kc.open(opener, base + urlencode(query))
                self.assertNotIn('id="kc-form-login"', page)
                where = headers.get("Location") or ""
                self.assertTrue(status == 400 or "error=" in where, (status, where, page[:300]))

    def test_refresh_rotates_the_refresh_token(self):
        client, _ = self.sso(self.kasia)
        (first,), = self.rows("SELECT refresh_token FROM oidc_sessions")
        self.clock.advance(300)
        self.assertEqual(client.get("/reports").status_code, 200)
        (second,), = self.rows("SELECT refresh_token FROM oidc_sessions")
        self.assertNotEqual(first, second)
        with self.assertRaises(sso.OidcError) as raised:  # the old one was revoked by the rotation
            self.manager.oidc.provider.refresh(first, self.claims[-1]["sub"])
        self.assertEqual(raised.exception.reason, "revoked")
        # Reusing it was a replay, so Keycloak ended the whole session: the viewer follows at its next check.
        self.clock.advance(300)
        self.assertEqual(notice(client.get("/reports")), "revoked")

    def test_two_checks_in_a_row(self):
        client, _ = self.sso(self.kasia)
        for _ in range(2):
            self.clock.advance(300)
            self.assertEqual(client.get("/reports").status_code, 200)
        self.assertEqual(self.claims[-1]["resource_access"], {CLIENT: {"roles": [ROLE]}})

    def test_removing_the_role_ends_access_at_the_next_check(self):
        uid, password = self.kc.user("ola")
        client = self.signed_in_as(uid, "ola", password)
        self.kc.revoke(uid)
        self.clock.advance(299)
        self.assertEqual(client.get("/reports").status_code, 200)  # within the interval
        self.clock.advance(1)
        self.assertEqual(notice(client.get("/reports")), "no_role")
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])

    def test_disabling_the_user_ends_access(self):
        uid, password = self.kc.user("ewa")
        client = self.signed_in_as(uid, "ewa", password)
        self.kc.admin("PUT", f"/{REALM}/users/{uid}", {"enabled": False})
        self.clock.advance(300)
        self.assertEqual(notice(client.get("/reports")), "revoked")

    def test_ending_the_keycloak_sessions_ends_access(self):
        uid, password = self.kc.user("iga")
        client = self.signed_in_as(uid, "iga", password)
        self.kc.admin("POST", f"/{REALM}/users/{uid}/logout")
        self.clock.advance(300)
        self.assertEqual(notice(client.get("/reports")), "revoked")

    def test_sign_out_keeps_the_keycloak_session(self):
        uid, password = self.kc.user("ula")
        client = self.signed_in_as(uid, "ula", password)
        csrf = self.form_token(client)
        self.assertEqual(notice(client.post("/logout", data={"csrf": csrf})), "signed_out")
        sessions, _ = self.kc.admin("GET", f"/{REALM}/users/{uid}/sessions")
        self.assertEqual(len(sessions), 1)  # documented: only the viewer session ends

    def signed_in_as(self, uid, name, password):
        client = self.app_client()
        start = client.get("/auth/oidc/start")
        query = self.kc.sign_in_at_keycloak(start.headers["location"], name, password)
        response = client.get(sso.CALLBACK_PATH, params={"state": query["state"], "code": query["code"]})
        self.assertEqual(response.headers["location"], "/reports")
        return client


if __name__ == "__main__":
    unittest.main()
