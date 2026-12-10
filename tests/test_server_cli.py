import contextlib
import importlib.util
import io
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import sakura_console as core
import sakura_cli as cli
import sakura_server_cli as server
import sakura_completion as completion
import sakura_jobs as jobs

spec = importlib.util.spec_from_file_location("inventory_server_test", core.REPO / "sakura-inventory.py")
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)

BASE = "[ubuntu]\n[oracle_linux]\n[test]\n[production]\n[linux:children]\nubuntu\noracle_linux\n"
CIPHER = "$ANSIBLE_VAULT;1.1;AES256\n123456\n"


class ServerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.inv = self.root / "inventory.ini"
        self.inv.write_text(BASE)
        (self.root / "ansible.cfg").write_text("[defaults]\n")
        for key, value in (("ROOT", self.root), ("INV", self.inv), ("MASTER", None)):
            p = patch.object(api, key, value)
            p.start()
            self.addCleanup(p.stop)
        self.store = core.Store(self.root)

    def cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = cli.main(self.root, api, list(args))
        return rc, out.getvalue()

    def node(self):
        self.inv.write_text(api.insert(BASE, "node", {
            "ansible_host": "192.0.2.10", "ansible_user": "admin"}, ["ubuntu", "test"]))

    def test_add_verified_and_failure_rollback(self):
        args = ["server", "add", "node", "--address", "192.0.2.10", "--user", "admin",
                "--os", "ubuntu", "--environment", "test", "--confirm", "ADD"]
        with patch.object(server, "verify_ssh") as ssh, \
             patch.object(server, "encrypted_password", return_value=CIPHER), \
             patch.object(api, "verify_effective_connection"), \
             patch.object(api, "check_ping"), patch.object(api, "check_sudo") as sudo, \
             patch.object(api, "save", side_effect=lambda old, new: self.inv.write_text(new)):
            self.assertEqual(self.cli(*args)[0], 0)
            ssh.assert_called_once()
            sudo.assert_called_once()
        self.assertIn("node", api.load()[2])
        self.assertEqual(api.saved_ciphertext("node"), CIPHER)
        with patch.object(server, "verify_ssh"), \
             patch.object(server, "encrypted_password", return_value=CIPHER), \
             patch.object(api, "verify_effective_connection"), \
             patch.object(api, "check_ping"), patch.object(api, "check_sudo"), \
             patch.object(api, "save", side_effect=ValueError("validation failed")):
            other = ["other" if arg == "node" else "192.0.2.11" if arg == "192.0.2.10" else arg for arg in args]
            with self.assertRaises(ValueError):
                self.cli(*other)
        self.assertFalse(api.vault_path("other").exists())
        self.assertNotIn("other", api.load()[2])

    def test_unknown_key_requires_trusted_fingerprint(self):
        attrs = {"ansible_host": "192.0.2.10", "ansible_user": "admin"}
        with patch.object(api, "scanned_key", return_value="key"), \
             patch.object(api, "known_key", return_value=False), \
             patch.object(api, "fingerprint", return_value="SHA256:expected"), \
             patch.object(api, "ssh_verify") as verify:
            for value in (None, "SHA256:wrong"):
                with self.assertRaises(ValueError):
                    server.verify_ssh(api, attrs, value)
            verify.assert_not_called()
            server.verify_ssh(api, attrs, "SHA256:expected")
            verify.assert_called_once_with("192.0.2.10", "admin", "key", 22)

    def test_remove_preserves_host_vars_and_blocks_saved_schedule(self):
        self.node()
        vault = api.save_vault("node", CIPHER)
        job = {"id": "0123456789ab", "name": "Node check", "task": "health",
               "target": "node", "frequency": "daily", "time": "07:00"}
        jobs.save_job(self.store, job)
        with patch.object(api, "save") as save:
            with self.assertRaisesRegex(ValueError, "schedule"):
                self.cli("server", "remove", "node", "--confirm", "REMOVE")
            save.assert_not_called()
        jobs.job_path(self.store, job["id"]).unlink()
        with patch.object(api, "save", side_effect=lambda old, new: self.inv.write_text(new)):
            self.assertEqual(self.cli("server", "remove", "node", "--confirm", "REMOVE")[0], 0)
        self.assertEqual(vault.read_text(), CIPHER)
        self.assertNotIn("node", api.load()[2])
        with self.assertRaisesRegex(ValueError, "host_vars"):
            server.fresh_alias(api, "node")

    def test_rename_keeps_parameters_and_scope(self):
        self.node()
        vault = api.save_vault("node", CIPHER)
        (vault.parent / "other.json").write_text('{"sakura_disk_paths":["/"]}')
        with patch.object(server, "unlock"), \
             patch.object(api, "save", side_effect=lambda old, new: self.inv.write_text(new)):
            self.assertEqual(self.cli("server", "edit", "node", "--name", "renamed", "--confirm", "EDIT")[0], 0)
        self.assertEqual(api.saved_ciphertext("renamed"), CIPHER)
        self.assertTrue((api.vault_path("renamed").parent / "other.json").exists())
        self.assertNotIn("node", api.load()[2])

    def test_connection_edit_failed_sudo_leaves_original(self):
        self.node()
        api.save_vault("node", CIPHER)
        old = self.inv.read_text()
        with patch.object(server, "unlock"), patch.object(server, "verify_ssh"), \
             patch.object(server, "password", return_value="test-only"), \
             patch.object(api, "encrypt_password", return_value=CIPHER), \
             patch.object(api, "verify_effective_connection"), patch.object(api, "check_ping"), \
             patch.object(api, "check_sudo", side_effect=ValueError("sudo failure")), \
             patch.object(api, "save") as save:
            with self.assertRaises(ValueError):
                self.cli("server", "edit", "node", "--address", "192.0.2.11", "--confirm", "EDIT")
            save.assert_not_called()
        self.assertEqual(self.inv.read_text(), old)
        self.assertEqual(api.saved_ciphertext("node"), CIPHER)

    def test_show_does_not_print_other_inventory_variables(self):
        self.node()
        self.inv.write_text(self.inv.read_text().replace("ansible_user=admin", "ansible_user=admin secret_example=never-display"))
        rc, output = self.cli("server", "show", "node")
        self.assertEqual(rc, 0)
        self.assertIn("192.0.2.10", output)
        self.assertNotIn("never-display", output)

    def test_completion_commands_targets_and_parameters(self):
        self.node()
        p = cli.parser()
        self.assertIn("server", completion.candidates(self.root, api, p, ["sakura", ""], 1))
        self.assertIn("edit", completion.candidates(self.root, api, p, ["sakura", "server", ""], 2))
        self.assertEqual(completion.candidates(self.root, api, p, ["sakura", "server", "show", ""], 3), ["node"])
        self.assertIn("linux", completion.candidates(self.root, api, p, ["sakura", "check", "--target", ""], 3))
        self.assertIn("sakura_glpi_url", completion.candidates(self.root, api, p, ["sakura", "config", "set", "node", ""], 4))
        self.assertNotIn("aktualizacje-instalacja.yml", completion.candidates(
            self.root, api, p, ["sakura", "createtask", "--playbook", ""], 3))
        self.assertEqual(self.cli("__complete", "1", "sakura", "serv")[1].splitlines(), ["server", "servers"])

    @unittest.skipUnless(shutil.which("bash"), "Bash unavailable")
    def test_completion_script_is_valid_bash(self):
        script = self.cli("completion", "bash")[1]
        result = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
