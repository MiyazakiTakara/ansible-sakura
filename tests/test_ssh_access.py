import base64
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch, MagicMock

import sakura_console as core
import sakura_ssh_access as access
import sakura_server_cli as server
import sakura_cli as cli

spec = importlib.util.spec_from_file_location("access_inventory", core.REPO / "sakura-inventory.py")
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)

BASE = "[ubuntu]\n[oracle_linux]\n[test]\n[production]\n[linux:children]\nubuntu\noracle_linux\n"
CIPHER = "$ANSIBLE_VAULT;1.1;AES256\n123456\n"


class AccessTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.inv = self.root / "inventory.ini"
        self.inv.write_text(BASE)
        for k, v in (("ROOT", self.root), ("INV", self.inv)):
            p = patch.object(api, k, v)
            p.start()
            self.addCleanup(p.stop)

    def test_unattended_tests_disable_agent_and_connection_reuse(self):
        with patch.object(api, "check_exact_host"), \
             patch.dict(os.environ, {"SSH_AUTH_SOCK": "/tmp/fake", "SSH_AGENT_PID": "123"}), \
             patch.object(api, "ansible_run", side_effect=[
                 subprocess.CompletedProcess([], 0, '{"ping":"pong"}', ""),
                 subprocess.CompletedProcess([], 0, "0\n", "")]) as runner:
            access.test(api, "node", self.inv, CIPHER, Path("/tmp/automation"))
        for call in runner.call_args_list:
            self.assertNotIn("SSH_AUTH_SOCK", call.kwargs["env"])
            self.assertNotIn("SSH_AGENT_PID", call.kwargs["env"])
            args = call.args[0]
            self.assertEqual(args[args.index("--private-key") + 1], "/tmp/automation")
            extra = json.loads(args[-1])
            self.assertIn("IdentityAgent=none", extra["ansible_ssh_args"])
            self.assertIn("ControlPath=none", extra["ansible_ssh_args"])

    def test_failed_automation_blocks_registration(self):
        args = cli.parser().parse_args(["server", "add", "node", "--address", "192.0.2.10",
                    "--user", "admin", "--os", "ubuntu", "--environment", "test", "--confirm", "ADD"])
        with patch.object(server, "verify_ssh", return_value="verified"), \
             patch.object(server, "encrypted_password", return_value=CIPHER), \
             patch.object(api, "verify_effective_connection"), patch.object(api, "check_ping"), \
             patch.object(api, "check_sudo"), \
             patch.object(access, "configured_key", return_value=Path("/tmp/automation")), \
             patch.object(access, "authorize"), \
             patch.object(access, "test", side_effect=ValueError("Automation sudo test failed")), \
             patch.object(api, "save_vault") as vault, patch.object(api, "save") as save:
            with self.assertRaisesRegex(ValueError, "Automation sudo"):
                server.add(api, args, BASE)
            vault.assert_not_called()
            save.assert_not_called()
        self.assertEqual(self.inv.read_text(), BASE)

    def test_unconfigured_key_does_not_authorize_or_claim_success(self):
        with patch.object(access, "configured_key", return_value=None), \
             patch.object(access, "authorize") as authorize, patch.object(access, "test") as test:
            self.assertFalse(access.prepare(api, "node", self.inv, {}, CIPHER))
        authorize.assert_not_called()
        test.assert_not_called()

    def test_repair_refuses_unknown_host_identity(self):
        with patch.object(api, "scanned_key", return_value="untrusted"), \
             patch.object(api, "known_key", return_value=False), patch.object(api, "run") as run:
            with self.assertRaisesRegex(ValueError, "identity"):
                access.authorize(api, {"ansible_host": "192.0.2.10", "ansible_user": "admin"}, Path("/tmp/key"))
        run.assert_not_called()

    def test_status_is_read_only_and_distinguishes_sudo_failure(self):
        with patch.object(access, "configured_key", return_value=Path("/tmp/key")), \
             patch.object(api, "verify_effective_connection"), patch.object(api, "check_ping"), \
             patch.object(api, "saved_ciphertext", return_value=CIPHER), \
             patch.object(api, "check_sudo", side_effect=ValueError), \
             patch.object(access, "authorize") as authorize:
            self.assertEqual(access.status(api, "node", {"attrs": {}}), ("PASS", "FAIL"))
        authorize.assert_not_called()
