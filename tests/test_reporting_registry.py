import json
from pathlib import Path
import unittest

import sakura_report_registry as registry
import sakura_report_html as html
import sakura_jobs as jobs
import sakura_cli as cli


def event(metrics, status="OK"):
    return {"type": "operations", "host": "node", "status": status, "metrics": metrics}


class RegistryTests(unittest.TestCase):
    def test_complete_repository_registry_and_unchanged_permissions(self):
        files = {p.name for p in (Path(__file__).resolve().parents[1] / "playbooks").glob("*.yml")}
        self.assertEqual(set(registry.CHECKS), files)
        self.assertEqual(set(registry.CHECKS), cli.EXPECTED)
        self.assertEqual(len(registry.OPERATIONS_READ_ONLY), 28)
        self.assertEqual(len(registry.OPERATIONS_CONTROLLED), 7)
        self.assertEqual(set(jobs.REVIEWED_REPORTS), {
            "diagnostyka-rozszerzona.yml", "journal-audyt.yml", "oom-audyt.yml",
            "systemd-audyt.yml", "ssh-audyt.yml", "sudo-audyt.yml", "porty-audyt.yml",
            "wazuh-agent-audyt.yml", "certyfikaty-audyt.yml", "nginx-diagnostyka.yml",
            "mysql-diagnostyka.yml", "wazuh-diagnostyka.yml", "glpi-diagnostyka.yml"})
        self.assertEqual(html.OPERATIONS_TASKS,
                         registry.OPERATIONS_READ_ONLY | registry.OPERATIONS_CONTROLLED)
        for name in jobs.REVIEWED_REPORTS:
            self.assertFalse(registry.CHECKS[name].controlled)

    def test_oom_contract(self):
        correct = {"OOM kills last 24h": 0, "Victims": []}
        self.assertTrue(registry.validate_operation("oom-audyt.yml", event(correct)))
        for bad in ({"OOM kills last 24h": True, "Victims": []},
                    {"OOM kills last 24h": -1, "Victims": []},
                    {"OOM kills last 24h": 0}, {},
                    dict(correct, password="syntheticSecret"),
                    dict(correct, Victims=[1])):
            self.assertFalse(registry.validate_operation("oom-audyt.yml", event(bad)))
        self.assertTrue(registry.validate_operation("oom-audyt.yml", event({}, "UNKNOWN")))

    def test_dynamic_fields_and_types(self):
        cases = [
            ("certyfikaty-audyt.yml", {"example.invalid:443 days remaining": -1}, "ERROR"),
            ("mount-audyt.yml", {"/mnt/backup": "Accessible"}, "OK"),
            ("systemd-audyt.yml", {"Failed services": [], "Expected timers configured": 1,
                                  "Service apt-daily.timer": "active"}, "OK"),
            ("nginx-diagnostyka.yml", {"HTTP status": 302, "Configuration syntax": "OK",
                                      "Service nginx.service": "active"}, "OK"),
            ("librenms-diagnostyka.yml", {"HTTP status": 302, "Poller heartbeat":
                                         "Successful-run marker not configured"}, "UNKNOWN"),
            ("stalwart-diagnostyka.yml", {"Service stalwart-mail.service": "active",
                                          "Mail port 993": "TLS verified and greeting OK",
                                          "Scope": "Local greetings only, no login, delivery or STARTTLS test"}, "OK"),
            ("php-diagnostyka.yml", {"Syntax php8.5-fpm": "OK", "Configured pools php8.5-fpm": ["www"],
                                     "Service php8.5-fpm.service": "active", "Scope": "Syntax only"}, "OK"),
            ("infrastruktura-discover.yml", {"Detected service units": ["cron.service"],
              "Listening TCP ports": [22, 443], "Candidate web names": ["example.invalid"],
              "Scope": "Installed units and listeners"}, "OK"),
            ("aktualizacje-dnf.yml", {"Mode": "Preview", "Available candidate count": 0,
                                    "Candidates": [], "Result": "Available updates only"}, "OK"),
        ]
        for name, metrics, status in cases:
            with self.subTest(name=name):
                self.assertTrue(registry.validate_operation(name, event(metrics, status)))
        self.assertFalse(registry.validate_operation("nginx-diagnostyka.yml",
                         event({"HTTP status": 999, "Configuration syntax": "OK"})))
        self.assertFalse(registry.validate_operation("infrastruktura-discover.yml",
                         event({"Listening TCP ports": [True]}, "UNKNOWN")))

    def test_wrong_producer_and_rejected_payload_never_returned(self):
        good = event({"OOM kills last 24h": 0, "Victims": []})
        bad = event({"OOM kills last 24h": 0, "Victims": [], "token": "syntheticSecret"})
        stats = {"type": "stats", "hosts": {"node": {"ok": 2}}}
        accepted, rejected = registry.adapt_events("oom-audyt.yml", [good, bad, stats])
        self.assertEqual(rejected, 1)
        self.assertEqual(accepted, [good, stats])
        self.assertNotIn("syntheticSecret", json.dumps(accepted))
        self.assertFalse(registry.validate_operation("journal-audyt.yml", good))
        self.assertFalse(registry.validate_operation("custom.yml", good))
        self.assertFalse(registry.validate_operation("oom-audyt.yml", dict(good, status=[])))
        self.assertEqual(registry.adapt_events("diagnostyka.yml", [stats]), ([stats], 0))

    def test_future_heartbeat_remains_unknown_not_discarded(self):
        for app, label in (("librenms", "Poller"), ("moodle", "Cron")):
            value = {"HTTP status": 302, label + " heartbeat age seconds": -10,
                     label + " heartbeat maximum age seconds": 900}
            self.assertTrue(registry.validate_operation(app + "-diagnostyka.yml",
                                                        event(value, "UNKNOWN")))
