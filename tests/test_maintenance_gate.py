import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import sakura_console as core
import sakura_playbooks as pb
import sakura_maintenance_gate as gate
import sakura_report_html as html
from sakura_report_tui import host_detail

HOST = "node"
APP = "nginx-diagnostyka.yml"


def stats(host=HOST):
    return {"type": "stats", "hosts": {host: {"ok": 2, "changed": 0}}}


def measurement(status="OK"):
    return {"task": APP, "rc": 0, "events": [
        stats(), {"type": "operations", "host": HOST, "status": status,
                  "metrics": {"HTTP status": 302}}], "note": ""}


def maintenance(rc=0):
    return {"task": pb.FULL, "rc": rc, "events": [
        stats(), {"type": "maintenance", "host": HOST, "reboot_required": False},
        {"type": "package_delta", "host": HOST, "actual": [], "planned": []}],
        "note": ""}


class GateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "inventory.ini").write_text("[ubuntu]\nnode\n[linux:children]\nubuntu\n")
        (root / "ansible.cfg").write_text("[defaults]\n")
        self.store = core.Store(root)
        self.settings = {"sakura_nginx_url": "https://example.invalid/",
                         "sakura_nginx_services": ["nginx.service"],
                         "sakura_nginx_http_codes": [200, 302]}
        self.plan = ({APP: self.settings}, {})

    def test_plan_requires_explicit_complete_application_settings(self):
        with patch.object(gate.params, "effective_values", return_value={
                **self.settings, "ansible_become_password": "secret-password",
                "sakura_librenms_url": "https://monitor.example.invalid/",
                "sakura_librenms_services": ["nginx.service"]}):
            checks, problems = gate.plan(self.store, HOST)
        self.assertEqual(checks, self.plan[0])
        self.assertIn("sakura_librenms_poller_heartbeat", problems["librenms-diagnostyka.yml"])
        self.assertNotIn("secret-password", repr((checks, problems)))
        with patch.object(gate.params, "effective_values", return_value={
                "sakura_tls_targets": [{"host": "example.invalid", "port": 443}]}):
            checks, problems = gate.plan(self.store, HOST)
        self.assertIn("certyfikaty-audyt.yml", checks)
        self.assertIn("configuration", problems)

    def test_mail_implicit_tls_requires_server_name(self):
        with patch.object(gate.params, "effective_values", return_value={
                "sakura_stalwart_services": ["stalwart-mail.service"],
                "sakura_stalwart_ports": [25, 993]}):
            checks, problems = gate.plan(self.store, HOST)
        self.assertNotIn("stalwart-diagnostyka.yml", checks)
        self.assertIn("sakura_stalwart_tls_host", problems["stalwart-diagnostyka.yml"])

    def test_gate_executes_same_checks_before_and_after(self):
        with patch.object(pb, "manual_scope", return_value={HOST}), \
             patch.object(gate, "plan", return_value=self.plan), \
             patch.object(self.store, "run_one", side_effect=[measurement(), maintenance(), measurement()]) as run:
            report = pb.run_manual(self.store, pb.FULL, HOST, "Apply", [], {HOST}, notify=False)
        self.assertEqual(report["status"], "OK")
        self.assertTrue(report["maintenance_attempted"])
        self.assertEqual([item["phase"] for item in report["application_checks"]], ["Before", "After"])
        self.assertEqual([c.kwargs["playbook"] for c in run.call_args_list], [APP, pb.FULL, APP])
        self.assertEqual(len(self.store.reports()), 1)
        hosts, tasks = html.collect(report)
        for output in (core.render(report), html.report_html(report),
                       host_detail(HOST, hosts[HOST], tasks)):
            self.assertIn("Before | " + APP + ": OK", output)
            self.assertIn("After | " + APP + ": OK", output)
            self.assertIn("HTTP status: 302", output)

    def test_non_ok_preflight_never_reaches_apply(self):
        for state in ("WARNING", "UNKNOWN", "NA", "ERROR"):
            with self.subTest(state=state), \
                 patch.object(pb, "manual_scope", return_value={HOST}), \
                 patch.object(gate, "plan", return_value=self.plan), \
                 patch.object(self.store, "run_one", return_value=measurement(state)) as run:
                report = pb.run_manual(self.store, pb.FULL, HOST, "Apply", [], {HOST}, save=False)
                self.assertEqual(report["status"], "BŁĄD")
                self.assertFalse(report["maintenance_attempted"])
                self.assertEqual(run.call_count, 1)
                self.assertEqual(run.call_args.kwargs["playbook"], APP)

    def test_missing_configuration_blocks_without_remote_maintenance(self):
        with patch.object(pb, "manual_scope", return_value={HOST}), \
             patch.object(gate, "plan", return_value=({}, {"configuration": "No complete application diagnostic configured"})), \
             patch.object(self.store, "run_one") as run:
            report = pb.run_manual(self.store, pb.FULL, HOST, "Apply", [], {HOST}, save=False)
        run.assert_not_called()
        self.assertEqual(report["status"], "BŁĄD")
        self.assertFalse(report["maintenance_attempted"])

    def test_after_failure_marks_report_and_host_error(self):
        for rc in (0, 1):
            with self.subTest(rc=rc), \
                 patch.object(pb, "manual_scope", return_value={HOST}), \
                 patch.object(gate, "plan", return_value=self.plan), \
                 patch.object(self.store, "run_one", side_effect=[measurement(), maintenance(rc), measurement("ERROR")]) as run:
                report = pb.run_manual(self.store, pb.FULL, HOST, "Apply", [], {HOST}, save=False)
                self.assertEqual(run.call_count, 3)
                self.assertEqual(report["status"], "BŁĄD")
                self.assertTrue(report["maintenance_attempted"])
                rows, tasks = html.collect(report)
                self.assertEqual(html.row_issues(rows[HOST], tasks)[0], 0)

    def test_timeout_does_not_run_more_checks(self):
        with patch.object(pb, "manual_scope", return_value={HOST}), \
             patch.object(gate, "plan", return_value=self.plan), \
             patch.object(self.store, "run_one", side_effect=[measurement(), maintenance(124)]) as run:
            report = pb.run_manual(self.store, pb.FULL, HOST, "Apply", [], {HOST}, save=False)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(report["status"], "BŁĄD")
        self.assertEqual(report["application_checks"][-1]["phase"], "After")
        self.assertEqual(report["application_checks"][-1]["status"], "UNKNOWN")

    def test_changed_settings_and_multiple_hosts_block_apply(self):
        with patch.object(pb, "manual_scope", return_value={HOST}), \
             patch.object(gate, "plan", side_effect=[self.plan, ({}, {})]), \
             patch.object(self.store, "run_one", return_value=measurement()) as run:
            report = pb.run_manual(self.store, pb.FULL, HOST, "Apply", [], {HOST}, save=False)
        self.assertFalse(report["maintenance_attempted"])
        self.assertEqual(run.call_count, 1)
        with patch.object(pb, "manual_scope", return_value={HOST, "other"}), \
             patch.object(self.store, "run_one") as run:
            report = pb.run_manual(self.store, pb.FULL, "ubuntu", "Apply", [], {HOST, "other"}, save=False)
        run.assert_not_called()
        self.assertIn("one host", report["runs"][0]["note"])

    def test_preflight_has_no_maintenance_no_mail_no_history(self):
        import sakura_cli as cli
        with patch.object(cli, "target_hosts", return_value={HOST}), \
             patch.object(cli, "group_hosts", return_value={HOST}), \
             patch.object(pb, "manual_scope", return_value={HOST}), \
             patch.object(gate, "plan", return_value=self.plan), \
             patch.object(self.store, "run_one", return_value=measurement()) as run, \
             patch.object(core, "send_mail") as mail, contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(gate.preflight(self.store, "linux"), 0)
        self.assertIn("READY", output.getvalue())
        self.assertEqual(run.call_args.kwargs["playbook"], APP)
        self.assertEqual(self.store.reports(), [])
        mail.assert_not_called()
