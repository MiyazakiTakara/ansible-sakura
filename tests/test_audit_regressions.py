"""Regression tests for live audit findings, using fake package and sudo output."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import yaml
import sakura_console as core


def execute(filename, responses, texts=None, exists=False, backend="dpkg-query"):
    play, = yaml.safe_load((core.REPO / "playbooks" / filename).read_text())
    script = play["tasks"][0]["ansible.builtin.command"]["argv"][-1]
    output = io.StringIO()
    texts = texts or {}

    def command(args, **kwargs):
        key = tuple(args)
        response = responses[key]
        if isinstance(response, Exception):
            raise response
        rc, stdout, stderr = response
        return subprocess.CompletedProcess(args, rc, stdout, stderr)

    def read(path, *args, **kwargs):
        if str(path) not in texts:
            raise FileNotFoundError(str(path))
        return texts[str(path)]

    with patch("subprocess.run", side_effect=command) as run, \
         patch("shutil.which", side_effect=lambda name: name if name == backend else None), \
         patch.object(Path, "read_text", read), \
         patch.object(Path, "exists", return_value=exists), \
         patch("sys.stdin", io.StringIO("{}")), contextlib.redirect_stdout(output):
        exec(compile(script, filename, "exec"), {})
    return json.loads(output.getvalue()), [tuple(c.args[0]) for c in run.call_args_list]


class AuditRegressionTests(unittest.TestCase):
    def package(self, name):
        return ("dpkg-query", "-W", "-f=\x24{db:Status-Status}\t\x24{Version}", name)

    def test_manager_is_not_agent(self):
        result, calls = execute("wazuh-agent-audyt.yml", {
            self.package("wazuh-agent"): (1, "", "dpkg-query: no packages found matching wazuh-agent"),
            self.package("wazuh-manager"): (0, "installed\t4.14.7-1", ""),
        }, exists=True)
        self.assertEqual(result["status"], "NA")
        self.assertEqual(result["metrics"]["Role"], "Manager")
        self.assertEqual(len(calls), 2)

    def test_actual_agent_failure_is_not_hidden(self):
        result, calls = execute("wazuh-agent-audyt.yml", {
            self.package("wazuh-agent"): (0, "installed\t4.14.2-1", ""),
            self.package("wazuh-manager"): (1, "", "dpkg-query: no packages found matching wazuh-manager"),
            ("systemctl", "is-active", "wazuh-agent.service"): (3, "failed\n", ""),
        })
        self.assertEqual(result["status"], "ERROR")
        self.assertEqual(result["metrics"]["Agent version"], "4.14.2-1")
        self.assertEqual(result["metrics"]["Manager connection"], "Unavailable")

    def test_healthy_agent(self):
        result, _ = execute("wazuh-agent-audyt.yml", {
            self.package("wazuh-agent"): (0, "installed\t4.14.7-1", ""),
            self.package("wazuh-manager"): (1, "", "dpkg-query: no packages found matching wazuh-manager"),
            ("systemctl", "is-active", "wazuh-agent.service"): (0, "active\n", ""),
        }, texts={"/var/ossec/var/run/wazuh-agentd.state": "status='connected'\n"})
        self.assertEqual(result["status"], "OK")

    def test_residual_agent_and_missing_packages(self):
        responses = {
            self.package("wazuh-agent"): (0, "config-files\t4.14.2-1", ""),
            self.package("wazuh-manager"): (1, "", "dpkg-query: no packages found matching wazuh-manager"),
        }
        result, _ = execute("wazuh-agent-audyt.yml", responses)
        self.assertEqual(result["status"], "NA")
        result, _ = execute("wazuh-agent-audyt.yml", responses, exists=True)
        self.assertEqual(result["status"], "UNKNOWN")

    def test_rpm_manager(self):
        result, calls = execute("wazuh-agent-audyt.yml", {
            ("rpm", "-q", "--qf", "%{VERSION}-%{RELEASE}", "wazuh-agent"):
                (1, "package wazuh-agent is not installed", ""),
            ("rpm", "-q", "--qf", "%{VERSION}-%{RELEASE}", "wazuh-manager"):
                (0, "4.14.7-1", ""),
        }, exists=True, backend="rpm")
        self.assertEqual(result["status"], "NA")
        self.assertEqual(result["metrics"]["Role"], "Manager")
        self.assertEqual(len(calls), 2)

    def test_sudo_explicit_denial_both_exit_codes_and_policy_error(self):
        passwd = (
            "root:x:0:0:root:/root:/bin/bash\n"
            "admin:x:1000:1000::/home/admin:/bin/bash\n"
            "sync:x:4:65534::/bin:/bin/sync\n"
            "service:x:1001:1001::/home/service:/bin/bash\n"
            "unknown:x:1002:1002::/home/unknown:/bin/bash\n"
            "disabled:x:1003:1003::/var/empty:/usr/sbin/nologin\n")
        responses = {
            ("sudo", "-n", "-l", "-U", "admin"): (0, "User admin may run the following commands on test:\n(root) ALL\n", ""),
            ("sudo", "-n", "-l", "-U", "sync"): (0, "User sync is not allowed to run sudo on test.\n", ""),
            ("sudo", "-n", "-l", "-U", "service"): (1, "", "User service is not allowed to run sudo on test.\n"),
            ("sudo", "-n", "-l", "-U", "unknown"): (1, "", "sudo: unable to initialize policy plugin"),
        }
        result, calls = execute("sudo-audyt.yml", responses, texts={"/etc/passwd": passwd})
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(result["metrics"]["Local interactive accounts with sudo rules"], ["admin"])
        self.assertEqual(result["metrics"]["Accounts explicitly denied sudo"], ["sync", "service"])
        self.assertEqual(result["metrics"]["Unresolved accounts"], ["unknown"])
        self.assertEqual(len(calls), 4)
        self.assertNotIn("(root) ALL", json.dumps(result))
        self.assertNotIn("policy plugin", json.dumps(result))

    def test_sudo_clean_denial(self):
        result, _ = execute("sudo-audyt.yml", {
            ("sudo", "-n", "-l", "-U", "sync"): (0, "User sync is not allowed to run sudo on test.", ""),
        }, texts={"/etc/passwd": "root:x:0:0::/root:/bin/bash\nsync:x:4:65534::/bin:/bin/sync\n"})
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["metrics"]["Unresolved accounts"], [])
