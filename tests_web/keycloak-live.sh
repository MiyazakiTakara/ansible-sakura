#!/bin/sh
# Run tests_web/test_keycloak_live.py against a throw-away Keycloak 25.0.6.
#
# The container listens on 127.0.0.1 only, uses a certificate generated for
# this run and a random admin password, and is removed at the end. No
# production Keycloak is contacted.
#
#   tests_web/keycloak-live.sh <python of the viewer venv>
set -eu
PYTHON=${1:?usage: keycloak-live.sh <python of the viewer venv>}
IMAGE=quay.io/keycloak/keycloak:25.0.6
NAME=sakura-keycloak-test-$$
PORT=${SAKURA_KEYCLOAK_PORT:-18443}
WORK=$(mktemp -d)
cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT INT TERM

"$PYTHON" - "$WORK" <<'PY'
import datetime as dt, ipaddress, sys
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
work = Path(sys.argv[1])
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
now = dt.datetime.now(dt.timezone.utc)
cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"),
                                                    x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False)
        .sign(key, hashes.SHA256()))
(work / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
(work / "key.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                 serialization.NoEncryption()))
PY
chmod 0755 "$WORK"
chmod 0644 "$WORK/cert.pem" "$WORK/key.pem"   # read by the container's own user; removed at exit
ADMIN_PASSWORD=$("$PYTHON" -c 'import secrets; print(secrets.token_urlsafe(24))')

docker run -d --name "$NAME" -p "127.0.0.1:$PORT:8443" -v "$WORK:/certs:ro" \
    -e KEYCLOAK_ADMIN=admin -e KEYCLOAK_ADMIN_PASSWORD="$ADMIN_PASSWORD" \
    "$IMAGE" start-dev --http-enabled=false --hostname="https://localhost:$PORT" \
    --https-certificate-file=/certs/cert.pem --https-certificate-key-file=/certs/key.pem >/dev/null

echo "Waiting for Keycloak 25.0.6 on https://localhost:$PORT"
i=0
until curl -fsS --cacert "$WORK/cert.pem" "https://localhost:$PORT/realms/master/.well-known/openid-configuration" \
        >/dev/null 2>&1; do
    i=$((i + 1))
    if [ "$i" -gt 120 ]; then docker logs "$NAME" | tail -40; exit 1; fi
    sleep 2
done
docker exec "$NAME" /opt/keycloak/bin/kc.sh --version | head -1

SAKURA_KEYCLOAK_URL="https://localhost:$PORT" SAKURA_KEYCLOAK_CA="$WORK/cert.pem" \
SAKURA_KEYCLOAK_ADMIN=admin SAKURA_KEYCLOAK_ADMIN_PASSWORD="$ADMIN_PASSWORD" \
    "$PYTHON" -W ignore -m unittest tests_web.test_keycloak_live -v
