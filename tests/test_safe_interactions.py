"""Regression tests for cancellation and confirmation in the keyboard console."""
import curses
import importlib.util
import sys
import unittest
from unittest.mock import Mock, patch

import sakura_console as core

spec = importlib.util.spec_from_file_location("safe_inventory_test", core.REPO / "sakura-inventory.py")
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)

BASE = "[ubuntu]\nnode ansible_host=192.0.2.10 ansible_user=operator\n[test]\nnode\n[linux:children]\nubuntu\n"
ATTRS = {"ansible_host": "192.0.2.10", "ansible_user": "operator"}


class ConfirmationTests(unittest.TestCase):
    def screen(self, keys, sizes=((24, 80),)):
        ui = object.__new__(api.UI)
        ui.s = Mock()
        ui.focus = curses.A_REVERSE
        ui.put = Mock()
        dimensions = iter(sizes)
        last = sizes[-1]
        ui.frame = Mock(side_effect=lambda *args: next(dimensions, last))
        ui.key = Mock(side_effect=keys)
        return ui

    def test_enter_defaults_to_cancel_and_escape_cancels(self):
        for keys in (["\n"], ["\x1b"], [curses.KEY_RIGHT, "\x1b"]):
            with self.subTest(keys=keys):
                self.assertFalse(self.screen(keys).yes("Remove", "Remove node?"))

    def test_keyboard_confirm_after_review(self):
        for key in (curses.KEY_RIGHT, curses.KEY_LEFT, "\t", curses.KEY_BTAB):
            with self.subTest(key=key):
                self.assertTrue(self.screen([key, "\n"]).yes("Review", "Save changes?"))

    def test_long_context_cannot_be_confirmed_from_first_page(self):
        question = "\n".join("Review line " + str(i) for i in range(30)) + "\nFinal warning"
        ui = self.screen([curses.KEY_RIGHT, "\n"], ((12, 40),))
        self.assertFalse(ui.yes("Review", question))
        ui = self.screen([curses.KEY_END, curses.KEY_RIGHT, "\n"], ((12, 40),))
        self.assertTrue(ui.yes("Review", question))
        self.assertTrue(any("Final warning" in str(c.args[2]) for c in ui.put.call_args_list))

    def test_too_small_terminal_never_confirms(self):
        for size in ((8, 80), (24, 31), (9, 40)):
            with self.subTest(size=size):
                ui = self.screen([curses.KEY_RIGHT, "\n", "\x1b"], (size,))
                self.assertFalse(ui.yes("Review", "Remove node?"))
                self.assertEqual(ui.key.call_count, 3)
        ui = self.screen(["\n", "\x1b"], ((8, 40),))
        self.assertFalse(ui.message("Review", "Run now?", confirm="run"))

    def test_resize_clears_confirmation(self):
        ui = self.screen([curses.KEY_RIGHT, curses.KEY_RESIZE, "\n"],
                         ((24, 80), (24, 80), (12, 40)))
        self.assertFalse(ui.yes("Review", "Save changes?"))

    def test_review_with_enter_requires_end_of_long_body(self):
        ui = self.screen(["\n", curses.KEY_END, "\n"], ((12, 40),))
        self.assertTrue(ui.message("Review execution", "Warning\n" * 25, confirm="run"))
        self.assertEqual(ui.key.call_count, 3)
        self.assertFalse(self.screen(["\x1b"]).message("Review", "Run?", confirm="run"))


