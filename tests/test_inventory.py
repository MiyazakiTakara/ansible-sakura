import importlib.util
import pathlib
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('sakura', pathlib.Path(__file__).parents[1] / 'sakura-inventory.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

BASE = '[ubuntu]\n[oracle_linux]\n[test]\n[production]\n[linux:children]\nubuntu\noracle_linux\n'

class InventoryTests(unittest.TestCase):
    def test_roundtrip(self):
        new = m.insert(BASE, 'example', {'ansible_host': '192.0.2.10', 'ansible_user': 'admin'}, ['ubuntu', 'test'])
        self.assertEqual(m.parse(new)[1]['example']['groups'], ['ubuntu', 'test'])
        self.assertEqual(m.remove(new, 'example'), BASE)
        with self.assertRaises(ValueError):
            m.insert(new, 'duplicate', {'ansible_host': '192.0.2.10'}, ['ubuntu', 'test'])

    def test_auto_key(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            with patch.object(m, 'ROOT', root), patch.object(m, 'VAULT_KEY', root/'config'/'vault.key'), patch.object(m, 'MASTER', None):
                m.setup_vault()
                key = m.read_vault_key()
                self.assertGreaterEqual(len(key), 64)
                self.assertEqual(m.VAULT_KEY.stat().st_mode & 0o777, 0o600)
                m.setup_vault()
                self.assertEqual(m.read_vault_key(), key)
                m.VAULT_KEY.chmod(0o644)
                with self.assertRaises(ValueError):
                    m.read_vault_key()

    def test_sudo_status(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            rec = {'attrs': {'ansible_host': '192.0.2.10', 'ansible_user': 'admin'}, 'groups': ['ubuntu', 'test']}
            with patch.object(m, 'ROOT', root):
                self.assertEqual(m.sudo_status('example', rec), ('Brak', '-', None))
                encrypted = '$ANSIBLE_VAULT;1.1;AES256\n123456\n'
                path = m.save_vault('example', encrypted)
                self.assertEqual(m.sudo_status('example', rec), ('Zapisane', 'Nie test.', None))
                self.assertTrue(m.record_sudo_status('example', rec, encrypted, 'PASS'))
                self.assertEqual(m.sudo_status('example', rec)[:2], ('Zapisane', 'PASS'))
                self.assertIsNotNone(m.sudo_status('example', rec)[2])
                self.assertTrue(m.record_sudo_status('example', rec, encrypted, 'BLAD'))
                self.assertEqual(m.sudo_status('example', rec)[:2], ('Zapisane', 'BLAD'))
                changed = dict(rec, attrs=dict(rec['attrs'], ansible_host='192.0.2.11'))
                self.assertEqual(m.sudo_status('example', changed)[1], 'Nie test.')
                path.write_text(encrypted + '1234\n')
                self.assertEqual(m.sudo_status('example', rec)[1], 'Nie test.')
                path.write_text('not encrypted')
                self.assertEqual(m.sudo_status('example', rec)[0], 'Blad pliku')

    def test_sudo_columns(self):
        rec = {'attrs': {'ansible_host': '192.0.2.10'}, 'groups': ['production']}
        for width in (32, 45, 53, 76, 77, 120):
            row = m.sudo_host_label('long-example-host-name', rec, width, ('Zapisane', 'PASS', None))
            self.assertIn('PASS', row)
            self.assertIn('Zapisane', row)
            self.assertLessEqual(len(row), width - 5)

    def test_port_validation(self):
        for port in ('1','22','2222','65535'):
            self.assertEqual(m.valid_port(port), int(port))
        for port in ('','0','65536','-1','22.0','abc','²','999999999'):
            with self.assertRaises(ValueError):
                m.valid_port(port)
        self.assertEqual(m.known_host_name('192.0.2.10',2222),'[192.0.2.10]:2222')
        self.assertEqual(m.known_host_name('192.0.2.10'),'192.0.2.10')

    def test_rename_with_vault_and_rollback(self):
        with tempfile.TemporaryDirectory() as d:
            root=pathlib.Path(d)
            attrs={'ansible_host':'192.0.2.10','ansible_user':'admin'}
            old=m.insert(BASE,'example',attrs,['ubuntu','test'])
            new=m.insert(BASE,'renamed',attrs,['ubuntu','test'])
            encrypted='$ANSIBLE_VAULT;1.1;AES256\n123456\n'
            with patch.object(m,'ROOT',root), patch.object(m,'INV',root/'inventory.ini'):
                m.INV.write_text(old)
                path=m.save_vault('example',encrypted)
                (path.parent/'other.yml').write_text('setting: true\n')
                rec=m.parse(old)[1]['example']
                m.record_sudo_status('example',rec,encrypted,'PASS')
                at=m.sudo_status('example',rec)[2]
                with patch.object(m,'save',side_effect=ValueError('validation failed')):
                    with self.assertRaises(ValueError):
                        m.commit_host_edit(old,new,'example','renamed')
                self.assertEqual(path.read_text(),encrypted)
                self.assertFalse(m.vault_path('renamed').exists())
                self.assertEqual(m.INV.read_text(),old)
                with patch.object(m,'save',side_effect=lambda old,new: m.INV.write_text(new)):
                    m.commit_host_edit(old,new,'example','renamed')
                self.assertFalse(path.exists())
                self.assertEqual(m.saved_ciphertext('renamed'),encrypted)
                self.assertTrue((m.vault_path('renamed').parent/'other.yml').exists())
                self.assertEqual(m.sudo_status('renamed',m.parse(new)[1]['renamed']),('Zapisane','PASS',at))

    def test_edit_connection_failed_sudo_preserves_original(self):
        with tempfile.TemporaryDirectory() as d:
            root=pathlib.Path(d)
            old=m.insert(BASE,'example',{'ansible_host':'192.0.2.10','ansible_user':'admin'},['ubuntu','test'])
            new=m.insert(BASE,'renamed',{'ansible_host':'192.0.2.11','ansible_user':'admin2','ansible_port':'2222'},['ubuntu','test'])
            encrypted='$ANSIBLE_VAULT;1.1;AES256\n123456\n'
            candidate='$ANSIBLE_VAULT;1.1;AES256\n789012\n'
            with patch.object(m,'ROOT',root), patch.object(m,'INV',root/'inventory.ini'):
                m.INV.write_text(old)
                m.save_vault('example',encrypted)
                with patch.object(m,'verify_effective_connection'), patch.object(m,'check_ping'), patch.object(m,'check_sudo',side_effect=ValueError('sudo failed')), patch.object(m,'save') as save:
                    with self.assertRaises(ValueError):
                        m.commit_host_edit(old,new,'example','renamed',True,candidate)
                    save.assert_not_called()
                self.assertEqual(m.saved_ciphertext('example'),encrypted)
                self.assertEqual(m.INV.read_text(),old)
                self.assertFalse(m.vault_path('renamed').exists())
                with patch.object(m,'verify_effective_connection'), patch.object(m,'check_ping'), patch.object(m,'check_sudo') as sudo, patch.object(m,'save',side_effect=lambda old,new: m.INV.write_text(new)):
                    m.commit_host_edit(old,new,'example','renamed',True,candidate)
                    self.assertEqual(sudo.call_args.args[2],candidate)
                self.assertEqual(m.saved_ciphertext('renamed'),candidate)
                self.assertEqual(m.sudo_status('renamed',m.parse(new)[1]['renamed'])[:2],('Zapisane','PASS'))

    def test_batch_access_results(self):
        with tempfile.TemporaryDirectory() as d:
            root=pathlib.Path(d)
            rec={'attrs':{'ansible_host':'192.0.2.10','ansible_user':'admin'},'groups':['ubuntu','test']}
            encrypted='$ANSIBLE_VAULT;1.1;AES256\n123456\n'
            with patch.object(m,'ROOT',root), patch.object(m,'INV',root/'inventory.ini'):
                with patch.object(m,'check_ping',side_effect=ValueError('offline')), patch.object(m,'check_sudo') as sudo:
                    self.assertEqual(m.test_host_access('offline',rec),('BLAD','POMIN'))
                    sudo.assert_not_called()
                with patch.object(m,'check_ping'), patch.object(m,'check_sudo') as sudo:
                    self.assertEqual(m.test_host_access('example',rec),('PASS','BRAK HASLA'))
                    sudo.assert_not_called()
                m.save_vault('example',encrypted)
                with patch.object(m,'check_ping'), patch.object(m,'check_sudo',side_effect=ValueError('bad password')):
                    self.assertEqual(m.test_host_access('example',rec),('PASS','BLAD'))
                    self.assertEqual(m.sudo_status('example',rec)[1],'BLAD')
                with patch.object(m,'check_ping'), patch.object(m,'check_sudo'):
                    self.assertEqual(m.test_host_access('example',rec),('PASS','PASS'))
                    self.assertEqual(m.sudo_status('example',rec)[1],'PASS')

    def test_install_launchers(self):
        import os, shutil, subprocess
        if os.geteuid() == 0 or not all(shutil.which(c) for c in ('ansible', 'ansible-vault', 'git', 'ssh-keyscan')):
            self.skipTest('requires unprivileged user and Ansible/OpenSSH/Git')
        source = pathlib.Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            home = root/'home'
            home.mkdir()
            target = home/'work directory'
            target.mkdir()
            inv = target/'inventory.ini'
            inv.write_text(BASE)
            env = dict(os.environ, HOME=str(home))
            env.pop('ANSIBLE_CONFIG', None)
            def run(args):
                return subprocess.run(args, cwd=root, env=env, text=True, capture_output=True)
            result = run(['bash', str(source/'install.sh'), str(target)])
            self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
            bin_dir = home/'.local/bin'
            key = home/'.config/sakura-inventory/vault.key'
            original_key = key.read_bytes()
            self.assertEqual(inv.read_text(), BASE)
            result = run([str(bin_dir/'sakura'), '--check-vault'])
            self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
            self.assertIn('PASS:', result.stdout)
            result = run(['bash', str(source/'install.sh'), str(target)])
            self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
            self.assertEqual(key.read_bytes(), original_key)
            self.assertEqual(inv.read_text(), BASE)
            fake_bin = root/'fake-bin'
            fake_bin.mkdir()
            git = fake_bin/'git'
            git.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            git.chmod(0o700)
            env['PATH'] = str(fake_bin)+':'+env['PATH']
            result = run([str(bin_dir/'sakura-update')])
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), ['-C', str(source), 'pull', '--ff-only'])
            collision = bin_dir/'sakura'
            collision.write_text('#!/bin/sh\nexit 42\n')
            result = run(['bash', str(source/'install.sh'), str(target)])
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(collision.read_text(), '#!/bin/sh\nexit 42\n')
            self.assertEqual(key.read_bytes(), original_key)

    def test_vault_roundtrip(self):
        import shutil, json
        if not shutil.which('ansible-vault'):
            self.skipTest('ansible-vault not installed')
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            with patch.object(m, 'ROOT', root), patch.object(m, 'VAULT_KEY', root/'config'/'vault.key'), patch.object(m, 'MASTER', None):
                m.setup_vault()
                (root/'ansible.cfg').write_text('[defaults]\nvault_password_file = '+str(m.VAULT_KEY)+'\n')
                ciphertext = m.encrypt_password('synthetic-test-value')
                self.assertNotIn('synthetic-test-value', ciphertext)
                path = m.save_vault('example', ciphertext)
                result = m.vault_command('decrypt', m.read_vault_key(), '--output', '-', str(path))
                self.assertEqual(result.returncode, 0)
                self.assertEqual(json.loads(result.stdout)['ansible_become_password'], 'synthetic-test-value')
                m.verify_vault(m.read_vault_key())
                m.check_vault()
                with self.assertRaises(ValueError):
                    m.verify_vault('wrong-test-key')

if __name__ == '__main__':
    unittest.main()
