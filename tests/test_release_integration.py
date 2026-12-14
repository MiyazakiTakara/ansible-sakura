"""Controller-only integration test using a disposable home and local Ansible host."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import sakura_console as core

spec = importlib.util.spec_from_file_location("release_inventory_test", core.REPO / "sakura-inventory.py")
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)

BASE = "[ubuntu]\nlab-node ansible_connection=local ansible_become=false\n[oracle_linux]\n[test]\nlab-node\n[production]\n[linux:children]\nubuntu\noracle_linux\n"
CIPHER = "$ANSIBLE_VAULT;1.1;AES256\n123456\n"


class ScopeTests(unittest.TestCase):
    def test_inventory_rejects_host_group_collision_and_implicit_child(self):
        for alias in ("linux", "ubuntu", "production", "all", "localhost"):
            with self.subTest(alias=alias), self.assertRaises(ValueError):
                api.insert(BASE, alias, {}, ["ubuntu", "test"])
        with self.assertRaises(ValueError):
            api.parse(BASE.replace("lab-node", "linux"))
        text = BASE + "[extra:children]\nimplicit\n"
        with self.assertRaises(ValueError):
            api.insert(text, "implicit", {}, ["ubuntu", "test"])

    def test_ping_and_sudo_refuse_multi_host_or_empty_selection(self):
        for output in ("  hosts (2):\n    node\n    other\n", "  hosts (0):\n",
                       "  hosts (1):\n    other\n"):
            for fn, args in ((api.check_ping, ("node", "inventory.ini")),
                             (api.check_sudo, ("node", "inventory.ini", CIPHER))):
                with self.subTest(output=output, fn=fn.__name__), \
                     patch.object(api, "ansible_run", return_value=subprocess.CompletedProcess([], 0, output, "")) as run:
                    with self.assertRaisesRegex(ValueError, "exactly one"):
                        fn(*args)
                    run.assert_called_once()
                    self.assertIn("--list-hosts", run.call_args.args[0])

    def test_vault_rejects_insecure_file_and_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.object(api, "ROOT", root):
                path = api.save_vault("node", CIPHER)
                path.chmod(0o644)
                with self.assertRaises(ValueError):
                    api.saved_ciphertext("node")
                with self.assertRaises(ValueError):
                    api.save_vault("node", CIPHER)
                path.chmod(0o600)
                path.parent.chmod(0o777)
                with self.assertRaises(ValueError):
                    api.save_vault("node", CIPHER)
                self.assertEqual(path.read_text(), CIPHER)

    def test_backup_directory_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inventory = root / "inventory.ini"
            inventory.write_text(BASE)
            outside = root / "outside"
            outside.mkdir()
            (root / "backups").symlink_to(outside, target_is_directory=True)
            with patch.object(api, "ROOT", root), patch.object(api, "INV", inventory):
                with self.assertRaisesRegex(ValueError, "Unsafe inventory backup"):
                    api.save(BASE, api.remove(BASE, "lab-node"))
                self.assertEqual(inventory.read_text(), BASE)
                self.assertEqual(list(outside.iterdir()), [])

    @unittest.skipUnless(shutil.which("ansible"), "Ansible unavailable")
    def test_actual_single_host_scope(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inventory = root / "inventory.ini"
            inventory.write_text(BASE)
            (root / "ansible.cfg").write_text("[defaults]\n")
            with patch.object(api, "ROOT", root), patch.object(api, "VAULT_KEY", root / "absent.key"):
                api.check_exact_host("lab-node", inventory)
                api.check_ping("lab-node", inventory)

    @unittest.skipUnless(shutil.which("ansible-inventory") and shutil.which("ansible-vault"), "Ansible unavailable")
    def test_actual_inventory_save_with_encrypted_host_vars(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inventory = root / "inventory.ini"
            original = api.remove(BASE, "lab-node")
            inventory.write_text(original)
            (root / "ansible.cfg").write_text("[defaults]\n")
            with patch.object(api, "ROOT", root), patch.object(api, "INV", inventory), \
                 patch.object(api, "VAULT_KEY", root / "config" / "vault.key"), \
                 patch.object(api, "MASTER", None):
                api.setup_vault()
                encrypted = api.encrypt_password("synthetic-test-only")
                vault = api.save_vault("lab-node", encrypted)
                backup = api.save(original, BASE)
                self.assertEqual(backup.read_text(), original)
                self.assertEqual(inventory.read_text(), BASE)
                self.assertEqual(vault.read_text(), encrypted)
                api.save(BASE, original)
                self.assertEqual(inventory.read_text(), original)
                self.assertEqual(vault.read_text(), encrypted)

    def test_inventory_save_rejects_unknown_warnings_and_scope_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inventory = root / "inventory.ini"
            original = api.remove(BASE, "lab-node")
            inventory.write_text(original)
            valid = json.dumps({"ubuntu": {"hosts": ["lab-node"]}})
            for stdout, stderr in ((valid, "[WARNING]: invalid inventory"),
                                   (json.dumps({"ubuntu": {"hosts": ["other"]}}), "")):
                with self.subTest(stderr=stderr), patch.object(api, "ROOT", root), \
                     patch.object(api, "INV", inventory), patch.object(api, "ansible_run",
                     return_value=subprocess.CompletedProcess([], 0, stdout, stderr)):
                    with self.assertRaises(ValueError):
                        api.save(original, BASE)
                    self.assertEqual(inventory.read_text(), original)

    def test_schedule_enable_rejects_changed_definition_and_scope(self):
        import sakura_jobs as jobs
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "inventory.ini").write_text(BASE)
            store = core.Store(root)
            job = {"id": "0123456789ab", "name": "Lab report", "task": "health",
                   "target": "lab-node", "time": "07:00", "frequency": "daily"}
            jobs.save_job(store, job)
            report = {"status": "OK", "runs": [{"task": "health", "rc": 0, "events": [
                {"type": "stats", "hosts": {"lab-node": {"ok": 2}}}]}]}
            with patch.object(jobs, "assert_disabled"), \
                 patch("sakura_custom_schedule.snapshot", return_value=("tested",)), \
                 patch("sakura_custom_schedule.current_units", return_value=(None, False, False)), \
                 patch.object(jobs.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "yes\n", "")), \
                 patch.object(store, "run", return_value=report), \
                 patch.object(jobs, "selected_hosts", side_effect=[{"lab-node"}, {"lab-node", "other"}]), \
                 patch.object(jobs, "install_job") as install:
                with self.assertRaisesRegex(ValueError, "changed"):
                    jobs.enable_job(store, job)
                install.assert_not_called()
            jobs.save_job(store, {**job, "time": "08:00"})
            with patch.object(jobs, "assert_disabled"), \
                 patch("sakura_custom_schedule.snapshot", return_value=("tested",)), \
                 patch("sakura_custom_schedule.current_units", return_value=(None, False, False)), \
                 patch.object(jobs.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "yes\n", "")), \
                 patch.object(store, "run", return_value=report), \
                 patch.object(jobs, "selected_hosts", return_value={"lab-node"}), \
                 patch.object(jobs, "install_job") as install:
                with self.assertRaisesRegex(ValueError, "changed"):
                    jobs.enable_job(store, job)
                install.assert_not_called()

    def test_tui_mutation_is_covered_by_runner_lock(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "inventory.ini").write_text(BASE)
            store = core.Store(root)
            def action(ui):
                with self.assertRaisesRegex(ValueError, "Another Sakura"):
                    with store.lock():
                        self.fail("Concurrent mutation lock acquired")
            mutate = Mock(side_effect=action)
            with patch.object(core, "tab_menu", side_effect=[(0, 1, True), (0, 0, False)]):
                core.console(Mock(), root, [Mock(), mutate], ["Servers", "Add", "Exit"], lambda: 1, RuntimeError)
            mutate.assert_called_once()


@unittest.skipUnless(os.geteuid() != 0 and all(shutil.which(c) for c in
    ("bash", "git", "ansible", "ansible-playbook", "ansible-vault", "ssh-keyscan")),
    "Requires non-root Linux, Ansible, Bash and OpenSSH")
class InstalledControllerTests(unittest.TestCase):
    def test_installed_cli_end_to_end_without_production(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            home = root / "home"
            home.mkdir(mode=0o700)
            target = home / "working directory"
            target.mkdir(mode=0o700)
            inventory = target / "inventory.ini"
            inventory.write_text(BASE)
            env = dict(os.environ, HOME=str(home), LC_ALL="C.UTF-8")
            for key in ("ANSIBLE_CONFIG", "ANSIBLE_VAULT_PASSWORD_FILE", "ANSIBLE_VAULT_IDENTITY_LIST",
                        "SSH_AUTH_SOCK", "SSH_AGENT_PID"):
                env.pop(key, None)

            def run(args, expected=0):
                result = subprocess.run(args, cwd=root, env=env, text=True, capture_output=True, timeout=120)
                self.assertIn(result.returncode, expected if isinstance(expected, tuple) else (expected,),
                              result.stdout + result.stderr)
                return result.stdout

            run(["bash", str(core.REPO / "install.sh"), str(target)])
            executable = str(home / ".local/bin/sakura")

            def sakura(*args, expected=0):
                return run([executable, *args], expected)

            self.assertIn("lab-node", sakura("servers"))
            self.assertIn("Connection: local", sakura("server", "show", "lab-node"))
            self.assertEqual(sakura("__complete", "3", "sakura", "server", "show", "").strip(), "lab-node")
            sakura("config", "set", "lab-node", "sakura_disk_paths", '["/"]')
            self.assertIn("sakura_disk_paths | managed", sakura("config", "list", "--target", "linux"))
            self.assertIn("BLOCKED", sakura("preflight", "--target", "lab-node", expected=1))
            store = core.Store(target)
            self.assertEqual(store.reports(), [])
            output = sakura("run", "diagnostyka-rozszerzona.yml", "--target", "lab-node")
            self.assertIn("Memory total MiB", output)
            self.assertIn("Memory total MiB", sakura("report", "--latest"))
            path, = store.reports()
            report = store.load_report(path)
            self.assertEqual(report["delivery"]["status"], "Nie wysłano")
            self.assertEqual(report["runs"][0]["rc"], 0)
            cfg = {**core.DEFAULTS, "smtp_host": "mail.example.invalid",
                   "smtp_user": "synthetic", "smtp_password": "synthetic-only-password"}
            core.atomic_json(store.base / "settings.json", cfg)
            sakura("housekeeping", "migrate-smtp")
            raw = store.raw_config()
            self.assertNotIn("smtp_password", raw)
            self.assertTrue(raw["smtp_password_vault"].startswith("$ANSIBLE_VAULT;"))
            self.assertIn("SMTP password storage: vault", sakura("housekeeping", "status"))
            self.assertEqual(store.reports(), [path])
            self.assertIn("comprehensive", sakura("reports", "list"))
            plan_output = sakura("reports", "plan", "health", "--target", "lab-node")
            self.assertIn("oom-audyt.yml | lab-node | lab-node", plan_output)
            self.assertEqual(store.reports(), [path])
            output = sakura("reports", "run", "health", "--target", "lab-node", expected=(0, 1))
            self.assertIn("Report ID:", output)
            self.assertEqual(len(store.reports()), 2)
            profile_path = next(p for p in store.reports() if p != path)
            composite = store.load_report(profile_path)
            self.assertEqual(composite["profile"]["id"], "health")
            self.assertEqual(composite["delivery"]["status"], "Nie wysłano")
            self.assertEqual(len(composite["runs"]), 6)
            self.assertTrue(all(r["expected_hosts"] == ["lab-node"] for r in composite["runs"]))
            self.assertFalse(any(r.get("not_run") for r in composite["runs"]))
            detailed = next(r for r in composite["runs"] if r["playbook"] == "diagnostyka-rozszerzona.yml")
            self.assertEqual(detailed["rc"], 0)
            self.assertTrue(any("Memory total MiB" in e.get("metrics", {}) for e in detailed["events"]))
            self.assertEqual(inventory.read_text(), BASE)
            sakura("createtask", "--name", "Backup sample", "--playbook", "oom-audyt.yml",
                   "--target", "lab-node", "--frequency", "daily", "--time", "07:00")
            sakura("reports", "create", "custom-backup", "--title", "Backup sample", "--checks", "oom-audyt.yml")
            self.assertIn("Verified backup:", sakura("backup"))
            self.assertIn("PASS:", sakura("backup", "verify"))
            self.assertIn("Preview only", sakura("restore"))
            recovered = home / "recovered"
            self.assertIn("Recovered:", sakura("restore", "--destination", str(recovered), "--confirm", "RESTORE"))
            self.assertEqual((recovered / "inventory.ini").read_bytes(), inventory.read_bytes())
            self.assertEqual((recovered / ".sakura-automation/settings.json").read_bytes(),
                             (store.base / "settings.json").read_bytes())
            self.assertEqual(len(core.Store(recovered).reports()), 2)
            self.assertEqual(len(list((recovered / ".sakura-automation/jobs").glob("*.json"))), 1)
            self.assertTrue((recovered / ".sakura-automation/profiles/custom-backup.json").is_file())
            self.assertIn("sakura-inventory.py update", (home / ".local/bin/sakura-update").read_text())
            self.assertFalse((home / ".config/systemd/user").exists())