class InventoryCancellationTests(unittest.TestCase):
    def test_unknown_fingerprint_review_escape_stops_edit(self):
        ui = Mock()
        ui.message.return_value = False
        with patch.object(api, "scanned_key", return_value="key"), \
             patch.object(api, "known_key", return_value=False), \
             patch.object(api, "fingerprint", return_value="SHA256:example"), \
             patch.object(api, "ssh_verify") as verify:
            with self.assertRaises(api.Cancel):
                api.verify_edit_target(ui, ATTRS)
        ui.input.assert_not_called()
        verify.assert_not_called()

    def test_unknown_fingerprint_review_escape_stops_add(self):
        ui = Mock()
        ui.menu.return_value = 0
        ui.input.side_effect = ["192.0.2.11", "operator"]
        ui.message.return_value = False
        with patch.object(api, "load", return_value=(BASE, {}, {})), \
             patch.object(api, "KEY", Mock()), patch.object(api, "public_key", return_value="public"), \
             patch.object(api, "scanned_key", return_value="key"), \
             patch.object(api, "known_key", return_value=False), \
             patch.object(api, "fingerprint", return_value="SHA256:example"), \
             patch.object(api, "unlock") as unlock, patch.object(api, "register_ssh") as register:
            with self.assertRaises(api.Cancel):
                api.add_ui(ui)
        self.assertEqual(ui.input.call_count, 2)
        unlock.assert_not_called()
        register.assert_not_called()

    def test_cancel_ssh_setup_does_not_authorize_key(self):
        ui = Mock()
        ui.menu.return_value = 0
        ui.input.side_effect = ["192.0.2.11", "operator"]
        ui.yes.return_value = False
        with patch.object(api, "load", return_value=(BASE, {}, {})), \
             patch.object(api, "KEY", Mock()), patch.object(api, "public_key", return_value="public"), \
             patch.object(api, "scanned_key", return_value="key"), \
             patch.object(api, "known_key", return_value=True), \
             patch.object(api, "unlock") as unlock, patch.object(api, "register_ssh") as register:
            with self.assertRaises(api.Cancel):
                api.add_ui(ui)
        unlock.assert_not_called()
        register.assert_not_called()
        self.assertIn("may remain", ui.yes.call_args.args[1])

    def test_cancel_registration_review_does_not_save_or_authorize(self):
        ui = Mock()
        ui.menu.side_effect = [1, 0]
        ui.external.return_value = "registration"
        ui.input.return_value = "newnode"
        ui.yes.return_value = False
        data = {"ips": ["192.0.2.11"], "hostname": "newnode", "user": "operator",
                "sudo_ws": False, "os": "ubuntu", "version": "24.04", "hostkey": "public"}
        with patch.dict(sys.modules, {api.__name__: api}), \
             patch.object(api, "load", return_value=(BASE, {}, {})), \
             patch.object(api, "KEY", Mock()), patch.object(api, "public_key", return_value="public"), \
             patch.object(api, "decode", return_value=data), \
             patch("sakura_server_cli.fresh_alias"), patch.object(api, "select_env", return_value="test"), \
             patch.object(api, "insert", return_value=BASE), patch.object(api, "ssh_verify") as verify, \
             patch.object(api, "save_vault") as vault, patch.object(api, "save") as save:
            with self.assertRaises(api.Cancel):
                api.add_ui(ui)
        verify.assert_not_called()
        vault.assert_not_called()
        save.assert_not_called()
        self.assertIn("Public keys may remain", ui.yes.call_args.args[1])

    def test_cancel_edit_review_does_not_save(self):
        ui = Mock()
        ui.input.side_effect = ["node", "192.0.2.11", "operator", "2222"]
        ui.yes.return_value = False
        hosts = {"node": {"attrs": dict(ATTRS), "groups": ["ubuntu", "test"]}}
        with patch.object(api, "load", return_value=(BASE, {}, hosts)), \
             patch.object(api, "select_host", return_value="node"), \
             patch.object(api, "select_env", return_value="test"), \
             patch.object(api, "insert", return_value=BASE) as insert, \
             patch.object(api, "remove", return_value=BASE), patch.object(api, "host_vars_moves"), \
             patch.object(api, "unlock") as unlock, patch.object(api, "commit_host_edit") as commit:
            api.edit_ui(ui)
        unlock.assert_not_called()
        commit.assert_not_called()
        self.assertEqual(insert.call_args.args[2]["ansible_host"], "192.0.2.11")
        self.assertEqual(insert.call_args.args[2]["ansible_port"], "2222")
        self.assertIn("192.0.2.11", ui.yes.call_args.args[1])

    def test_cancel_delete_review_does_not_save(self):
        ui = Mock()
        ui.yes.return_value = False
        with patch.object(api, "load", return_value=(BASE, {}, {"node": {}})), \
             patch.object(api, "select_host", return_value="node"), patch.object(core, "Store"), \
             patch("sakura_server_cli.require_unreferenced"), patch.object(api, "unlock") as unlock, \
             patch.object(api, "save") as save:
            api.delete_ui(ui)
        unlock.assert_not_called()
        save.assert_not_called()
        self.assertIn("SSH access remain intact", ui.yes.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
