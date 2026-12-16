"""Development preview of the viewer, with test data only. Never for a server.

    <viewer venv python> -m tests_web.preview [--port 8474] [--reports fixtures|empty|many]
                                               [--count 3000] [--scale] [--damaged] [--broken-directory]
                                               [--acceptance]

- Listens on 127.0.0.1 only, over HTTPS with a certificate made for this run
  (the browser will warn; it is a throw-away certificate).
- Publishes the review fixtures (design/sakura-reports/fixtures/reports; with
  ``--scale`` also the two 40-host reports in fixtures/scale) into
  a temporary directory through the real publication code; ``many`` adds
  copies until ``--count`` reports exist. ``--damaged`` adds one file that
  fails validation. ``--broken-directory`` makes the directory unsafe right
  after the viewer accepted it, to show the list's error state.
- One local account, ``preview``; its password is printed at start, or taken
  from ``SAKURA_PREVIEW_PASSWORD``. Everything lives in a temporary directory
  removed at exit.
- ``--acceptance`` registers the stage 9a test-only playbook (tests_web/acceptance) in
  this process and publishes its recorded 6- and 40-host runs.
"""
import argparse
import datetime as dt
import ipaddress
import os
import secrets
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402

import sakura_report_publish as publish  # noqa: E402
from sakura_reports_web import accounts  # noqa: E402
from sakura_reports_web.app import create_app  # noqa: E402
from sakura_reports_web.auth import SessionAuthenticator  # noqa: E402
from sakura_reports_web.config import Config  # noqa: E402
from sakura_reports_web.sessions import SessionManager  # noqa: E402
from sakura_reports_web.store import ReportStore  # noqa: E402
from tests_web import reportgen  # noqa: E402

FIXTURES = ROOT / "design" / "sakura-reports" / "fixtures" / "reports"
SCALE = ROOT / "design" / "sakura-reports" / "fixtures" / "scale"


def certificate(work):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"),
                                                        x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .sign(key, hashes.SHA256()))
    (work / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    fd = os.open(work / "key.pem", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()))
    return work / "key.pem", work / "cert.pem"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--port", type=int, default=8474)
    parser.add_argument("--reports", choices=("fixtures", "empty", "many"), default="fixtures")
    parser.add_argument("--scale", action="store_true", help="also publish the two 40-host scale reports")
    parser.add_argument("--count", type=int, default=3000)
    parser.add_argument("--damaged", action="store_true")
    parser.add_argument("--broken-directory", action="store_true")
    parser.add_argument("--acceptance", action="store_true", help="also publish the stage 9a demo playbook's reports")
    args = parser.parse_args(argv)

    with tempfile.TemporaryDirectory(prefix="sakura-preview-") as tmp:
        work = Path(tmp)
        os.chmod(work, 0o700)
        published = work / "published"
        published.mkdir(mode=0o750)
        os.chmod(published, 0o750)
        if args.reports == "fixtures":
            for path in sorted(FIXTURES.glob("*.json")) + (sorted(SCALE.glob("*.json")) if args.scale else []):
                publish.publish_file(path, published)
        elif args.reports == "many":
            reportgen.publish_many(published, args.count)
        if args.acceptance:
            from tests_web.acceptance import demo
            demo.register()
            source = work / "acceptance"
            source.mkdir(mode=0o700)
            for path in demo.write_reports(source):
                publish.publish_file(path, published)
        if args.damaged:
            bad = published / "20261201T120000-deadbeef0001.json"
            bad.write_text('{"schema_version": 2}')
            os.chmod(bad, 0o640)

        data = work / "data"
        data.mkdir(mode=0o700)
        password = os.environ.get("SAKURA_PREVIEW_PASSWORD") or secrets.token_urlsafe(12)
        with accounts.AccountStore.open(data, create=True) as store:
            store.add("preview", "preview", password)
        origin = f"https://localhost:{args.port}"
        config = Config(published, ("localhost", "127.0.0.1"), "preview", "preview", data,
                        auth_methods=("local",), public_origin=origin)
        app = create_app(config, SessionAuthenticator(SessionManager(data), (), ("local",)),
                         ReportStore(published, os.getuid(), os.stat(published).st_gid, strict=False))
        if args.broken_directory:
            # Accepted at start, unsafe from now on: the list must show its error state.
            os.chmod(published, 0o755)
        key, cert = certificate(work)
        print(f"Sakura Reports preview: {origin}/reports  (account preview, password {password})", flush=True)
        uvicorn.run(app, host="127.0.0.1", port=args.port, server_header=False, log_level="warning",
                    ssl_keyfile=str(key), ssl_certfile=str(cert))


if __name__ == "__main__":
    main()
