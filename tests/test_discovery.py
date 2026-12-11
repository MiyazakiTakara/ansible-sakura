import contextlib
import io
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch, Mock

import yaml
import sakura_console as core
import sakura_discovery as discovery
import sakura_parameters as params
import sakura_cli as cli
import sakura_report_registry as registry


def simulate(filename, cfg, responses, tools=()):
    play, = yaml.safe_load((core.REPO / "playbooks" / filename).read_text())
    program = play["tasks"][0]["ansible.builtin.command"]["argv"][-1]
    result = io.StringIO()

    def run(args, **kwargs):
        rc, output = responses[tuple(args)]
        return subprocess.CompletedProcess(args, rc, output, "")

    with patch("subprocess.run", side_effect=run), \
         patch("shutil.which", side_effect=lambda name: name if name in tools else None), \
         patch("sys.stdin", io.StringIO(json.dumps(cfg))), \
         contextlib.redirect_stdout(result):
        exec(compile(program, filename, "exec"), {})
    measurement = json.loads(result.getvalue())
    assert registry.validate_operation(filename, {"type": "operations", "host": "node", **measurement}), filename
    return measurement


class DiscoveryTests(unittest.TestCase):
    def test_only_missing_parameters_are_suggested(self):
        metrics = {
            "Detected service units": ["nginx.service", "mariadb.service", "php8.5-fpm.service",
                                       "cron.service", "librenms-scheduler.service"],
            "Listening TCP ports": [22, 443, 3306],
            "Candidate web names": ["monitor.example.invalid"],
        }
        candidate, notes = discovery.proposals(metrics, {
            "sakura_nginx_url": "https://existing.invalid/",
            "sakura_tls_targets": [],
            "ansible_become_password": "secret-password",
        })
        self.assertNotIn("sakura_nginx_url", candidate)
        self.assertNotIn("sakura_tls_targets", candidate)
        self.assertEqual(candidate["sakura_mysql_services"], ["mariadb.service"])
        self.assertEqual(candidate["sakura_php_services"], ["php8.5-fpm.service"])
        self.assertEqual(candidate["sakura_cron_services"], ["cron.service"])
        self.assertNotIn("sakura_librenms_poller_heartbeat", candidate)
        self.assertNotIn("secret-password", repr((candidate, notes)))
        params.validate_mapping(candidate)

    def test_multiple_names_and_no_https_never_guess(self):
        for names, ports in ((["a.example.invalid", "b.example.invalid"], [443]),
                             (["a.example.invalid"], [80])):
            candidate, notes = discovery.proposals({
                "Detected service units": ["nginx.service"],
                "Listening TCP ports": ports,
                "Candidate web names": names}, {})
            self.assertNotIn("sakura_nginx_url", candidate)
            self.assertNotIn("sakura_tls_targets", candidate)
            self.assertTrue(notes)

    def test_mail_and_docker_candidates(self):
        candidate, notes = discovery.proposals({
            "Detected service units": ["stalwart-mail.service", "docker.service"],
            "Candidate web names": ["mail.example.invalid"],
            "Listening TCP ports": [25, 143, 443, 465, 587, 993, 3000],
            "Running containers": ["semaphore-app", "database"],
        }, {})
        self.assertEqual(candidate["sakura_stalwart_ports"], [25, 143, 465, 587, 993])
        self.assertEqual(candidate["sakura_stalwart_tls_host"], "mail.example.invalid")
        self.assertEqual(candidate["sakura_docker_containers"], ["database", "semaphore-app"])
        self.assertEqual(candidate["sakura_semaphore_services"], ["docker.service"])
        self.assertNotIn("sakura_semaphore_url", candidate)
        self.assertTrue(notes)

    def test_discovery_uses_existing_runner_without_saving_or_mail(self):
        store = Mock()
        report = {"status": "OK", "runs": [{"task": discovery.PLAYBOOK, "rc": 0,
            "events": [{"type": "stats", "hosts": {"node": {"ok": 2}}},
                       {"type": "operations", "host": "node", "status": "OK", "metrics": {
                           "Detected service units": ["apache2.service"],
                           "Candidate web names": ["site.example.invalid"],
                           "Listening TCP ports": [443]}}]}]}
        output = io.StringIO()
        with patch.object(discovery.pb, "manual_scope", return_value={"node"}), \
             patch.object(discovery.pb, "run_manual", return_value=report) as run, \
             patch.object(params, "effective_values", return_value={}), \
             patch.object(params, "set_values") as save, contextlib.redirect_stdout(output):
            self.assertEqual(discovery.discover(store, "linux"), 0)
            save.assert_not_called()
        self.assertEqual(run.call_args.args[3], "Run report")
        self.assertFalse(run.call_args.kwargs["save"])
        self.assertFalse(run.call_args.kwargs["notify"])
        self.assertIn("sakura config set-many node", output.getvalue())

    def test_partial_discovery_has_no_proposal(self):
        report = {"status": "OSTRZEŻENIE", "runs": [{"task": discovery.PLAYBOOK, "rc": 0,
            "events": [{"type": "stats", "hosts": {"node": {"ok": 2}}},
                       {"type": "operations", "host": "node", "status": "UNKNOWN",
                        "metrics": {"Detected service units": ["apache2.service"]}}]}]}
        output = io.StringIO()
        with patch.object(discovery.pb, "manual_scope", return_value={"node"}), \
             patch.object(discovery.pb, "run_manual", return_value=report), \
             patch.object(params, "effective_values") as effective, contextlib.redirect_stdout(output):
            self.assertEqual(discovery.discover(Mock(), "linux"), 2)
            effective.assert_not_called()
        self.assertNotIn("config set-many", output.getvalue())

    def test_docker_distinguishes_expected_stopped_and_optional_stopped(self):
        records = [
            {"Names": "app", "State": "running", "Status": "Up 3 hours (healthy)",
             "Command": "sensitive argument"},
            {"Names": "old", "State": "exited", "Status": "Exited (0) yesterday"},
        ]
        responses = {
            ("systemctl", "is-active", "docker.service"): (0, "active\n"),
            ("docker", "-H", "unix:///var/run/docker.sock", "ps", "-a", "--format", "{{json .}}"):
                (0, "\n".join(json.dumps(item) for item in records)),
        }
        ok = simulate("docker-diagnostyka.yml", {"containers": ["app"]}, responses, ["docker"])
        self.assertEqual(ok["status"], "OK")
        self.assertNotIn("sensitive argument", json.dumps(ok))
        failed = simulate("docker-diagnostyka.yml", {"containers": ["old", "missing"]}, responses, ["docker"])
        self.assertEqual(failed["status"], "ERROR")
        self.assertEqual(failed["metrics"]["Expected containers missing"], ["missing"])
        self.assertEqual(failed["metrics"]["Expected containers not running"], ["old"])

    def test_discovery_program_collects_only_known_units_and_ports(self):
        responses = {
            ("systemctl", "list-unit-files", "--type=service", "--no-legend", "--no-pager"):
                (0, "nginx.service enabled\ncron.service enabled\nprivate-custom.service enabled\n"),
            ("ss", "-H", "-lnt"): (0, "LISTEN 0 128 0.0.0.0:443 0.0.0.0:*\n"),
        }
        with patch.object(Path, "glob", return_value=[]):
            result = simulate(discovery.PLAYBOOK, {}, responses)
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["metrics"]["Detected service units"], ["cron.service", "nginx.service"])
        self.assertEqual(result["metrics"]["Listening TCP ports"], [443])

    def test_new_app_checks_require_config(self):
        expected = {"apache-diagnostyka.yml", "stalwart-diagnostyka.yml", "semaphore-diagnostyka.yml",
                    "docker-diagnostyka.yml", "php-diagnostyka.yml", "cron-audyt.yml"}
        self.assertTrue(expected <= cli.APPLICATIONS.keys())
        self.assertNotIn(discovery.PLAYBOOK, cli.APPLICATIONS)
        self.assertNotIn(discovery.PLAYBOOK, cli.GENERAL)
