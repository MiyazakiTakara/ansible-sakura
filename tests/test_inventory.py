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
