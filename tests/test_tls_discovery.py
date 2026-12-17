"""Tests for the read-only, static TLS configuration discovery."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml
import sakura_report_registry as registry


class TlsDiscoveryTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "playbooks" / "certyfikaty-discover.yml"
        play = yaml.safe_load(path.read_text())[0]
        task = play["tasks"][0]
        self.assertIs(task["changed_when"], False)
        self.assertIs(task["no_log"], True)
        self.ns = {"__name__": "tls_discovery_test"}
        exec(compile(task["ansible.builtin.command"]["argv"][-1], str(path), "exec"), self.ns)

    def verify_contract(self, result):
        event = {"type": "operations", "host": "node", **result}
        self.assertTrue(registry.validate_operation("certyfikaty-discover.yml", event), result)

    def test_static_parsing(self):
        config = 'server { server_name example.invalid; ssl_certificate "/etc/tls/site.crt"; # secret\n ssl_certificate_key /etc/tls/site.key; }'
        found = [(name, args) for _, name, args in self.ns["parse_config"](config, "nginx")]
        self.assertEqual(found, [
            ("server_name", ["example.invalid"]),
            ("ssl_certificate", ["/etc/tls/site.crt"]),
            ("ssl_certificate_key", ["/etc/tls/site.key"]),
        ])

    def test_no_static_references_is_not_a_pass(self):
        with patch.dict(self.ns, {"config_paths": lambda *args: ([], False),
                                  "run": lambda *args, **kwargs: (0, "")}):
            result = self.ns["collect"]()
        self.assertEqual(result["status"], "NA")
        self.verify_contract(result)

    def test_special_files_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "fifo"
            os.mkfifo(path)
            fields, days = self.ns["cert_metadata"](path)
        self.assertIsNone(days)
        self.assertEqual(fields, ["unreadable, missing or unsupported"])

    def test_long_report_rows_are_bounded(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "nginx.conf"
            config.write_text("ssl_certificate /etc/tls/site.crt;")
            with patch.dict(self.ns, {
                "run": lambda *args, **kwargs: (0, ""),
                "config_paths": lambda root, dirs: ([config] if root.name == "nginx.conf" else [], False),
                "cert_metadata": lambda path: (["subject: " + "x" * 800], 90),
            }):
                result = self.ns["collect"]()
        self.assertEqual(result["status"], "WARNING")
        rows = result["metrics"]["Public server certificate metadata (on disk)"]
        self.assertEqual(len(rows[0]), 350)
        self.assertTrue(rows[0].endswith(" (truncated)"))
        self.verify_contract(result)

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL required")
    def test_public_certificate_only_and_dynamic_reference(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            key, cert, mixed = (folder / name for name in ("site.key", "site.crt", "mixed.pem"))
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "60",
                 "-keyout", str(key), "-out", str(cert), "-subj", "/CN=example.invalid/O=Test University",
                 "-addext", "subjectAltName=DNS:example.invalid"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            mixed.write_bytes(key.read_bytes() + cert.read_bytes())
            apache = folder / "site.conf"
            apache.write_text(
                f"ServerName example.invalid\nSSLCertificateFile {mixed}\n"
                f"SSLCertificateKeyFile {key}\n# secret-marker-one\n"
            )
            nginx = folder / "nginx.conf"
            nginx.write_text("ssl_certificate data:$secret-marker-two;\n")
            real_run = self.ns["run"]
            seen = []

            def run(*args, **kwargs):
                if args[0] == "openssl":
                    seen.append(kwargs["data"])
                    return real_run(*args, **kwargs)
                return 0, ""

            with patch.dict(self.ns, {
                "run": run,
                "config_paths": lambda root, dirs: ([nginx] if root.name == "nginx.conf" else [apache], False),
            }):
                result = self.ns["collect"]()
            self.assertEqual(result["status"], "UNKNOWN")
            self.verify_contract(result)
            self.assertTrue(seen)
            for data in seen:
                self.assertIn(b"BEGIN CERTIFICATE", data)
                self.assertNotIn(b"PRIVATE KEY", data)
            output = json.dumps(result)
            self.assertNotIn("secret-marker", output)
            self.assertNotIn("PRIVATE KEY", output)
            self.assertIn("key path only", output)
            self.assertIn("example.invalid", output)
            self.assertIn("days remaining", output)
            self.assertIn("Fingerprint", output)
            self.assertIn("unresolved", output)


if __name__ == "__main__":
    unittest.main()
