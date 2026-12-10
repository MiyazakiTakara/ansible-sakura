import contextlib
import io
import json
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch

import sakura_cli as cli
import sakura_console as core
import sakura_parameters as params


class ParameterTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "inventory.ini").write_text("[ubuntu]\nnode\nother\n[linux:children]\nubuntu\n")
        (self.root / "ansible.cfg").write_text("[defaults]\n")
        self.store = core.Store(self.root)

    def test_examples_are_valid_and_keys_are_used(self):
        for key, (_, kind, example) in params.FIELDS.items():
            with self.subTest(key=key):
                params.decode(key, example)
        for filename, keys in params.PLAYBOOK_FIELDS.items():
            source = (core.REPO / "playbooks" / filename).read_text()
            for key in keys:
                self.assertIn(key + " | default", source)

    def test_rejects_secrets_templates_and_invalid_parameters(self):
        for key, value in (
            ("ansible_become_password", "secret"),
            ("allow_production", True),
            ("sakura_apply", True),
            ("sakura_glpi_url", "https://user:password@example.invalid/"),
            ("sakura_glpi_url", "https://example.invalid/?token=secret"),
            ("sakura_glpi_url", "https://example.invalid/{{ variable }}"),
            ("sakura_glpi_url", "file:///etc/passwd"),
            ("sakura_glpi_http_codes", [True]),
            ("sakura_glpi_http_codes", []),
            ("sakura_tls_targets", [{"host": "example.invalid", "port": 0}]),
            ("sakura_tls_targets", [{"host": "a/b", "port": 443}]),
            ("sakura_backup_dir", "/var/backups/../etc"),
            ("sakura_backup_dir", "/var/backups/foo@bar"),
            ("sakura_backup_paths", ["/etc/../root"]),
            ("sakura_config_sha256", {"/etc/ssh/sshd_config": "not-a-hash"}),
            ("sakura_expected_timers", ["ssh.service"]),
            ("sakura_service_unit", "nginx.service; id"),
            ("sakura_journal_retention_days", 1),
            ("sakura_old_kernel_releases", ["*"]),
        ):
            with self.subTest(key=key, value=value):
                with self.assertRaises(ValueError):
                    params.validate(key, value)
        self.assertIn("hidden", params.display_value("sakura_glpi_url", "https://example.invalid/?token=secret"))

    def test_no_write_to_unknown_host_or_symlink(self):
        with patch.object(params, "inventory_targets", return_value=(["linux"], ["node"])):
            with self.assertRaises(ValueError):
                params.set_values(self.store, "linux", {"sakura_glpi_url": "https://example.invalid/"})
            with self.assertRaises(ValueError):
                params.set_values(self.store, "../node", {"sakura_glpi_url": "https://example.invalid/"})
            self.assertFalse((self.root / "host_vars").exists())
            other = self.root / "outside"
            other.mkdir()
            (self.root / "host_vars").symlink_to(other, target_is_directory=True)
            with self.assertRaises(ValueError):
                params.set_values(self.store, "node", {"sakura_glpi_url": "https://example.invalid/"})
            self.assertEqual(list(other.iterdir()), [])

    def test_refuses_standalone_host_vars(self):
        directory = self.root / "host_vars"
        directory.mkdir(mode=0o700)
        original = directory / "node.yml"
        original.write_text("ansible_user: existing\n")
        with patch.object(params, "inventory_targets", return_value=(["linux"], ["node"])), \
             patch.object(params, "effective_values", return_value={"ansible_user": "existing"}):
            with self.assertRaises(ValueError):
                params.set_values(self.store, "node", {"sakura_glpi_url": "https://example.invalid/"})
        self.assertEqual(original.read_text(), "ansible_user: existing\n")
        self.assertFalse((directory / "node").exists())

    def test_rollback_new_file_when_overridden(self):
        with patch.object(params, "inventory_targets", return_value=(["linux"], ["node"])), \
             patch.object(params, "effective_values", side_effect=[{}, {"sakura_glpi_url": "https://other.invalid/"}]):
            with self.assertRaises(ValueError):
                params.set_values(self.store, "node", {"sakura_glpi_url": "https://example.invalid/"})
        self.assertFalse(params.managed_path(self.store, "node").exists())

    def test_rollback_existing_file_preserves_unrelated_settings(self):
        path = params.managed_path(self.store, "node", create=True)
        old = {"sakura_glpi_url": "https://old.invalid/"}
        core.atomic_json(path, old)
        before = {**old, "ansible_user": "existing"}
        after = {"sakura_glpi_url": "https://new.invalid/", "ansible_user": "changed"}
        with patch.object(params, "inventory_targets", return_value=(["linux"], ["node"])), \
             patch.object(params, "effective_values", side_effect=[before, after]):
            with self.assertRaises(ValueError):
                params.set_values(self.store, "node", {"sakura_glpi_url": "https://new.invalid/"})
        self.assertEqual(json.loads(path.read_text()), old)
        backups = list((self.store.base / "parameter-backups").glob("*.json"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads(backups[0].read_text()), old)

    def test_concurrent_editor_is_rejected(self):
        path = params.managed_path(self.store, "node", create=True)
        old = {"sakura_glpi_url": "https://old.invalid/"}
        core.atomic_json(path, old)
        with patch.object(params, "inventory_targets", return_value=(["linux"], ["node"])):
            with self.assertRaises(ValueError):
                params.set_values(self.store, "node", {"sakura_glpi_url": "https://new.invalid/"}, expected={})
        self.assertEqual(json.loads(path.read_text()), old)

    @unittest.skipUnless(shutil.which("ansible-inventory"), "Ansible not installed")
    def test_real_inventory_roundtrip_and_existing_host_vars(self):
        directory = self.root / "host_vars" / "node"
        directory.mkdir(parents=True, mode=0o700)
        original = directory / "existing.yml"
        original.write_text("ansible_user: example\nexample_other_variable: keep\n")
        other = self.root / "group_vars"
        other.mkdir()
        (other / "linux.yml").write_text("sakura_glpi_http_codes: [200]\n")
        key = "sakura_glpi_url"
        value = "https://example.invalid/"
        self.assertEqual(params.set_values(self.store, "node", {key: value, "sakura_glpi_http_codes": [200, 302]}),
                         {key: value, "sakura_glpi_http_codes": [200, 302]})
        path = directory / params.FILENAME
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        managed, effective = params.view(self.store, "node")
        self.assertEqual(effective[key], value)
        self.assertEqual(effective["sakura_glpi_http_codes"], [200, 302])
        self.assertEqual(effective["example_other_variable"], "keep")
        self.assertNotIn(key, params.effective_values(self.store, "other"))
        self.assertEqual(original.read_text(), "ansible_user: example\nexample_other_variable: keep\n")
        params.set_values(self.store, "node", remove=["sakura_glpi_http_codes"])
        self.assertEqual(params.effective_values(self.store, "node")["sakura_glpi_http_codes"], [200])
        with self.assertRaises(ValueError):
            params.set_values(self.store, "node", remove=["sakura_glpi_http_codes"])
        self.assertIn(key, params.managed_values(self.store, "node"))

    def test_cli_writes_use_validated_values_and_list_does_not_show_values(self):
        with patch.object(params, "set_values") as save, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(self.root, None, ["config", "set", "node",
                "sakura_glpi_http_codes", "[200,302]"]), 0)
            self.assertEqual(save.call_args.args[2], {"sakura_glpi_http_codes": [200, 302]})
            self.assertEqual(cli.main(self.root, None, ["config", "set-many", "node",
                '{"sakura_glpi_url":"https://example.invalid/","sakura_glpi_http_codes":[200]}']), 0)
            self.assertEqual(save.call_args.args[2]["sakura_glpi_url"], "https://example.invalid/")
            self.assertEqual(cli.main(self.root, None, ["config", "reset", "node", "sakura_glpi_url"]), 0)
            self.assertEqual(save.call_args.kwargs["remove"], ["sakura_glpi_url"])
            with self.assertRaises(ValueError):
                cli.main(self.root, None, ["config", "set", "node", "ansible_password", "secret"])
            self.assertEqual(save.call_count, 3)
        output = io.StringIO()
        with patch.object(params, "view", return_value=({}, {
                "sakura_glpi_url": "https://example.invalid/",
                "ansible_become_password": "secret-password",
                "sakura_nginx_url": "https://example.invalid/?token=private-token",
                })), patch.object(cli, "target_hosts", return_value={"node"}), \
                contextlib.redirect_stdout(output):
            cli.main(self.root, None, ["config", "list"])
            self.assertNotIn("https://", output.getvalue())
            cli.main(self.root, None, ["config", "show", "node"])
        self.assertNotIn("secret-password", output.getvalue())
        self.assertNotIn("private-token", output.getvalue())

    def test_ui_set_cancel_and_save(self):
        key = "sakura_glpi_services"
        for confirmed in (False, True):
            with self.subTest(confirmed=confirmed):
                ui = Mock()
                ui.menu.side_effect = [0, 0, 1, 3]
                ui.input.return_value = '["nginx.service"]'
                ui.message.side_effect = [None, confirmed, None] if confirmed else [None, False]
                with patch.object(params, "inventory_targets", return_value=(["linux"], ["node"])), \
                     patch.object(params, "view", return_value=({}, {})), \
                     patch.object(params, "set_values") as save:
                    params.parameters_ui(ui, self.store, "glpi-diagnostyka.yml")
                if confirmed:
                    self.assertEqual(save.call_args.args[2], {key: ["nginx.service"]})
                else:
                    save.assert_not_called()
