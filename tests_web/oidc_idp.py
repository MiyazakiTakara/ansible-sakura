"""An isolated OpenID Connect provider for the stage 6 tests (behaves like a Keycloak realm).

Runs on 127.0.0.1 over HTTPS with a certificate generated for the test run.
Nothing leaves the machine. Users, roles, keys and faults are set by the tests:

    idp = TestIdP(); idp.start()
    idp.users["alice"] = User(roles={"sakura-reports-viewer"})
    code = idp.authorize(query_of_the_redirect, "alice")   # what the browser and login form would do
    idp.rotate_keys(); idp.down = True; idp.fault = "wrong_aud"; ...
"""
import base64
import datetime as dt
from dataclasses import dataclass, field
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
from pathlib import Path
import secrets
import ssl
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
import jwt

CLIENT_ID = "sakura-reports"
CLIENT_SECRET = "test-only-" + secrets.token_urlsafe(24)
ROLE = "sakura-reports-viewer"


@dataclass
class User:
    roles: set = field(default_factory=lambda: {ROLE})
    enabled: bool = True
    sub: str = field(default_factory=lambda: "f:" + secrets.token_hex(8))


def _key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class TestIdP:
    def __init__(self):
        self.users = {}
        self.codes = {}
        self.refresh_tokens = {}
        self.keys = [(secrets.token_hex(4), _key())]
        self.retired = []
        self.down = False
        self.fault = None
        self.calls = {"token": 0, "refresh": 0, "jwks": 0, "discovery": 0}
        self.lock = threading.Lock()
        self.tmp = tempfile.TemporaryDirectory()
        self.ca_file = str(Path(self.tmp.name) / "ca.pem")
        self.clock = time.time

    # Server ------------------------------------------------------------

    def start(self):
        cert_key = _key()
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
        now = dt.datetime.now(dt.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(cert_key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(minutes=5))
                .not_valid_after(now + dt.timedelta(days=1))
                .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                               critical=False)
                .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                .sign(cert_key, hashes.SHA256()))
        Path(self.ca_file).write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_file = Path(self.tmp.name) / "key.pem"
        key_file.write_bytes(cert_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                    serialization.NoEncryption()))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.ca_file, key_file)
        idp = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                idp._handle(self, "GET")

            def do_POST(self):
                idp._handle(self, "POST")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        self.issuer = f"https://127.0.0.1:{self.port}/realms/test"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def _handle(self, handler, method):
        path = urlsplit(handler.path).path
        if self.down:
            return self._send(handler, 503, {"error": "temporarily_unavailable"})
        base = "/realms/test"
        if method == "GET" and path == base + "/.well-known/openid-configuration":
            self.calls["discovery"] += 1
            doc = {"issuer": self.issuer,
                   "authorization_endpoint": self.issuer + "/protocol/openid-connect/auth",
                   "token_endpoint": self.issuer + "/protocol/openid-connect/token",
                   "jwks_uri": self.issuer + "/protocol/openid-connect/certs",
                   "code_challenge_methods_supported": ["plain", "S256"]}
            if self.fault == "discovery_issuer":
                doc["issuer"] = "https://evil.example/realms/test"
            if self.fault == "discovery_http":
                doc["token_endpoint"] = doc["token_endpoint"].replace("https://", "http://")
            if self.fault == "discovery_origin":
                doc["jwks_uri"] = "https://localhost:%d/realms/test/protocol/openid-connect/certs" % self.port
            return self._send(handler, 200, doc)
        if method == "GET" and path == base + "/protocol/openid-connect/certs":
            self.calls["jwks"] += 1
            if self.fault in ("jwks_redirect", "jwks_huge", "jwks_slow"):
                return self._bad_response(handler, self.fault)
            keys = []
            for kid, key in self.keys:
                jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
                keys.append({**jwk, "kid": kid, "use": "sig", "alg": "RS256"})
            return self._send(handler, 200, {"keys": keys})
        if method == "GET" and path == "/elsewhere/certs":
            self.calls["elsewhere"] = self.calls.get("elsewhere", 0) + 1
            return self._send(handler, 200, {"keys": []})
        if method == "POST" and path == base + "/protocol/openid-connect/token" and self.fault == "token_redirect":
            return self._bad_response(handler, "token_redirect")
        if method == "POST" and path == base + "/protocol/openid-connect/token":
            length = int(handler.headers.get("Content-Length", "0"))
            form = {k: v[0] for k, v in parse_qs(handler.rfile.read(length).decode()).items()}
            return self._send(handler, *self._token(handler.headers.get("Authorization", ""), form))
        return self._send(handler, 404, {"error": "not_found"})

    def _bad_response(self, handler, fault):
        """Responses a safe client must refuse: a redirect, an oversized body, a body that trickles in."""
        if fault in ("jwks_redirect", "token_redirect"):
            handler.send_response(302 if fault == "jwks_redirect" else 307)
            handler.send_header("Location", f"https://127.0.0.1:{self.port}/elsewhere/certs")
            handler.send_header("Content-Length", "0")
            handler.end_headers()
        elif fault == "jwks_huge":
            data = b'{"keys": [], "pad": "' + b"x" * (1024 * 1024 + 10) + b'"}'
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(data)))
            handler.end_headers()
            try:
                handler.wfile.write(data)
            except OSError:
                pass
        elif fault == "jwks_slow":
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", "400")
            handler.end_headers()
            try:
                for _ in range(400):  # one byte every 50 ms: each read is quick, the whole is not
                    handler.wfile.write(b" ")
                    handler.wfile.flush()
                    time.sleep(0.05)
            except OSError:
                pass

    @staticmethod
    def _send(handler, status, body):
        data = json.dumps(body).encode()
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)

    # What the browser and the Keycloak login form would do ---------------

    def authorize(self, location, username):
        """The code Keycloak would send back after ``username`` signs in at ``location``."""
        query = {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}
        assert location.startswith(self.issuer + "/protocol/openid-connect/auth?"), location
        assert query["response_type"] == "code" and query["client_id"] == CLIENT_ID
        assert query["code_challenge_method"] == "S256"
        code = secrets.token_urlsafe(16)
        with self.lock:
            self.codes[code] = {"user": username, "redirect_uri": query["redirect_uri"], "nonce": query["nonce"],
                                "challenge": query["code_challenge"], "client_id": query["client_id"]}
        return code, query

    # Token endpoint ----------------------------------------------------

    def _token(self, authorization, form):
        expected = "Basic " + base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        if authorization != expected:
            return 401, {"error": "invalid_client"}
        if form.get("grant_type") == "authorization_code":
            self.calls["token"] += 1
            with self.lock:
                grant = self.codes.pop(form.get("code", ""), None)  # single use
            if grant is None or grant["redirect_uri"] != form.get("redirect_uri"):
                return 400, {"error": "invalid_grant"}
            verifier = form.get("code_verifier", "")
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            if challenge != grant["challenge"]:
                return 400, {"error": "invalid_grant", "error_description": "PKCE verification failed"}
            return self._issue(grant["user"], grant["nonce"])
        if form.get("grant_type") == "refresh_token":
            self.calls["refresh"] += 1
            with self.lock:
                entry = self.refresh_tokens.pop(form.get("refresh_token", ""), None)  # rotated
            if entry is None:
                return 400, {"error": "invalid_grant"}
            return self._issue(entry["user"], entry["nonce"])
        return 400, {"error": "unsupported_grant_type"}

    def _issue(self, username, nonce):
        user = self.users.get(username)
        if user is None or not user.enabled:
            return 400, {"error": "invalid_grant", "error_description": "Account disabled"}
        now = int(self.clock())
        claims = {"iss": self.issuer, "aud": CLIENT_ID, "azp": CLIENT_ID, "sub": user.sub, "typ": "ID",
                  "iat": now, "exp": now + 300, "nonce": nonce, "preferred_username": username,
                  "email": username + "@example.edu",
                  "resource_access": {CLIENT_ID: {"roles": sorted(user.roles)}, "account": {"roles": ["x"]}}}
        kid, key = self.keys[-1]
        headers = {"kid": kid}
        algorithm, signing_key = "RS256", key
        fault = self.fault
        if fault == "wrong_aud":
            claims["aud"] = "another-client"
        elif fault == "wrong_iss":
            claims["iss"] = "https://evil.example/realms/test"
        elif fault == "expired":
            claims["iat"], claims["exp"] = now - 900, now - 600
        elif fault == "nonce":
            claims["nonce"] = "not-the-nonce"
        elif fault == "no_nonce":
            claims.pop("nonce")
        elif fault == "azp":
            claims["aud"], claims["azp"] = [CLIENT_ID, "other"], "other"
        elif fault == "no_sub":
            claims.pop("sub")
        elif fault == "access_token_typ":
            claims["typ"] = "Bearer"
        elif fault == "bad_signature":
            signing_key = _key()
        elif fault == "retired_key":
            headers["kid"], signing_key = self.retired[-1]
        elif fault == "unknown_kid":
            headers["kid"] = "unknown"
            signing_key = _key()
        elif fault == "hs256":
            pem = key.public_key().public_bytes(serialization.Encoding.PEM,
                                                serialization.PublicFormat.SubjectPublicKeyInfo)
            algorithm, signing_key = "HS256", hashlib.sha256(pem).digest()
        id_token = jwt.encode(claims, signing_key, algorithm=algorithm, headers=headers)
        if fault == "alg_none":
            body = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
            id_token = base64.urlsafe_b64encode(b'{"alg":"none","kid":"%s"}' % kid.encode()).rstrip(b"=").decode() \
                + "." + body + "."
        refresh = secrets.token_urlsafe(24)
        with self.lock:
            self.refresh_tokens[refresh] = {"user": username, "nonce": nonce}
        body = {"access_token": secrets.token_urlsafe(16), "token_type": "Bearer", "expires_in": 300,
                "id_token": id_token, "refresh_token": refresh}
        if fault == "no_id_token":
            body.pop("id_token")
        return 200, body

    def rotate_keys(self, keep_old=False):
        """A new signing key; the old one stays published only with keep_old."""
        with self.lock:
            if keep_old:
                self.keys.append((secrets.token_hex(4), _key()))
            else:
                self.retired += self.keys
                self.keys = [(secrets.token_hex(4), _key())]
