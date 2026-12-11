#!/usr/bin/env python3
import base64
import datetime
import getpass
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import stat
import sys
import tempfile
from contextlib import contextmanager

ROOT = Path(os.path.abspath(__file__)).parent
VAULT_KEY = Path.home() / '.config' / 'sakura-inventory' / 'vault.key'
INV = ROOT / 'inventory.ini'
SSH = Path.home() / '.ssh'
KEY = SSH / 'id_ed25519.pub'
KNOWN = SSH / 'known_hosts'
OS_GROUPS = {'ubuntu': 'ubuntu', 'ol': 'oracle_linux'}
ENV_GROUPS = ('test', 'production')
NAME = r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}'
USER = r'[a-z_][a-z0-9_-]{0,31}'
MASTER = None


def require(condition, message):
    if not condition:
        raise ValueError(message)


def run(args, **kw):
    return subprocess.run(args, cwd=ROOT, text=True, **kw)


@contextmanager
def password_helper(password):
    # The helper contains only a reference to an anonymous Linux memory file.
    require(password and not any(c in password for c in '\r\n\0'), 'Password cannot be empty or contain line breaks.')
    fd = os.memfd_create('sakura-secret', os.MFD_CLOEXEC)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, (password + '\n').encode())
        os.lseek(fd, 0, os.SEEK_SET)
        with tempfile.TemporaryDirectory(prefix='sakura-auth-') as folder:
            helper = Path(folder) / 'password'
            helper.write_text(f'#!/bin/sh\nexec /bin/cat /proc/{os.getpid()}/fd/{fd}\n')
            helper.chmod(0o700)
            yield str(helper)
    finally:
        os.close(fd)


def ansible_run(args, **kw):
    env = dict(kw.pop('env', os.environ))
    env.update(ANSIBLE_HOST_KEY_CHECKING='True', ANSIBLE_LOG_PATH='/dev/null', ANSIBLE_DEBUG='False', ANSIBLE_VERBOSITY='0')
    # Match the inventory query runner: this specific upstream import warning
    # is unrelated to inventory validity. Other warnings/errors remain visible.
    env['PYTHONWARNINGS'] = 'ignore:DSA is deprecated and support will be removed in a future release'
    if VAULT_KEY.exists():
        read_vault_key()
        env['ANSIBLE_VAULT_PASSWORD_FILE'] = str(VAULT_KEY)
    return run(args, env=env, **kw)


def vault_path(alias):
    return ROOT / 'host_vars' / valid_name(alias) / 'sakura-vault.yml'


def vault_files():
    return sorted((ROOT / 'host_vars').glob('*/sakura-vault.yml'))


def vault_command(action, master, *args, **kw):
    env = dict(os.environ)
    env.update(ANSIBLE_VAULT_IDENTITY_LIST='', ANSIBLE_VAULT_ENCRYPT_IDENTITY='default',
               ANSIBLE_FORCE_COLOR='False', ANSIBLE_NOCOLOR='True',
               ANSIBLE_LOG_PATH='/dev/null', ANSIBLE_DEBUG='False', ANSIBLE_VERBOSITY='0')

    def invoke(source):
        # Override the configured password file instead of adding another source.
        env['ANSIBLE_VAULT_PASSWORD_FILE'] = str(source)
        return run(['ansible-vault', action, *args], env=env,
                   capture_output=True, timeout=60, **kw)

    if VAULT_KEY.exists() or VAULT_KEY.is_symlink():
        require(secrets.compare_digest(read_vault_key().encode(), master.encode()),
                'Vault key does not match the unlocked vault.')
        return invoke(VAULT_KEY)
    with password_helper(master) as helper:
        return invoke(helper)


def vault_failure(result):
    error = result.stderr.lower()
    if 'more than one' in error or 'multiple vault' in error or 'encrypt-vault-id' in error:
        reason = 'Conflicting Vault password sources or identities.'
    elif 'permission denied' in error or 'permissionerror' in error:
        reason = 'Permission denied while reading the Vault key.'
    elif 'cryptography' in error or 'no module named' in error:
        reason = 'Ansible cryptography dependencies are missing.'
    elif 'vault password' in error or 'vault secret' in error:
        reason = 'Ansible could not read the Vault key.'
    elif 'decrypt' in error:
        reason = 'Could not decrypt data.'
    elif result.returncode == 0:
        reason = 'Unexpected Ansible response format.'
    else:
        reason = 'Ansible Vault failed.'
    return f'{reason} (exit code {result.returncode}). Run: python3 sakura-inventory.py --check-vault'


def read_vault_key():
    require(not VAULT_KEY.is_symlink() and VAULT_KEY.is_file(),
            'Missing valid Vault key. Run the installer.')
    info = VAULT_KEY.stat()
    require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o600,
            'Vault key must be owned by the current user with mode 600.')
    password = VAULT_KEY.read_text().rstrip('\n')
    require(password and not any(c in password for c in '\r\n\0'),
            'Invalid Vault key.')
    return password


def verify_vault(master):
    for path in vault_files():
        require(not path.is_symlink() and path.is_file(), 'Invalid Vault file.')
        result = vault_command('decrypt', master, '--output', '-', str(path))
        require(result.returncode == 0, 'Could not decrypt the existing Vault. Key unchanged. ' + vault_failure(result))
        require(isinstance(json.loads(result.stdout).get('ansible_become_password'), str),
                'Invalid Sakura Vault contents.')


def setup_vault():
    global MASTER
    if VAULT_KEY.exists() or VAULT_KEY.is_symlink():
        master = read_vault_key()
        verify_vault(master)
    else:
        if vault_files():
            master = getpass.getpass('Migration: enter the existing Vault password (once): ')
            require(master and not any(c in master for c in '\r\n\0'), 'Invalid Vault password.')
            verify_vault(master)
        else:
            master = secrets.token_urlsafe(48)
        VAULT_KEY.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = VAULT_KEY.parent.stat()
        require(not VAULT_KEY.parent.is_symlink() and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) & 0o077 == 0,
                'Vault key directory must be user-owned with mode 700.')
        fd = os.open(VAULT_KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, 'w') as stream:
                stream.write(master + '\n')
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException:
            VAULT_KEY.unlink()
            raise
    MASTER = master
    print('Vault: ready. Key: ' + str(VAULT_KEY))


def unlock(ui, create=False):
    global MASTER
    if MASTER is not None:
        return MASTER
    if not VAULT_KEY.exists() and not vault_files() and not create:
        return None
    master = read_vault_key()
    ui.busy('Checking Vault...')
    verify_vault(master)
    MASTER = master
    return master


def encrypt_password(password):
    require(MASTER is not None, 'Vault is locked.')
    result = vault_command('encrypt', MASTER, '--output', '-', '-',
                           input=json.dumps({'ansible_become_password': password}) + '\n')
    require(result.returncode == 0 and result.stdout.startswith('$ANSIBLE_VAULT;'),
            'Ansible Vault encryption failed. ' + vault_failure(result))
    return result.stdout


def check_vault():
    global MASTER
    MASTER = read_vault_key()
    value = secrets.token_urlsafe(24)
    encrypted = encrypt_password(value)
    with tempfile.NamedTemporaryFile(mode='w', suffix='.yml') as stream:
        stream.write(encrypted)
        stream.flush()
        result = vault_command('decrypt', MASTER, '--output', '-', stream.name)
        require(result.returncode == 0, vault_failure(result))
        require(json.loads(result.stdout).get('ansible_become_password') == value,
                'Vault test data mismatch.')
    verify_vault(MASTER)
    print('PASS: Vault encryption/decryption; existing vaults valid.')


def save_vault(alias, encrypted):
    path = vault_path(alias)
    require(not path.parent.parent.is_symlink() and not path.parent.is_symlink() and not path.is_symlink(), 'Refusing to write Vault through a symbolic link.')
    path.parent.parent.mkdir(mode=0o700, exist_ok=True)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    for directory in (path.parent.parent, path.parent):
        info = directory.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o022,
                'Unsafe host_vars directory.')
    require(isinstance(encrypted, str) and encrypted.startswith('$ANSIBLE_VAULT;'), 'Vault ciphertext required.')
    if path.exists():
        saved_ciphertext(alias)
    fd, temp = tempfile.mkstemp(prefix='.sakura-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(encrypted)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp): os.unlink(temp)
    return path


def sudo_stamp_path(alias):
    return ROOT / '.sakura-sudo-status' / (valid_name(alias) + '.json')


def saved_ciphertext(alias):
    path = vault_path(alias)
    require(not path.is_symlink() and not path.parent.is_symlink()
            and not path.parent.parent.is_symlink() and path.is_file(),
            'Missing valid Sakura Vault file.')
    info = path.lstat()
    require(info.st_uid == os.getuid() and not info.st_mode & 0o077 and info.st_nlink == 1,
            'Unsafe Sakura Vault file permissions.')
    encrypted = path.read_text()
    require(encrypted.startswith('$ANSIBLE_VAULT;'), 'Sakura Vault file is not encrypted.')
    return encrypted


def sudo_signature(encrypted, rec):
    identity = json.dumps(rec['attrs'], sort_keys=True, ensure_ascii=True)
    return hashlib.sha256((encrypted + '\0' + identity).encode()).hexdigest()


def sudo_status(alias, rec):
    path = vault_path(alias)
    if not path.exists() and not path.is_symlink():
        return 'Brak', '-', None
    try:
        encrypted = saved_ciphertext(alias)
    except (ValueError, OSError, UnicodeError):
        return 'Blad pliku', '-', None
    try:
        stamp = sudo_stamp_path(alias)
        if stamp.is_symlink() or stamp.parent.is_symlink():
            return 'Zapisane', 'Nie test.', None
        info = json.loads(stamp.read_text())
        if (info.get('signature') == sudo_signature(encrypted, rec)
                and info.get('result') in ('PASS', 'BLAD')
                and isinstance(info.get('at'), str)):
            return 'Zapisane', info['result'], info['at']
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return 'Zapisane', 'Nie test.', None


def record_sudo_status(alias, rec, encrypted, result):
    path = sudo_stamp_path(alias)
    try:
        require(result in ('PASS', 'BLAD'), 'Invalid sudo result.')
        require(not path.is_symlink() and not path.parent.is_symlink(),
                'Refusing to write status through a symbolic link.')
        path.parent.mkdir(mode=0o700, exist_ok=True)
        data = {'signature': sudo_signature(encrypted, rec), 'result': result,
                'at': datetime.datetime.now().astimezone().isoformat(timespec='seconds')}
        fd, tmp = tempfile.mkstemp(prefix='.status-', dir=path.parent)
        try:
            with os.fdopen(fd, 'w') as stream:
                json.dump(data, stream)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return True
    except (OSError, ValueError):
        return False


def status_note(saved):
    return '' if saved else '\nWarning: could not save test status.'


def access_label(value):
    if value.endswith(' (not saved)'):
        return access_label(value[:-12]) + ' (not saved)'
    return {'Brak': 'Missing', 'Blad pliku': 'File error', 'Zapisane': 'Stored',
            'Nie test.': 'Untested', 'BLAD': 'FAIL', 'POMIN': 'SKIP',
            'BRAK HASLA': 'NO PASSWORD', 'BLAD PLIKU': 'FILE ERROR'}.get(value, value)


def sudo_description(alias, rec):
    vault, result, at = sudo_status(alias, rec)
    return 'Sudo password: ' + access_label(vault) + '\nLast sudo test: ' + access_label(result) + (
        '\nTest date: ' + at if at else '') + '\nPASS means uid=0 was obtained at test time.'


def check_exact_host(alias, inventory):
    valid_name(alias)
    result = ansible_run(['ansible', '-i', str(inventory), alias, '--list-hosts'],
                         capture_output=True, timeout=30)
    lines = result.stdout.splitlines()
    require(result.returncode == 0 and len(lines) == 2
            and re.fullmatch(r'\s*hosts \(1\):\s*', lines[0])
            and lines[1].strip() == alias,
            'SSH/sudo test requires exactly one unambiguous inventory host.')


def check_ping(alias, inventory, *, automation_key=None):
    check_exact_host(alias, inventory)
    args = ['ansible', '-i', str(inventory), alias, '-m',
            'ansible.builtin.ping', '-e', '{"ansible_become":false}']
    env = dict(os.environ)
    if automation_key is not None:
        from sakura_ssh_access import unattended_args, unattended_env
        args += unattended_args(automation_key)
        env = unattended_env(env)
    result = ansible_run(args, capture_output=True, timeout=45, env=env)
    require(result.returncode == 0 and re.search(r'"ping"\s*:\s*"pong"', result.stdout),
            'Automation SSH test failed.' if automation_key is not None else
            'Ansible ping failed. Check SSH, key and Python.')


def check_sudo(alias, inventory, encrypted, *, automation_key=None):
    check_exact_host(alias, inventory)
    # Extra vars contain ciphertext, not the password. Test Ansible's actual become plugin.
    with tempfile.NamedTemporaryFile(mode='w', suffix='.yml') as f:
        f.write(encrypted); f.flush()
        args = ['ansible', '-i', str(inventory), alias, '-b', '-m',
                'ansible.builtin.command', '-a', 'id -u', '-e', '@' + f.name,
                '-e', '{"ansible_become":true,"ansible_become_method":"sudo","ansible_become_flags":"-H -S -k"}']
        env = dict(os.environ)
        if automation_key is not None:
            from sakura_ssh_access import unattended_args, unattended_env
            args += unattended_args(automation_key)
            env = unattended_env(env)
        result = ansible_run(args, capture_output=True, timeout=60, env=env)
    require(result.returncode == 0 and re.search(r'^0\s*


def ask(label, default=None):
    value = input(label + (f' [{default}]' if default is not None else '') + ': ').strip()
    return value or default or ''


def confirm(label):
    return ask(label + ' (y/N)').lower() == 'y'


def valid_name(value):
    require(isinstance(value, str) and re.fullmatch(NAME, value) and value not in ('all', 'ungrouped', 'localhost'), 'Invalid hostname.')
    return value


def valid_user(value):
    require(isinstance(value, str) and re.fullmatch(USER, value) and value != 'root', 'A non-root SSH account is required.')
    return value


def valid_ip(value):
    ip = ipaddress.ip_address(value)
    require(ip.version == 4 and not (ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local), 'An IPv4 host address is required.')
    return str(ip)


def valid_port(value):
    require(isinstance(value, str) and value.isascii() and value.isdecimal()
            and len(value) <= 5 and 1 <= int(value) <= 65535,
            'SSH port must be between 1 and 65535.')
    return int(value)


def public_key(value):
    require(isinstance(value, str), 'Invalid SSH key.')
    parts = value.split()
    require(len(parts) >= 2 and parts[0] == 'ssh-ed25519', 'An Ed25519 SSH key is required.')
    raw = base64.b64decode(parts[1], validate=True)
    require(len(raw) == 51 and raw[:19] == b'\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20', 'Invalid Ed25519 key.')
    return ' '.join(parts[:2])


def parse(text):
    sections, hosts = {}, {}
    group_names = {'all', 'ungrouped'}
    group = None
    for i, line in enumerate(text.splitlines()):
        stripped = line.strip()
        if not stripped or stripped.startswith(('#', ';')):
            continue
        header = re.fullmatch(r'\[([a-zA-Z0-9_]+(?::(?:vars|children))?)\]', stripped)
        if header:
            group = header[1]
            require(group not in sections, 'Duplicate inventory section: ' + group)
            sections[group] = i
            group_names.add(group.split(':', 1)[0])
            continue
        if group and ':' in group:
            if group.endswith(':children'):
                children = shlex.split(stripped, comments=True)
                require(len(children) == 1 and re.fullmatch(r'[A-Za-z0-9_]+', children[0]),
                        'Unsupported inventory child group.')
                group_names.add(children[0])
            continue
        require(group is not None, 'Host outside a group. Unsupported inventory format.')
        tokens = shlex.split(stripped, comments=True)
        if not tokens:
            continue
        alias = valid_name(tokens[0])
        attrs = {}
        for token in tokens[1:]:
            require('=' in token, 'Unsupported host entry: ' + alias)
            k, v = token.split('=', 1)
            attrs[k] = v
        rec = hosts.setdefault(alias, {'groups': [], 'attrs': {}, 'rows': []})
        require(group not in rec['groups'], 'Duplicate host in group: ' + alias)
        for k, v in attrs.items():
            require(k not in rec['attrs'] or rec['attrs'][k] == v, 'Conflicting host variables: ' + alias)
        rec['attrs'].update(attrs)
        rec['groups'].append(group)
        rec['rows'].append(i)
    require(not group_names.intersection(hosts), 'Inventory host and group names must be distinct.')
    return sections, hosts


def load():
    require(INV.is_file() and not INV.is_symlink(), 'Missing regular inventory.ini file.')
    text = INV.read_text()
    sections, hosts = parse(text)
    return text, sections, hosts


def insert(text, alias, attrs, groups):
    sections, hosts = parse(text)
    valid_name(alias)
    require(alias not in hosts and alias not in {g.split(':', 1)[0] for g in sections}, 'Hostname already in use.')
    addr = attrs.get('ansible_host')
    require(not addr or all(h['attrs'].get('ansible_host', n) != addr for n, h in hosts.items()), 'Address already in inventory.')
    require(groups and all(g in sections and ':' not in g for g in groups), 'Required inventory group missing.')
    lines = text.splitlines()
    for group in sorted(groups, key=lambda g: sections[g], reverse=True):
        entry = alias
        if group == groups[0]:
            entry += ''.join(' ' + shlex.quote(k + '=' + v) for k, v in attrs.items())
        lines.insert(sections[group] + 1, entry)
    candidate = '\n'.join(lines) + '\n'
    parse(candidate)
    return candidate


def remove(text, alias):
    _, hosts = parse(text)
    rows = set(hosts[alias]['rows'])
    return '\n'.join(line for i, line in enumerate(text.splitlines()) if i not in rows) + '\n'


def save(old, new):
    parse(new)
    require(INV.is_file() and not INV.is_symlink() and INV.read_text() == old,
            'Inventory changed during editing. Try again.')
    backups = ROOT / 'backups'
    backups.mkdir(mode=0o700, exist_ok=True)
    info = backups.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o022,
            'Unsafe inventory backup directory.')
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    backup = backups / ('inventory-' + stamp + '.ini')
    fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(old)
    fd, temp = tempfile.mkstemp(prefix='.inventory-', suffix='.ini', dir=ROOT)
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(new)
            f.flush()
            os.fsync(f.fileno())
        check = ansible_run(['ansible-inventory', '-i', temp, '--list'], capture_output=True, timeout=30)
        require(check.returncode == 0 and not check.stderr.strip(), 'Ansible rejected the new inventory. Check ansible-inventory --graph.')
        effective = json.loads(check.stdout)
        expected = set(parse(new)[1])
        actual = {host for group, data in effective.items()
                  if group != '_meta' and isinstance(data, dict)
                  for host in data.get('hosts', [])}
        require(actual == expected, 'Ansible inventory host set differs from proposed inventory.')
        require(INV.is_file() and not INV.is_symlink() and INV.read_text() == old,
                'Inventory changed during validation.')
        os.replace(temp, INV)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    return backup


REMOTE = r'''
import os, sys, json, base64, socket, pwd, subprocess, shlex, stat
from pathlib import Path
if os.geteuid() == 0:
    sys.exit('Run as the target non-root SSH user, without sudo.')
if sys.version_info < (3, 9):
    sys.exit('Ansible 2.20 requires Python 3.9 or later.')
key, nonce = sys.argv[1:3]
if not Path('/usr/bin/python3').is_file():
    sys.exit('Missing /usr/bin/python3.')
osinfo = {}
for line in Path('/etc/os-release').read_text().splitlines():
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        words = shlex.split(v)
        osinfo[k] = words[0] if words else ''
if osinfo.get('ID') not in ('ubuntu', 'ol'):
    sys.exit('Supported systems: Ubuntu and Oracle Linux.')
addresses = json.loads(subprocess.check_output(['ip', '-j', '-4', 'addr', 'show'], universal_newlines=True))
ips = sorted(set(a['local'] for iface in addresses for a in iface.get('addr_info', []) if a.get('scope') == 'global'))
if not ips:
    sys.exit('No globally scoped IPv4 address.')
hostkey = Path('/etc/ssh/ssh_host_ed25519_key.pub').read_text().split()[:2]
if len(hostkey) != 2 or hostkey[0] != 'ssh-ed25519':
    sys.exit('Missing Ed25519 host key.')
sudo = subprocess.run(['sudo', '--version'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
sudo_rs = sudo.stdout.startswith('sudo-rs')
if sudo_rs and not Path('/usr/bin/sudo.ws').is_file():
    sys.exit('Detected sudo-rs without sudo.ws. Configure sudo first.')
ssh = Path.home() / '.ssh'
if ssh.is_symlink():
    sys.exit('The .ssh directory is a symbolic link.')
ssh.mkdir(mode=0o700, exist_ok=True)
ssh.chmod(0o700)
authorized = ssh / 'authorized_keys'
fd = os.open(str(authorized), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
with os.fdopen(fd, 'r+') as f:
    if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
        sys.exit('authorized_keys is not a regular file.')
    os.fchmod(f.fileno(), 0o600)
    previous = f.read()
    # Do not bypass restrictions on an already authorized key.
    if key.split()[1] not in previous.split():
        f.write(('\n' if previous and not previous.endswith('\n') else '') + key + '\n')
data = [nonce, socket.gethostname(), pwd.getpwuid(os.getuid()).pw_name,
        ips, osinfo['ID'], osinfo.get('VERSION_ID', ''), hostkey[1], sudo_rs]
code = base64.urlsafe_b64encode(json.dumps(data, separators=(',', ':')).encode()).decode().rstrip('=')
print('\n' + '=' * 52)
print('SAKURA ANSIBLE | Setup complete')
print('Host: ' + data[1] + ' | Account: ' + data[2])
print('IPv4: ' + ', '.join(ips))
print('\nCopy the following code into the application:\n')
print('SAKURA2:' + code)
print('\n' + '=' * 52)
'''.strip()


def registration_command(key, nonce):
    return ('python3 - ' + shlex.quote(key) + ' ' + shlex.quote(nonce)
            + " <<'SAKURA_PY'\n" + REMOTE + '\nSAKURA_PY')


def scanned_key(ip, port=22):
    result = run(['ssh-keyscan', '-T', '8', '-p', str(port), '-t', 'ed25519', ip], capture_output=True, timeout=15)
    keys = [public_key(' '.join(line.split()[1:3])) for line in result.stdout.splitlines()
            if line and not line.startswith('#') and len(line.split()) >= 3]
    require(len(set(keys)) == 1, 'Could not retrieve a unique Ed25519 host key.')
    return keys[0]


def fingerprint(hostkey):
    import hashlib
    return 'SHA256:' + base64.b64encode(hashlib.sha256(base64.b64decode(hostkey.split()[1])).digest()).decode().rstrip('=')


def known_host_name(ip, port=22):
    return ip if port == 22 else f'[{ip}]:{port}'


def known_key(ip, hostkey, port=22):
    require(not KNOWN.is_symlink(), 'known_hosts must not be a symbolic link.')
    if not KNOWN.exists():
        return False
    existing = run(['ssh-keygen', '-F', known_host_name(ip,port), '-f', str(KNOWN)], capture_output=True, timeout=10)
    if existing.returncode == 0:
        keys = [line.split()[1:3] for line in existing.stdout.splitlines() if not line.startswith('#')]
        require(hostkey.split() in keys, 'Host key conflict in known_hosts. Existing entry preserved.')
        return True
    require(existing.returncode == 1 and not existing.stderr.strip(), 'Could not check known_hosts.')
    return False


def register_ssh(ip, user, key, nonce, password, hostkey):
    ip, user, key = valid_ip(ip), valid_user(user), public_key(key)
    SSH.mkdir(mode=0o700, exist_ok=True)
    known_key(ip, hostkey)
    command = '/usr/bin/python3 - ' + shlex.quote(key) + ' ' + shlex.quote(nonce)
    with tempfile.NamedTemporaryFile(mode='w', prefix='sakura-host-') as pinned, password_helper(password) as helper:
        pinned.write(ip + ' ' + hostkey + '\n'); pinned.flush()
        env = {**os.environ, 'SSH_ASKPASS': helper, 'SSH_ASKPASS_REQUIRE': 'force', 'DISPLAY': 'sakura'}
        result = run([
            'ssh', '-F', '/dev/null', '-T',
            '-o', 'BatchMode=no', '-o', 'ConnectTimeout=10',
            '-o', 'StrictHostKeyChecking=yes',
            '-o', 'GlobalKnownHostsFile=/dev/null',
            '-o', 'UserKnownHostsFile=' + pinned.name,
            '-o', 'HostKeyAlgorithms=ssh-ed25519',
            '-o', 'UpdateHostKeys=no', '-o', 'ForwardAgent=no',
            '-o', 'PubkeyAuthentication=no', '-o', 'PreferredAuthentications=password',
            '-o', 'NumberOfPasswordPrompts=1',
            user + '@' + ip, command,
        ], input=REMOTE + '\n', capture_output=True, timeout=90, env=env, start_new_session=True)
    require(result.returncode == 0, 'SSH registration failed. Check credentials and access. Use manual registration if password login is disabled.')
    codes = [line.strip() for line in result.stdout.splitlines()
             if line.startswith(('SAKURA1:', 'SAKURA2:'))]
    require(len(codes) == 1, 'No unique registration code received.')
    data = decode(codes[0], nonce)
    require(data['user'] == user and ip in data['ips'],
            'Server response does not match the address or SSH account. Use manual registration.')
    require(data['hostkey'] == hostkey, 'Returned host key differs from the verified SSH key.')
    return data


def decode(code, nonce):
    code = ''.join(code.split())
    require(code.startswith(('SAKURA1:', 'SAKURA2:')) and len(code) < 16000, 'Invalid registration code.')
    payload = code[8:]
    data = json.loads(base64.b64decode(payload + '=' * (-len(payload) % 4), altchars=b'-_', validate=True))
    if code.startswith('SAKURA2:'):
        fields = ('nonce', 'hostname', 'user', 'ips', 'os', 'version', 'hostkey', 'sudo_ws')
        require(isinstance(data, list) and len(data) == len(fields), 'Invalid code format.')
        data = dict(zip(fields, data))
        require(isinstance(data['hostkey'], str), 'Invalid host key.')
        data['hostkey'] = 'ssh-ed25519 ' + data['hostkey']
    require(isinstance(data, dict) and data.get('nonce') == nonce, 'Code does not belong to this registration session.')
    valid_name(data['hostname'])
    valid_user(data['user'])
    require(isinstance(data['ips'], list) and 0 < len(data['ips']) <= 64, 'Missing valid IP list.')
    data['ips'] = list(dict.fromkeys(valid_ip(ip) for ip in data['ips']))
    require(data['os'] in OS_GROUPS and isinstance(data['sudo_ws'], bool), 'Unsupported OS or sudo.')
    require(isinstance(data['version'], str) and re.fullmatch(r'[0-9.]{0,32}', data['version']), 'Invalid OS version.')
    data['hostkey'] = public_key(data['hostkey'])
    return data


def choose_ip(ips):
    for i, ip in enumerate(ips, 1):
        print(f'  {i}. {ip}')
    choice = ask('Address number', '1' if len(ips) == 1 else None)
    require(choice.isdecimal() and 1 <= int(choice) <= len(ips), 'Invalid address selection.')
    return ips[int(choice)-1]


def environment(default='test'):
    value = ask('Environment (test/production)', default)
    require(value in ENV_GROUPS, 'Choose test or production.')
    return value


def ssh_verify(ip, user, hostkey, port=22):
    # The copied public host key is the trust anchor, not ssh-keyscan.
    existing = known_key(ip, hostkey, port)
    endpoint = known_host_name(ip,port)
    with tempfile.NamedTemporaryFile(mode='w', prefix='sakura-host-') as f:
        f.write(endpoint + ' ' + hostkey + '\n')
        f.flush()
        result = run(['ssh', '-F', '/dev/null', '-p', str(port), '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
                      '-o', 'StrictHostKeyChecking=yes', '-o', 'GlobalKnownHostsFile=/dev/null',
                      '-o', 'UserKnownHostsFile=' + f.name, '-o', 'HostKeyAlgorithms=ssh-ed25519',
                      '-o', 'IdentitiesOnly=yes', '-i', str(KEY), user + '@' + ip,
                      '/usr/bin/python3 -c ' + shlex.quote('import sys; assert sys.version_info >= (3,9); print("SAKURA_OK")')],
                     capture_output=True, timeout=25)
        require(result.returncode == 0 and 'SAKURA_OK' in result.stdout.splitlines(), 'SSH/Python test failed. Check ssh-agent, network and host key.\n' + result.stderr.strip())
    if not existing:
        SSH.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(KNOWN, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'a') as f:
            f.write('\n' + endpoint + ' ' + hostkey + '\n')



import curses
import textwrap


class Cancel(Exception):
    pass


class UI:
    def __init__(self, screen):
        self.s = screen
        self.s.keypad(True)
        curses.set_escdelay(40)
        self.accent = curses.A_BOLD
        self.focus = curses.A_REVERSE | curses.A_BOLD
        if curses.has_colors():
            curses.start_color()
            curses.use_default_colors()
            curses.init_pair(1, curses.COLOR_MAGENTA, -1)
            self.accent = curses.color_pair(1) | curses.A_BOLD
        self.cursor(False)

    def cursor(self, visible):
        try:
            curses.curs_set(int(visible))
        except curses.error:
            pass

    def put(self, y, x, text, attr=0):
        h, w = self.s.getmaxyx()
        if 0 <= y < h and 0 <= x < w - 1:
            text = ''.join(c if c.isprintable() else ' ' for c in str(text))
            try:
                self.s.addnstr(y, x, text, w - x - 1, attr)
            except curses.error:
                pass

    def frame(self, title, footer):
        self.s.erase()
        h, w = self.s.getmaxyx()
        self.put(0, 2, 'Sakura Ansible', self.accent)
        self.put(1, 2, '-' * max(0, w - 5))
        self.put(2, 2, title, curses.A_BOLD)
        self.put(h - 2, 2, '-' * max(0, w - 5))
        self.put(h - 1, 2, footer)
        return h, w

    def key(self):
        return self.s.get_wch()

    def menu(self, title, options, start=0, hint='', columns=False):
        if not options:
            self.message(title, 'No items available.')
            raise Cancel()
        idx = min(start, len(options)-1)
        while True:
            h, w = self.frame(title, '↑↓ / Tab: select   Enter: open   Esc: back')
            if h < 9 or w < 32:
                self.put(4, 2, 'Enlarge the terminal.')
                self.s.refresh()
                if self.key() == '\x1b':
                    raise Cancel()
                continue
            if hint:
                self.put(3, 2, hint(w) if callable(hint) else hint)
            first = 5 if hint else 4
            count = max(1, h - first - 3)
            offset = min(max(0, idx - count + 1), max(0, len(options)-count))
            for i in range(offset, min(len(options), offset+count)):
                label = options[i](w) if callable(options[i]) else options[i]
                row = ('> ' if i == idx else '  ') + label
                self.put(first+i-offset, 2, row.ljust(max(0, w-5)), self.focus if i == idx else 0)
            self.put(h-3, 2, f'{idx+1} / {len(options)}')
            self.s.refresh()
            key = self.key()
            if key in (curses.KEY_UP, curses.KEY_BTAB): idx = (idx-1) % len(options)
            elif key in (curses.KEY_DOWN, '\t'): idx = (idx+1) % len(options)
            elif key == curses.KEY_HOME: idx = 0
            elif key == curses.KEY_END: idx = len(options)-1
            elif key == curses.KEY_PPAGE: idx = max(0, idx-count)
            elif key == curses.KEY_NPAGE: idx = min(len(options)-1, idx+count)
            elif key in ('\n', '\r', curses.KEY_ENTER): return idx
            elif key == '\x1b': raise Cancel()

    def message(self, title, body, confirm=None):
        offset = 0
        while True:
            footer = ('↑↓ / PgUp / PgDn: scroll   Enter: ' + confirm + '   Esc: cancel'
                      if confirm else '↑↓ / PgUp / PgDn: scroll   Enter / Esc: back')
            h, w = self.frame(title, footer)
            lines = [part for line in str(body).splitlines() for part in (textwrap.wrap(line, max(1,w-5), replace_whitespace=False) or [''])]
            count = max(1, h-7)
            offset = min(offset, max(0,len(lines)-count))
            for i, line in enumerate(lines[offset:offset+count]):
                self.put(4+i,2,line)
            self.put(h-3,2,f'Lines {offset+1}–{min(len(lines),offset+count)} / {len(lines)}' if lines else '')
            self.s.refresh()
            key = self.key()
            if key == '\x1b':
                return False
            if key in ('\n','\r',curses.KEY_ENTER):
                return True
            if key == curses.KEY_UP: offset = max(0,offset-1)
            if key == curses.KEY_DOWN: offset += 1
            if key == curses.KEY_PPAGE: offset = max(0,offset-count)
            if key == curses.KEY_NPAGE: offset += count
            if key == curses.KEY_HOME: offset = 0
            if key == curses.KEY_END: offset = len(lines)

    def input(self, title, label, default='', secret=False):
        value = default
        pos = len(value)
        self.cursor(True)
        try:
            while True:
                h,w = self.frame(title, 'Enter: apply   Esc: cancel   Ctrl+U: clear')
                if h < 9 or w < 32:
                    self.put(4,2,'Enlarge the terminal.')
                    self.s.refresh()
                    if self.key() == '\x1b': raise Cancel()
                    continue
                self.put(4,2,label)
                width = max(1,w-6)
                start = max(0,pos-width+1)
                display = '*' * len(value) if secret else value
                self.put(6,2,display[start:start+width].ljust(width),curses.A_REVERSE)
                self.s.move(6,2+pos-start)
                self.s.refresh()
                key = self.key()
                if key == '\x1b': raise Cancel()
                if key in ('\r','\n',curses.KEY_ENTER): return value if secret else value.strip()
                if key == curses.KEY_LEFT: pos = max(0,pos-1)
                elif key == curses.KEY_RIGHT: pos = min(len(value),pos+1)
                elif key == curses.KEY_HOME: pos = 0
                elif key == curses.KEY_END: pos = len(value)
                elif key in (curses.KEY_BACKSPACE,'\x7f','\b') and pos:
                    value = value[:pos-1]+value[pos:]; pos -= 1
                elif key == curses.KEY_DC: value = value[:pos]+value[pos+1:]
                elif key == '\x15': value = ''; pos = 0
                elif isinstance(key,str) and key.isprintable() and len(value)<16000:
                    value = value[:pos]+key+value[pos:]; pos += 1
        finally:
            self.cursor(False)

    def yes(self, title, question):
        return self.menu(title, ['Cancel', 'Confirm'], hint=question) == 1

    def busy(self, text):
        self.frame('Running', 'Waiting for command results.')
        self.put(4,2,text)
        self.s.refresh()

    def external(self, func):
        # Leave the alternate screen so long commands can be copied without clipping.
        curses.def_prog_mode()
        curses.endwin()
        try:
            return func()
        finally:
            curses.reset_prog_mode()
            self.s.keypad(True)
            self.cursor(False)
            self.s.clearok(True)
            self.s.refresh()


def host_label(name, rec):
    a = rec['attrs']
    address = a.get('ansible_host','local' if a.get('ansible_connection')=='local' else name)
    env = ', '.join(g for g in rec['groups'] if g in ENV_GROUPS) or '-'
    return f'{name:<18} {address:<16} {env}'


def sudo_columns(width, name, address, env, vault, result):
    if width >= 77:
        return f'{name[:17]:<18} {address[:15]:<16} {env[:10]:<11} {vault:<10} {result}'
    if width >= 56:
        return f'{name[:18]:<19} {vault:<10} {result:<9} {env[:10]}'
    return f'{name[:max(5,width-27)]:<{max(5,width-27)}} {vault:<10} {result}'


def sudo_host_label(name, rec, width, status):
    attrs = rec['attrs']
    address = attrs.get('ansible_host','local' if attrs.get('ansible_connection')=='local' else name)
    env = ', '.join(g for g in rec['groups'] if g in ENV_GROUPS) or '-'
    return sudo_columns(width,name,address,env,access_label(status[0]),access_label(status[1]))


def select_host(ui, title, hosts, all_hosts=False, show_sudo=False):
    names = sorted(hosts)
    if show_sudo:
        options = [lambda w, n=n, st=sudo_status(n,hosts[n]): sudo_host_label(n,hosts[n],w,st)
                   for n in names]
        hint = lambda w: '  ' + sudo_columns(w,'HOST','ADDRESS','ENVIRONMENT','PASSWORD','SUDO')
    else:
        options = [host_label(n,hosts[n]) for n in names]
        hint = '  HOST               ADDRESS          ENVIRONMENT'
    if all_hosts:
        names.insert(0,'all'); options.insert(0,'All servers')
    return names[ui.menu(title,options,hint=hint)]


def select_env(ui, default='test'):
    return ENV_GROUPS[ui.menu('Environment',['Test (test)','Production (production)'],start=ENV_GROUPS.index(default))]


def browse(ui):
    _,_,hosts = load()
    if not hosts:
        ui.message('Servers','Inventory is empty. Select Add server.'); return
    while True:
        try: alias = select_host(ui,'Servers',hosts)
        except Cancel: return
        rec = hosts[alias]
        ui.message(alias,'Groups: '+', '.join(rec['groups'])+'\n'+sudo_description(alias,rec)+'\n\n'+'\n'.join(f'{k}: {v}' for k,v in rec['attrs'].items() if k in ('ansible_host','ansible_user','ansible_connection','ansible_become_exe','ansible_port','ansible_python_interpreter')))


def add_ui(ui):
    old,_,hosts = load()
    key = public_key(KEY.read_text())
    nonce = secrets.token_urlsafe(18)
    password = None
    method = ui.menu('Add server', ['Direct SSH', 'Manual (registration code)'],
                     hint='Direct SSH does not require copying a script or code.')
    if method == 0:
        ip = valid_ip(ui.input('SSH connection', 'Server IPv4 address'))
        require(all(h['attrs'].get('ansible_host', n) != ip for n,h in hosts.items()),
                'Address already in inventory.')
        user = valid_user(ui.input('SSH connection', 'SSH user (not root)'))
        ui.busy('Retrieving SSH host key...')
        hostkey = scanned_key(ip)
        if not known_key(ip, hostkey):
            ui.message('Verify SSH identity',
                       f'Target: {user}@{ip}\n\nHost key fingerprint:\n{fingerprint(hostkey)}\n\n'
                       'Compare with the result on a trusted server console:\n'
                       'ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub\n\n'
                       'Do not confirm if fingerprints differ.')
            require(ui.input('Confirm fingerprint', 'Enter fingerprint from trusted console (SHA256:...)') == fingerprint(hostkey), 'Fingerprint mismatch. Password was not sent.')
        ui.message('SSH setup', f'Target: {user}@{ip}\n\n'
                   'We will add the Ansible public key and test sudo with the same password. '
                   'Sudo and SSH configuration are not modified.\n\n'
                   'The access key may remain on the host if registration is cancelled.')
        if not ui.yes('SSH connection', f'Prepare {user}@{ip}?'): raise Cancel()
        unlock(ui, create=True)
        password = ui.input('Authentication', 'SSH and sudo password for '+user, secret=True)
        ui.busy('Setting up the account over SSH...')
        data = register_ssh(ip,user,key,nonce,password,hostkey)
    else:
        def exchange():
            print('\nSakura Ansible / Add server\n')
            print('Copy the entire block from python3 through SAKURA_PY.')
            print('Paste it into the new server terminal as a non-root SSH user (without sudo).\n')
            print(registration_command(key,nonce))
            print('\nPaste the SAKURA2:... line from the output. Empty Enter cancels.')
            return input('Code: ').strip()
        code = ui.external(exchange)
        if not code: raise Cancel()
        data = decode(code,nonce)
        ip = data['ips'][ui.menu('Server address',data['ips'])]
    alias = valid_name(ui.input('New server', 'Inventory name', data['hostname']))
    from sakura_server_cli import fresh_alias
    fresh_alias(sys.modules[__name__], alias)
    env = select_env(ui)
    attrs = {'ansible_host':ip,'ansible_user':data['user']}
    if data['sudo_ws']: attrs['ansible_become_exe']='/usr/bin/sudo.ws'
    new = insert(old,alias,attrs,[OS_GROUPS[data['os']],env])
    ui.message('Registration details', f'Host: {alias}\nAddress: {ip}\nUser: {data["user"]}\nOS: {data["os"]} {data["version"]}\nEnvironment: {env}\n\nSSH host key:\n{data["hostkey"]}')
    if not ui.yes('Add',f'Add {alias} and authorize configured automation key? '
                  'Public keys may remain if saving fails.'): raise Cancel()
    ui.busy('Verifying host key and SSH...')
    ssh_verify(ip,data['user'],data['hostkey'])
    unlock(ui, create=True)
    if password is None:
        password = ui.input('Authentication', 'Sudo password for '+data['user'], secret=True)
    require(password and not any(c in password for c in '\r\n\0'), 'Invalid sudo password.')
    encrypted = encrypt_password(password)
    password = None
    ui.busy('Ansible ping...')
    with tempfile.NamedTemporaryFile(mode='w',suffix='.ini',dir=ROOT) as f:
        f.write(new); f.flush()
        verify_effective_connection(alias, f.name, attrs)
        check_ping(alias, f.name)
        ui.busy('Checking sudo via Ansible (id -u)...')
        check_sudo(alias, f.name, encrypted)
        from sakura_ssh_access import prepare
        ui.busy('Authorizing and testing automation access...')
        automation = prepare(sys.modules[__name__], alias, f.name, attrs, encrypted,
                             hostkey=data['hostkey'])
    ui.busy('Validating and saving inventory...')
    path = save_vault(alias, encrypted)
    try:
        save(old,new)
    except BaseException:
        path.unlink()
        raise
    recorded = record_sudo_status(alias,parse(new)[1][alias],encrypted,'PASS')
    ui.message('Server added',alias+' saved.\nAnsible ping: PASS.\nSudo: PASS (uid=0).\nAutomation SSH and sudo: '+('PASS' if automation else 'NOT CONFIGURED')+'.\nSudo password encrypted in host_vars/'+alias+'/sakura-vault.yml.\nInventory backup: backups/'+status_note(recorded))


def retest_sudo(ui, alias, rec):
    unlock(ui, create=True)
    encrypted = saved_ciphertext(alias)
    ui.busy('Checking stored sudo (id -u)...')
    try:
        check_sudo(alias, INV, encrypted)
    except (ValueError, OSError, subprocess.SubprocessError):
        recorded = record_sudo_status(alias,rec,encrypted,'BLAD')
        ui.message('Sudo test: FAIL', alias+'\nCould not confirm uid=0. Check SSH, sudo and password. Stored password unchanged.'+status_note(recorded))
        return
    recorded = record_sudo_status(alias,rec,encrypted,'PASS')
    ui.message('Sudo test: PASS', alias+'\nObtained uid=0. Stored password unchanged.'+status_note(recorded))


def sudo_ui(ui):
    while True:
        _,_,hosts=load()
        try:
            alias=select_host(ui,'Sudo password / Vault',hosts,show_sudo=True)
        except Cancel:
            return
        rec=hosts[alias]
        vault,_,_=sudo_status(alias,rec)
        try:
            if vault == 'Zapisane':
                action=ui.menu(alias,['Test stored password','Change sudo password','Test details','Back'],
                               hint='Last result: '+access_label(sudo_status(alias,rec)[1]))
                if action==0:
                    retest_sudo(ui,alias,rec)
                    continue
                if action==2:
                    ui.message(alias,sudo_description(alias,rec))
                    continue
                if action==3:
                    continue
            elif vault != 'Brak':
                ui.message(alias,'Invalid Vault file. Will not be overwritten.')
                continue
            unlock(ui, create=True)
            password=ui.input('Sudo password', 'Administrative account password on '+alias, secret=True)
            require(password and not any(c in password for c in '\r\n\0'), 'Invalid sudo password.')
            encrypted=encrypt_password(password)
            password=None
            ui.busy('Checking sudo via Ansible (id -u)...')
            check_sudo(alias, INV, encrypted)
            save_vault(alias, encrypted)
            recorded=record_sudo_status(alias,rec,encrypted,'PASS')
            ui.message('Sudo password saved', alias+'\nSudo: PASS (uid=0).\nEncrypted file: host_vars/'+alias+'/sakura-vault.yml'+status_note(recorded))
        except Cancel:
            continue
        except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError) as e:
            ui.message('Error',str(e))


def connection_changed(old, new):
    return any(old.get(k) != new.get(k) for k in ('ansible_host','ansible_user','ansible_port'))


def host_vars_moves(alias, name):
    if alias == name:
        return []
    root = ROOT/'host_vars'
    require(not root.is_symlink(), 'host_vars is a symbolic link.')
    moves=[]
    for suffix in ('', '.yml', '.yaml', '.json'):
        source, target = root/(alias+suffix), root/(name+suffix)
        require(not target.exists() and not target.is_symlink(),
                'host_vars already exists for the new name. Refusing to overwrite.')
        if source.exists() or source.is_symlink():
            require(not source.is_symlink() and (source.is_file() or source.is_dir()),
                    'Unsupported host_vars file. Rename manually.')
            moves.append((source,target))
    return moves


def verify_edit_target(ui, attrs):
    ip=valid_ip(attrs['ansible_host'])
    user=valid_user(attrs['ansible_user'])
    port=valid_port(attrs.get('ansible_port','22'))
    ui.busy('Verifying new SSH connection...')
    hostkey=scanned_key(ip,port)
    if not known_key(ip,hostkey,port):
        ui.message('Verify SSH identity',
                   f'Target: {user}@{ip}:{port}\nFingerprint: {fingerprint(hostkey)}\n\n'
                   'Compare on a trusted server console:\n'
                   'ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub')
        require(ui.input('Confirm fingerprint','Enter SHA256 fingerprint from console')==fingerprint(hostkey),
                'Fingerprint mismatch. Inventory unchanged.')
    ui.busy('Testing SSH key and Python...')
    ssh_verify(ip,user,hostkey,port)
    return hostkey


def verify_effective_connection(alias, inventory, attrs):
    result=ansible_run(['ansible-inventory','-i',str(inventory),'--host',alias],
                       capture_output=True,timeout=30)
    require(result.returncode==0, 'Could not check effective host variables.')
    effective=json.loads(result.stdout)
    for k in ('ansible_host','ansible_user','ansible_port'):
        expected=attrs.get(k,'22' if k=='ansible_port' else '')
        actual=effective.get(k,22 if k=='ansible_port' else '')
        require(str(actual)==str(expected),
                'Host or group variables override '+k+'. Inventory unchanged.')
    require(effective.get('ansible_connection','ssh') in ('ssh','smart'),
            'Connection editing is available only for SSH.')


def commit_host_edit(old, new, alias, name, changed=False, encrypted=None, hostkey=None):
    moves=host_vars_moves(alias,name)
    old_rec=parse(old)[1][alias]
    new_rec=parse(new)[1][name]
    previous_status=sudo_status(alias,old_rec)
    previous_cipher=None
    if encrypted is not None:
        previous_cipher=saved_ciphertext(alias)
    moved=[]
    written=False
    try:
        for source,target in moves:
            source.rename(target)
            moved.append((source,target))
        from sakura_ssh_access import configured_key, prepare
        automation = (new_rec['attrs'].get('ansible_connection') != 'local' and
                      configured_key(ROOT) is not None)
        if changed or automation:
            with tempfile.NamedTemporaryFile(mode='w',suffix='.ini',dir=ROOT) as f:
                f.write(new); f.flush()
                verify_effective_connection(name,f.name,new_rec['attrs'])
                check_ping(name,f.name)
                if encrypted is not None:
                    check_sudo(name,f.name,encrypted)
                if automation:
                    prepare(sys.modules[__name__], name, f.name, new_rec['attrs'],
                            encrypted if encrypted is not None else saved_ciphertext(name),
                            install=changed, hostkey=hostkey)
            if encrypted is not None:
                save_vault(name,encrypted)
                written=True
        save(old,new)
    except BaseException:
        if written:
            save_vault(name,previous_cipher)
        for source,target in reversed(moved):
            target.rename(source)
        raise
    if changed:
        if encrypted is not None:
            record_sudo_status(name,new_rec,encrypted,'PASS')
    elif alias != name and previous_status[1] in ('PASS','BLAD'):
        # Preserve the date of the real test when only the inventory alias changed.
        source,target=sudo_stamp_path(alias),sudo_stamp_path(name)
        try:
            if source.is_file() and not source.is_symlink() and not target.exists() and not target.is_symlink():
                source.rename(target)
        except OSError:
            pass
    if alias != name:
        source=sudo_stamp_path(alias)
        if not source.parent.is_symlink():
            try: source.unlink(missing_ok=True)
            except OSError: pass


def edit_ui(ui):
    old,_,hosts=load()
    alias=select_host(ui,'Select server to edit',hosts)
    rec=hosts[alias]
    attrs=dict(rec['attrs'])
    local=attrs.get('ansible_connection')=='local'
    name=valid_name(ui.input('Edit '+alias,'Inventory name',alias))
    if not local:
        ip=ui.input('Edit '+alias,'SSH IPv4 address',attrs.get('ansible_host',alias))
        user=ui.input('Edit '+alias,'SSH user',attrs.get('ansible_user',''))
        port=valid_port(ui.input('Edit '+alias,'Port SSH',attrs.get('ansible_port','22')))
        attrs['ansible_host']=valid_ip(ip)
        attrs['ansible_user']=valid_user(user)
        if port!=22 or 'ansible_port' in attrs:
            attrs['ansible_port']=str(port)
    envs=[g for g in rec['groups'] if g in ENV_GROUPS]
    env=select_env(ui,envs[0] if len(envs)==1 else 'test')
    groups=[g for g in rec['groups'] if g not in ENV_GROUPS]
    require(groups,'Host has no OS group.')
    if name==alias and attrs==rec['attrs'] and envs==[env]:
        ui.message('Edit','No changes made.'); return
    new=insert(remove(old,alias),name,attrs,groups+[env])
    host_vars_moves(alias,name)
    if name != alias:
        from sakura_console import Store
        from sakura_server_cli import require_unreferenced
        require_unreferenced(Store(ROOT), alias)
    changed=connection_changed(rec['attrs'],attrs)
    details=f'Name: {alias} -> {name}\nEnvironment: {env}'
    if not local:
        details+=f'\nAddress: {attrs["ansible_host"]}\nUser: {attrs["ansible_user"]}\nPort: {attrs.get("ansible_port","22")}'
    if name!=alias:
        details+='\n\nhost_vars will be moved. Check playbooks referencing the old name.'
    if changed:
        details+='\n\nThe new connection must pass SSH tests. Existing interactive key must be available. The configured automation key will be authorized and tested.'
    ui.message('Review changes',details)
    if not ui.yes('Edit','Save changes?'): return
    unlock(ui)
    encrypted=None
    hostkey=None
    if changed:
        hostkey=verify_edit_target(ui,attrs)
        if vault_path(alias).exists() or vault_path(alias).is_symlink():
            saved_ciphertext(alias)
            unlock(ui,create=True)
            password=ui.input('Sudo password','Sudo password for the new connection',secret=True)
            require(password and not any(c in password for c in '\r\n\0'), 'Invalid sudo password.')
            encrypted=encrypt_password(password)
            password=None
    ui.busy('Testing access and saving inventory...')
    commit_host_edit(old,new,alias,name,changed,encrypted,hostkey)
    ui.message('Saved','Inventory updated. Backup: backups/')

def delete_ui(ui):
    from sakura_console import Store
    from sakura_server_cli import require_unreferenced
    old,_,hosts=load()
    alias=select_host(ui,'Select server to remove',hosts)
    require_unreferenced(Store(ROOT), alias)
    ui.message('Remove',f'{alias}\n\nOnly the inventory entry will be removed. Encrypted Vault, host_vars and SSH access remain intact.')
    if ui.yes('Remove',f'Remove {alias} from inventory?'):
        unlock(ui)
        ui.busy('Validating and saving inventory...')
        save(old,remove(old,alias))
        ui.message('Removed',alias+' removed from inventory. Backup and host_vars retained.')


def test_host_access(alias, rec):
    try:
        check_ping(alias, INV)
    except (ValueError,OSError,subprocess.SubprocessError):
        return 'BLAD','POMIN'
    vault,_,_=sudo_status(alias,rec)
    if vault=='Brak':
        return 'PASS','BRAK HASLA'
    if vault!='Zapisane':
        return 'PASS','BLAD PLIKU'
    try:
        encrypted=saved_ciphertext(alias)
        check_sudo(alias,INV,encrypted)
        sudo='PASS'
    except (ValueError,OSError,subprocess.SubprocessError):
        sudo='BLAD'
    if 'encrypted' in locals() and not record_sudo_status(alias,rec,encrypted,sudo):
        sudo+=' (not saved)'
    return 'PASS',sudo


def test_ui(ui):
    _,_,hosts=load()
    if not hosts:
        ui.message('Access tests','No servers in inventory.')
        return
    alias=select_host(ui,'Test SSH and sudo',hosts,True)
    names=sorted(hosts) if alias=='all' else [alias]
    if alias=='all' and not ui.yes('Test SSH and sudo',f'Test all servers ({len(names)})?'):
        return
    rows=[]
    for i,name in enumerate(names,1):
        ui.busy(f'Test {i}/{len(names)}: {name} (SSH and sudo)')
        ssh,sudo=test_host_access(name,hosts[name])
        from sakura_ssh_access import status
        auto_ssh, auto_sudo = status(sys.modules[__name__], name, hosts[name])
        rows.append(f'{name}: SSH {access_label(ssh)} | sudo {access_label(sudo)}\n'
                    f'  Automation SSH {auto_ssh} | sudo {auto_sudo}')
    ui.message('Access test results','\n'.join(rows)+'\n\n'
               'Sudo PASS: obtained uid=0. SKIP: SSH failed.\n'
               'Tests do not install packages or modify server configuration.')

def tui(screen):
    # Resolve the source directory even when the launcher is a symlink.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from sakura_console import console
    ui = UI(screen)
    options = ['Servers', 'Add server', 'Edit server', 'Remove from inventory',
               'Test SSH and sudo', 'Sudo password / Vault', 'Exit']
    actions = [browse, add_ui, edit_ui, delete_ui, test_ui, sudo_ui]
    console(ui, ROOT, actions, options, lambda: len(load()[2]), Cancel)


def main():
    require(os.geteuid()!=0,'Run as the non-root Ansible user, without sudo.')
    if sys.argv[1:] and sys.argv[1:] not in (['--setup-vault'], ['--check-vault']):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from sakura_cli import main as cli_main
        raise SystemExit(cli_main(ROOT, sys.modules[__name__], sys.argv[1:]))
    for cmd in ('ansible','ansible-inventory','ansible-vault','ssh','ssh-keygen','ssh-keyscan'):
        require(shutil.which(cmd),'Command not found: '+cmd)
    load()
    if sys.argv[1:] == ['--setup-vault']:
        setup_vault()
        return
    if sys.argv[1:] == ['--check-vault']:
        check_vault()
        return
    require(not sys.argv[1:], 'Usage: sakura-inventory.py [--setup-vault | --check-vault]')
    curses.wrapper(tui)


if __name__=='__main__':
    try: main()
    except (ValueError,OSError,KeyboardInterrupt,EOFError,curses.error,subprocess.SubprocessError,TypeError,KeyError) as e:
        print('Error or interruption:',str(e))
        raise SystemExit(1)
, result.stdout, re.M),
            'Automation sudo test failed. Password was not saved.' if automation_key is not None else
            'Sudo test failed. Check permissions, password, ssh-agent and ansible_become_exe. Password was not saved.')


def ask(label, default=None):
    value = input(label + (f' [{default}]' if default is not None else '') + ': ').strip()
    return value or default or ''


def confirm(label):
    return ask(label + ' (y/N)').lower() == 'y'


def valid_name(value):
    require(isinstance(value, str) and re.fullmatch(NAME, value) and value not in ('all', 'ungrouped', 'localhost'), 'Invalid hostname.')
    return value


def valid_user(value):
    require(isinstance(value, str) and re.fullmatch(USER, value) and value != 'root', 'A non-root SSH account is required.')
    return value


def valid_ip(value):
    ip = ipaddress.ip_address(value)
    require(ip.version == 4 and not (ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local), 'An IPv4 host address is required.')
    return str(ip)


def valid_port(value):
    require(isinstance(value, str) and value.isascii() and value.isdecimal()
            and len(value) <= 5 and 1 <= int(value) <= 65535,
            'SSH port must be between 1 and 65535.')
    return int(value)


def public_key(value):
    require(isinstance(value, str), 'Invalid SSH key.')
    parts = value.split()
    require(len(parts) >= 2 and parts[0] == 'ssh-ed25519', 'An Ed25519 SSH key is required.')
    raw = base64.b64decode(parts[1], validate=True)
    require(len(raw) == 51 and raw[:19] == b'\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20', 'Invalid Ed25519 key.')
    return ' '.join(parts[:2])


def parse(text):
    sections, hosts = {}, {}
    group_names = {'all', 'ungrouped'}
    group = None
    for i, line in enumerate(text.splitlines()):
        stripped = line.strip()
        if not stripped or stripped.startswith(('#', ';')):
            continue
        header = re.fullmatch(r'\[([a-zA-Z0-9_]+(?::(?:vars|children))?)\]', stripped)
        if header:
            group = header[1]
            require(group not in sections, 'Duplicate inventory section: ' + group)
            sections[group] = i
            group_names.add(group.split(':', 1)[0])
            continue
        if group and ':' in group:
            if group.endswith(':children'):
                children = shlex.split(stripped, comments=True)
                require(len(children) == 1 and re.fullmatch(r'[A-Za-z0-9_]+', children[0]),
                        'Unsupported inventory child group.')
                group_names.add(children[0])
            continue
        require(group is not None, 'Host outside a group. Unsupported inventory format.')
        tokens = shlex.split(stripped, comments=True)
        if not tokens:
            continue
        alias = valid_name(tokens[0])
        attrs = {}
        for token in tokens[1:]:
            require('=' in token, 'Unsupported host entry: ' + alias)
            k, v = token.split('=', 1)
            attrs[k] = v
        rec = hosts.setdefault(alias, {'groups': [], 'attrs': {}, 'rows': []})
        require(group not in rec['groups'], 'Duplicate host in group: ' + alias)
        for k, v in attrs.items():
            require(k not in rec['attrs'] or rec['attrs'][k] == v, 'Conflicting host variables: ' + alias)
        rec['attrs'].update(attrs)
        rec['groups'].append(group)
        rec['rows'].append(i)
    require(not group_names.intersection(hosts), 'Inventory host and group names must be distinct.')
    return sections, hosts


def load():
    require(INV.is_file() and not INV.is_symlink(), 'Missing regular inventory.ini file.')
    text = INV.read_text()
    sections, hosts = parse(text)
    return text, sections, hosts


def insert(text, alias, attrs, groups):
    sections, hosts = parse(text)
    valid_name(alias)
    require(alias not in hosts and alias not in {g.split(':', 1)[0] for g in sections}, 'Hostname already in use.')
    addr = attrs.get('ansible_host')
    require(not addr or all(h['attrs'].get('ansible_host', n) != addr for n, h in hosts.items()), 'Address already in inventory.')
    require(groups and all(g in sections and ':' not in g for g in groups), 'Required inventory group missing.')
    lines = text.splitlines()
    for group in sorted(groups, key=lambda g: sections[g], reverse=True):
        entry = alias
        if group == groups[0]:
            entry += ''.join(' ' + shlex.quote(k + '=' + v) for k, v in attrs.items())
        lines.insert(sections[group] + 1, entry)
    candidate = '\n'.join(lines) + '\n'
    parse(candidate)
    return candidate


def remove(text, alias):
    _, hosts = parse(text)
    rows = set(hosts[alias]['rows'])
    return '\n'.join(line for i, line in enumerate(text.splitlines()) if i not in rows) + '\n'


def save(old, new):
    parse(new)
    require(INV.is_file() and not INV.is_symlink() and INV.read_text() == old,
            'Inventory changed during editing. Try again.')
    backups = ROOT / 'backups'
    backups.mkdir(mode=0o700, exist_ok=True)
    info = backups.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o022,
            'Unsafe inventory backup directory.')
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    backup = backups / ('inventory-' + stamp + '.ini')
    fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(old)
    fd, temp = tempfile.mkstemp(prefix='.inventory-', suffix='.ini', dir=ROOT)
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(new)
            f.flush()
            os.fsync(f.fileno())
        check = ansible_run(['ansible-inventory', '-i', temp, '--list'], capture_output=True, timeout=30)
        require(check.returncode == 0 and not check.stderr.strip(), 'Ansible rejected the new inventory. Check ansible-inventory --graph.')
        effective = json.loads(check.stdout)
        expected = set(parse(new)[1])
        actual = {host for group, data in effective.items()
                  if group != '_meta' and isinstance(data, dict)
                  for host in data.get('hosts', [])}
        require(actual == expected, 'Ansible inventory host set differs from proposed inventory.')
        require(INV.is_file() and not INV.is_symlink() and INV.read_text() == old,
                'Inventory changed during validation.')
        os.replace(temp, INV)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    return backup


REMOTE = r'''
import os, sys, json, base64, socket, pwd, subprocess, shlex, stat
from pathlib import Path
if os.geteuid() == 0:
    sys.exit('Run as the target non-root SSH user, without sudo.')
if sys.version_info < (3, 9):
    sys.exit('Ansible 2.20 requires Python 3.9 or later.')
key, nonce = sys.argv[1:3]
if not Path('/usr/bin/python3').is_file():
    sys.exit('Missing /usr/bin/python3.')
osinfo = {}
for line in Path('/etc/os-release').read_text().splitlines():
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        words = shlex.split(v)
        osinfo[k] = words[0] if words else ''
if osinfo.get('ID') not in ('ubuntu', 'ol'):
    sys.exit('Supported systems: Ubuntu and Oracle Linux.')
addresses = json.loads(subprocess.check_output(['ip', '-j', '-4', 'addr', 'show'], universal_newlines=True))
ips = sorted(set(a['local'] for iface in addresses for a in iface.get('addr_info', []) if a.get('scope') == 'global'))
if not ips:
    sys.exit('No globally scoped IPv4 address.')
hostkey = Path('/etc/ssh/ssh_host_ed25519_key.pub').read_text().split()[:2]
if len(hostkey) != 2 or hostkey[0] != 'ssh-ed25519':
    sys.exit('Missing Ed25519 host key.')
sudo = subprocess.run(['sudo', '--version'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
sudo_rs = sudo.stdout.startswith('sudo-rs')
if sudo_rs and not Path('/usr/bin/sudo.ws').is_file():
    sys.exit('Detected sudo-rs without sudo.ws. Configure sudo first.')
ssh = Path.home() / '.ssh'
if ssh.is_symlink():
    sys.exit('The .ssh directory is a symbolic link.')
ssh.mkdir(mode=0o700, exist_ok=True)
ssh.chmod(0o700)
authorized = ssh / 'authorized_keys'
fd = os.open(str(authorized), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
with os.fdopen(fd, 'r+') as f:
    if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
        sys.exit('authorized_keys is not a regular file.')
    os.fchmod(f.fileno(), 0o600)
    previous = f.read()
    # Do not bypass restrictions on an already authorized key.
    if key.split()[1] not in previous.split():
        f.write(('\n' if previous and not previous.endswith('\n') else '') + key + '\n')
data = [nonce, socket.gethostname(), pwd.getpwuid(os.getuid()).pw_name,
        ips, osinfo['ID'], osinfo.get('VERSION_ID', ''), hostkey[1], sudo_rs]
code = base64.urlsafe_b64encode(json.dumps(data, separators=(',', ':')).encode()).decode().rstrip('=')
print('\n' + '=' * 52)
print('SAKURA ANSIBLE | Setup complete')
print('Host: ' + data[1] + ' | Account: ' + data[2])
print('IPv4: ' + ', '.join(ips))
print('\nCopy the following code into the application:\n')
print('SAKURA2:' + code)
print('\n' + '=' * 52)
'''.strip()


def registration_command(key, nonce):
    return ('python3 - ' + shlex.quote(key) + ' ' + shlex.quote(nonce)
            + " <<'SAKURA_PY'\n" + REMOTE + '\nSAKURA_PY')


def scanned_key(ip, port=22):
    result = run(['ssh-keyscan', '-T', '8', '-p', str(port), '-t', 'ed25519', ip], capture_output=True, timeout=15)
    keys = [public_key(' '.join(line.split()[1:3])) for line in result.stdout.splitlines()
            if line and not line.startswith('#') and len(line.split()) >= 3]
    require(len(set(keys)) == 1, 'Could not retrieve a unique Ed25519 host key.')
    return keys[0]


def fingerprint(hostkey):
    import hashlib
    return 'SHA256:' + base64.b64encode(hashlib.sha256(base64.b64decode(hostkey.split()[1])).digest()).decode().rstrip('=')


def known_host_name(ip, port=22):
    return ip if port == 22 else f'[{ip}]:{port}'


def known_key(ip, hostkey, port=22):
    require(not KNOWN.is_symlink(), 'known_hosts must not be a symbolic link.')
    if not KNOWN.exists():
        return False
    existing = run(['ssh-keygen', '-F', known_host_name(ip,port), '-f', str(KNOWN)], capture_output=True, timeout=10)
    if existing.returncode == 0:
        keys = [line.split()[1:3] for line in existing.stdout.splitlines() if not line.startswith('#')]
        require(hostkey.split() in keys, 'Host key conflict in known_hosts. Existing entry preserved.')
        return True
    require(existing.returncode == 1 and not existing.stderr.strip(), 'Could not check known_hosts.')
    return False


def register_ssh(ip, user, key, nonce, password, hostkey):
    ip, user, key = valid_ip(ip), valid_user(user), public_key(key)
    SSH.mkdir(mode=0o700, exist_ok=True)
    known_key(ip, hostkey)
    command = '/usr/bin/python3 - ' + shlex.quote(key) + ' ' + shlex.quote(nonce)
    with tempfile.NamedTemporaryFile(mode='w', prefix='sakura-host-') as pinned, password_helper(password) as helper:
        pinned.write(ip + ' ' + hostkey + '\n'); pinned.flush()
        env = {**os.environ, 'SSH_ASKPASS': helper, 'SSH_ASKPASS_REQUIRE': 'force', 'DISPLAY': 'sakura'}
        result = run([
            'ssh', '-F', '/dev/null', '-T',
            '-o', 'BatchMode=no', '-o', 'ConnectTimeout=10',
            '-o', 'StrictHostKeyChecking=yes',
            '-o', 'GlobalKnownHostsFile=/dev/null',
            '-o', 'UserKnownHostsFile=' + pinned.name,
            '-o', 'HostKeyAlgorithms=ssh-ed25519',
            '-o', 'UpdateHostKeys=no', '-o', 'ForwardAgent=no',
            '-o', 'PubkeyAuthentication=no', '-o', 'PreferredAuthentications=password',
            '-o', 'NumberOfPasswordPrompts=1',
            user + '@' + ip, command,
        ], input=REMOTE + '\n', capture_output=True, timeout=90, env=env, start_new_session=True)
    require(result.returncode == 0, 'SSH registration failed. Check credentials and access. Use manual registration if password login is disabled.')
    codes = [line.strip() for line in result.stdout.splitlines()
             if line.startswith(('SAKURA1:', 'SAKURA2:'))]
    require(len(codes) == 1, 'No unique registration code received.')
    data = decode(codes[0], nonce)
    require(data['user'] == user and ip in data['ips'],
            'Server response does not match the address or SSH account. Use manual registration.')
    require(data['hostkey'] == hostkey, 'Returned host key differs from the verified SSH key.')
    return data


def decode(code, nonce):
    code = ''.join(code.split())
    require(code.startswith(('SAKURA1:', 'SAKURA2:')) and len(code) < 16000, 'Invalid registration code.')
    payload = code[8:]
    data = json.loads(base64.b64decode(payload + '=' * (-len(payload) % 4), altchars=b'-_', validate=True))
    if code.startswith('SAKURA2:'):
        fields = ('nonce', 'hostname', 'user', 'ips', 'os', 'version', 'hostkey', 'sudo_ws')
        require(isinstance(data, list) and len(data) == len(fields), 'Invalid code format.')
        data = dict(zip(fields, data))
        require(isinstance(data['hostkey'], str), 'Invalid host key.')
        data['hostkey'] = 'ssh-ed25519 ' + data['hostkey']
    require(isinstance(data, dict) and data.get('nonce') == nonce, 'Code does not belong to this registration session.')
    valid_name(data['hostname'])
    valid_user(data['user'])
    require(isinstance(data['ips'], list) and 0 < len(data['ips']) <= 64, 'Missing valid IP list.')
    data['ips'] = list(dict.fromkeys(valid_ip(ip) for ip in data['ips']))
    require(data['os'] in OS_GROUPS and isinstance(data['sudo_ws'], bool), 'Unsupported OS or sudo.')
    require(isinstance(data['version'], str) and re.fullmatch(r'[0-9.]{0,32}', data['version']), 'Invalid OS version.')
    data['hostkey'] = public_key(data['hostkey'])
    return data


def choose_ip(ips):
    for i, ip in enumerate(ips, 1):
        print(f'  {i}. {ip}')
    choice = ask('Address number', '1' if len(ips) == 1 else None)
    require(choice.isdecimal() and 1 <= int(choice) <= len(ips), 'Invalid address selection.')
    return ips[int(choice)-1]


def environment(default='test'):
    value = ask('Environment (test/production)', default)
    require(value in ENV_GROUPS, 'Choose test or production.')
    return value


def ssh_verify(ip, user, hostkey, port=22):
    # The copied public host key is the trust anchor, not ssh-keyscan.
    existing = known_key(ip, hostkey, port)
    endpoint = known_host_name(ip,port)
    with tempfile.NamedTemporaryFile(mode='w', prefix='sakura-host-') as f:
        f.write(endpoint + ' ' + hostkey + '\n')
        f.flush()
        result = run(['ssh', '-F', '/dev/null', '-p', str(port), '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
                      '-o', 'StrictHostKeyChecking=yes', '-o', 'GlobalKnownHostsFile=/dev/null',
                      '-o', 'UserKnownHostsFile=' + f.name, '-o', 'HostKeyAlgorithms=ssh-ed25519',
                      '-o', 'IdentitiesOnly=yes', '-i', str(KEY), user + '@' + ip,
                      '/usr/bin/python3 -c ' + shlex.quote('import sys; assert sys.version_info >= (3,9); print("SAKURA_OK")')],
                     capture_output=True, timeout=25)
        require(result.returncode == 0 and 'SAKURA_OK' in result.stdout.splitlines(), 'SSH/Python test failed. Check ssh-agent, network and host key.\n' + result.stderr.strip())
    if not existing:
        SSH.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(KNOWN, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'a') as f:
            f.write('\n' + endpoint + ' ' + hostkey + '\n')



import curses
import textwrap


class Cancel(Exception):
    pass


class UI:
    def __init__(self, screen):
        self.s = screen
        self.s.keypad(True)
        curses.set_escdelay(40)
        self.accent = curses.A_BOLD
        self.focus = curses.A_REVERSE | curses.A_BOLD
        if curses.has_colors():
            curses.start_color()
            curses.use_default_colors()
            curses.init_pair(1, curses.COLOR_MAGENTA, -1)
            self.accent = curses.color_pair(1) | curses.A_BOLD
        self.cursor(False)

    def cursor(self, visible):
        try:
            curses.curs_set(int(visible))
        except curses.error:
            pass

    def put(self, y, x, text, attr=0):
        h, w = self.s.getmaxyx()
        if 0 <= y < h and 0 <= x < w - 1:
            text = ''.join(c if c.isprintable() else ' ' for c in str(text))
            try:
                self.s.addnstr(y, x, text, w - x - 1, attr)
            except curses.error:
                pass

    def frame(self, title, footer):
        self.s.erase()
        h, w = self.s.getmaxyx()
        self.put(0, 2, 'Sakura Ansible', self.accent)
        self.put(1, 2, '-' * max(0, w - 5))
        self.put(2, 2, title, curses.A_BOLD)
        self.put(h - 2, 2, '-' * max(0, w - 5))
        self.put(h - 1, 2, footer)
        return h, w

    def key(self):
        return self.s.get_wch()

    def menu(self, title, options, start=0, hint='', columns=False):
        if not options:
            self.message(title, 'No items available.')
            raise Cancel()
        idx = min(start, len(options)-1)
        while True:
            h, w = self.frame(title, '↑↓ / Tab: select   Enter: open   Esc: back')
            if h < 9 or w < 32:
                self.put(4, 2, 'Enlarge the terminal.')
                self.s.refresh()
                if self.key() == '\x1b':
                    raise Cancel()
                continue
            if hint:
                self.put(3, 2, hint(w) if callable(hint) else hint)
            first = 5 if hint else 4
            count = max(1, h - first - 3)
            offset = min(max(0, idx - count + 1), max(0, len(options)-count))
            for i in range(offset, min(len(options), offset+count)):
                label = options[i](w) if callable(options[i]) else options[i]
                row = ('> ' if i == idx else '  ') + label
                self.put(first+i-offset, 2, row.ljust(max(0, w-5)), self.focus if i == idx else 0)
            self.put(h-3, 2, f'{idx+1} / {len(options)}')
            self.s.refresh()
            key = self.key()
            if key in (curses.KEY_UP, curses.KEY_BTAB): idx = (idx-1) % len(options)
            elif key in (curses.KEY_DOWN, '\t'): idx = (idx+1) % len(options)
            elif key == curses.KEY_HOME: idx = 0
            elif key == curses.KEY_END: idx = len(options)-1
            elif key == curses.KEY_PPAGE: idx = max(0, idx-count)
            elif key == curses.KEY_NPAGE: idx = min(len(options)-1, idx+count)
            elif key in ('\n', '\r', curses.KEY_ENTER): return idx
            elif key == '\x1b': raise Cancel()

    def message(self, title, body, confirm=None):
        offset = 0
        while True:
            footer = ('↑↓ / PgUp / PgDn: scroll   Enter: ' + confirm + '   Esc: cancel'
                      if confirm else '↑↓ / PgUp / PgDn: scroll   Enter / Esc: back')
            h, w = self.frame(title, footer)
            lines = [part for line in str(body).splitlines() for part in (textwrap.wrap(line, max(1,w-5), replace_whitespace=False) or [''])]
            count = max(1, h-7)
            offset = min(offset, max(0,len(lines)-count))
            for i, line in enumerate(lines[offset:offset+count]):
                self.put(4+i,2,line)
            self.put(h-3,2,f'Lines {offset+1}–{min(len(lines),offset+count)} / {len(lines)}' if lines else '')
            self.s.refresh()
            key = self.key()
            if key == '\x1b':
                return False
            if key in ('\n','\r',curses.KEY_ENTER):
                return True
            if key == curses.KEY_UP: offset = max(0,offset-1)
            if key == curses.KEY_DOWN: offset += 1
            if key == curses.KEY_PPAGE: offset = max(0,offset-count)
            if key == curses.KEY_NPAGE: offset += count
            if key == curses.KEY_HOME: offset = 0
            if key == curses.KEY_END: offset = len(lines)

    def input(self, title, label, default='', secret=False):
        value = default
        pos = len(value)
        self.cursor(True)
        try:
            while True:
                h,w = self.frame(title, 'Enter: apply   Esc: cancel   Ctrl+U: clear')
                if h < 9 or w < 32:
                    self.put(4,2,'Enlarge the terminal.')
                    self.s.refresh()
                    if self.key() == '\x1b': raise Cancel()
                    continue
                self.put(4,2,label)
                width = max(1,w-6)
                start = max(0,pos-width+1)
                display = '*' * len(value) if secret else value
                self.put(6,2,display[start:start+width].ljust(width),curses.A_REVERSE)
                self.s.move(6,2+pos-start)
                self.s.refresh()
                key = self.key()
                if key == '\x1b': raise Cancel()
                if key in ('\r','\n',curses.KEY_ENTER): return value if secret else value.strip()
                if key == curses.KEY_LEFT: pos = max(0,pos-1)
                elif key == curses.KEY_RIGHT: pos = min(len(value),pos+1)
                elif key == curses.KEY_HOME: pos = 0
                elif key == curses.KEY_END: pos = len(value)
                elif key in (curses.KEY_BACKSPACE,'\x7f','\b') and pos:
                    value = value[:pos-1]+value[pos:]; pos -= 1
                elif key == curses.KEY_DC: value = value[:pos]+value[pos+1:]
                elif key == '\x15': value = ''; pos = 0
                elif isinstance(key,str) and key.isprintable() and len(value)<16000:
                    value = value[:pos]+key+value[pos:]; pos += 1
        finally:
            self.cursor(False)

    def yes(self, title, question):
        return self.menu(title, ['Cancel', 'Confirm'], hint=question) == 1

    def busy(self, text):
        self.frame('Running', 'Waiting for command results.')
        self.put(4,2,text)
        self.s.refresh()

    def external(self, func):
        # Leave the alternate screen so long commands can be copied without clipping.
        curses.def_prog_mode()
        curses.endwin()
        try:
            return func()
        finally:
            curses.reset_prog_mode()
            self.s.keypad(True)
            self.cursor(False)
            self.s.clearok(True)
            self.s.refresh()


def host_label(name, rec):
    a = rec['attrs']
    address = a.get('ansible_host','local' if a.get('ansible_connection')=='local' else name)
    env = ', '.join(g for g in rec['groups'] if g in ENV_GROUPS) or '-'
    return f'{name:<18} {address:<16} {env}'


def sudo_columns(width, name, address, env, vault, result):
    if width >= 77:
        return f'{name[:17]:<18} {address[:15]:<16} {env[:10]:<11} {vault:<10} {result}'
    if width >= 56:
        return f'{name[:18]:<19} {vault:<10} {result:<9} {env[:10]}'
    return f'{name[:max(5,width-27)]:<{max(5,width-27)}} {vault:<10} {result}'


def sudo_host_label(name, rec, width, status):
    attrs = rec['attrs']
    address = attrs.get('ansible_host','local' if attrs.get('ansible_connection')=='local' else name)
    env = ', '.join(g for g in rec['groups'] if g in ENV_GROUPS) or '-'
    return sudo_columns(width,name,address,env,access_label(status[0]),access_label(status[1]))


def select_host(ui, title, hosts, all_hosts=False, show_sudo=False):
    names = sorted(hosts)
    if show_sudo:
        options = [lambda w, n=n, st=sudo_status(n,hosts[n]): sudo_host_label(n,hosts[n],w,st)
                   for n in names]
        hint = lambda w: '  ' + sudo_columns(w,'HOST','ADDRESS','ENVIRONMENT','PASSWORD','SUDO')
    else:
        options = [host_label(n,hosts[n]) for n in names]
        hint = '  HOST               ADDRESS          ENVIRONMENT'
    if all_hosts:
        names.insert(0,'all'); options.insert(0,'All servers')
    return names[ui.menu(title,options,hint=hint)]


def select_env(ui, default='test'):
    return ENV_GROUPS[ui.menu('Environment',['Test (test)','Production (production)'],start=ENV_GROUPS.index(default))]


def browse(ui):
    _,_,hosts = load()
    if not hosts:
        ui.message('Servers','Inventory is empty. Select Add server.'); return
    while True:
        try: alias = select_host(ui,'Servers',hosts)
        except Cancel: return
        rec = hosts[alias]
        ui.message(alias,'Groups: '+', '.join(rec['groups'])+'\n'+sudo_description(alias,rec)+'\n\n'+'\n'.join(f'{k}: {v}' for k,v in rec['attrs'].items() if k in ('ansible_host','ansible_user','ansible_connection','ansible_become_exe','ansible_port','ansible_python_interpreter')))


def add_ui(ui):
    old,_,hosts = load()
    key = public_key(KEY.read_text())
    nonce = secrets.token_urlsafe(18)
    password = None
    method = ui.menu('Add server', ['Direct SSH', 'Manual (registration code)'],
                     hint='Direct SSH does not require copying a script or code.')
    if method == 0:
        ip = valid_ip(ui.input('SSH connection', 'Server IPv4 address'))
        require(all(h['attrs'].get('ansible_host', n) != ip for n,h in hosts.items()),
                'Address already in inventory.')
        user = valid_user(ui.input('SSH connection', 'SSH user (not root)'))
        ui.busy('Retrieving SSH host key...')
        hostkey = scanned_key(ip)
        if not known_key(ip, hostkey):
            ui.message('Verify SSH identity',
                       f'Target: {user}@{ip}\n\nHost key fingerprint:\n{fingerprint(hostkey)}\n\n'
                       'Compare with the result on a trusted server console:\n'
                       'ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub\n\n'
                       'Do not confirm if fingerprints differ.')
            require(ui.input('Confirm fingerprint', 'Enter fingerprint from trusted console (SHA256:...)') == fingerprint(hostkey), 'Fingerprint mismatch. Password was not sent.')
        ui.message('SSH setup', f'Target: {user}@{ip}\n\n'
                   'We will add the Ansible public key and test sudo with the same password. '
                   'Sudo and SSH configuration are not modified.\n\n'
                   'The access key may remain on the host if registration is cancelled.')
        if not ui.yes('SSH connection', f'Prepare {user}@{ip}?'): raise Cancel()
        unlock(ui, create=True)
        password = ui.input('Authentication', 'SSH and sudo password for '+user, secret=True)
        ui.busy('Setting up the account over SSH...')
        data = register_ssh(ip,user,key,nonce,password,hostkey)
    else:
        def exchange():
            print('\nSakura Ansible / Add server\n')
            print('Copy the entire block from python3 through SAKURA_PY.')
            print('Paste it into the new server terminal as a non-root SSH user (without sudo).\n')
            print(registration_command(key,nonce))
            print('\nPaste the SAKURA2:... line from the output. Empty Enter cancels.')
            return input('Code: ').strip()
        code = ui.external(exchange)
        if not code: raise Cancel()
        data = decode(code,nonce)
        ip = data['ips'][ui.menu('Server address',data['ips'])]
    alias = valid_name(ui.input('New server', 'Inventory name', data['hostname']))
    from sakura_server_cli import fresh_alias
    fresh_alias(sys.modules[__name__], alias)
    env = select_env(ui)
    attrs = {'ansible_host':ip,'ansible_user':data['user']}
    if data['sudo_ws']: attrs['ansible_become_exe']='/usr/bin/sudo.ws'
    new = insert(old,alias,attrs,[OS_GROUPS[data['os']],env])
    ui.message('Registration details', f'Host: {alias}\nAddress: {ip}\nUser: {data["user"]}\nOS: {data["os"]} {data["version"]}\nEnvironment: {env}\n\nSSH host key:\n{data["hostkey"]}')
    if not ui.yes('Add',f'Add {alias} to inventory?'): raise Cancel()
    ui.busy('Verifying host key and SSH...')
    ssh_verify(ip,data['user'],data['hostkey'])
    unlock(ui, create=True)
    if password is None:
        password = ui.input('Authentication', 'Sudo password for '+data['user'], secret=True)
    require(password and not any(c in password for c in '\r\n\0'), 'Invalid sudo password.')
    encrypted = encrypt_password(password)
    password = None
    ui.busy('Ansible ping...')
    with tempfile.NamedTemporaryFile(mode='w',suffix='.ini',dir=ROOT) as f:
        f.write(new); f.flush()
        verify_effective_connection(alias, f.name, attrs)
        check_ping(alias, f.name)
        ui.busy('Checking sudo via Ansible (id -u)...')
        check_sudo(alias, f.name, encrypted)
    ui.busy('Validating and saving inventory...')
    path = save_vault(alias, encrypted)
    try:
        save(old,new)
    except BaseException:
        path.unlink()
        raise
    recorded = record_sudo_status(alias,parse(new)[1][alias],encrypted,'PASS')
    ui.message('Server added',alias+' saved.\nAnsible ping: PASS.\nSudo: PASS (uid=0).\nSudo password encrypted in host_vars/'+alias+'/sakura-vault.yml.\nInventory backup: backups/'+status_note(recorded))


def retest_sudo(ui, alias, rec):
    unlock(ui, create=True)
    encrypted = saved_ciphertext(alias)
    ui.busy('Checking stored sudo (id -u)...')
    try:
        check_sudo(alias, INV, encrypted)
    except (ValueError, OSError, subprocess.SubprocessError):
        recorded = record_sudo_status(alias,rec,encrypted,'BLAD')
        ui.message('Sudo test: FAIL', alias+'\nCould not confirm uid=0. Check SSH, sudo and password. Stored password unchanged.'+status_note(recorded))
        return
    recorded = record_sudo_status(alias,rec,encrypted,'PASS')
    ui.message('Sudo test: PASS', alias+'\nObtained uid=0. Stored password unchanged.'+status_note(recorded))


def sudo_ui(ui):
    while True:
        _,_,hosts=load()
        try:
            alias=select_host(ui,'Sudo password / Vault',hosts,show_sudo=True)
        except Cancel:
            return
        rec=hosts[alias]
        vault,_,_=sudo_status(alias,rec)
        try:
            if vault == 'Zapisane':
                action=ui.menu(alias,['Test stored password','Change sudo password','Test details','Back'],
                               hint='Last result: '+access_label(sudo_status(alias,rec)[1]))
                if action==0:
                    retest_sudo(ui,alias,rec)
                    continue
                if action==2:
                    ui.message(alias,sudo_description(alias,rec))
                    continue
                if action==3:
                    continue
            elif vault != 'Brak':
                ui.message(alias,'Invalid Vault file. Will not be overwritten.')
                continue
            unlock(ui, create=True)
            password=ui.input('Sudo password', 'Administrative account password on '+alias, secret=True)
            require(password and not any(c in password for c in '\r\n\0'), 'Invalid sudo password.')
            encrypted=encrypt_password(password)
            password=None
            ui.busy('Checking sudo via Ansible (id -u)...')
            check_sudo(alias, INV, encrypted)
            save_vault(alias, encrypted)
            recorded=record_sudo_status(alias,rec,encrypted,'PASS')
            ui.message('Sudo password saved', alias+'\nSudo: PASS (uid=0).\nEncrypted file: host_vars/'+alias+'/sakura-vault.yml'+status_note(recorded))
        except Cancel:
            continue
        except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError) as e:
            ui.message('Error',str(e))


def connection_changed(old, new):
    return any(old.get(k) != new.get(k) for k in ('ansible_host','ansible_user','ansible_port'))


def host_vars_moves(alias, name):
    if alias == name:
        return []
    root = ROOT/'host_vars'
    require(not root.is_symlink(), 'host_vars is a symbolic link.')
    moves=[]
    for suffix in ('', '.yml', '.yaml', '.json'):
        source, target = root/(alias+suffix), root/(name+suffix)
        require(not target.exists() and not target.is_symlink(),
                'host_vars already exists for the new name. Refusing to overwrite.')
        if source.exists() or source.is_symlink():
            require(not source.is_symlink() and (source.is_file() or source.is_dir()),
                    'Unsupported host_vars file. Rename manually.')
            moves.append((source,target))
    return moves


def verify_edit_target(ui, attrs):
    ip=valid_ip(attrs['ansible_host'])
    user=valid_user(attrs['ansible_user'])
    port=valid_port(attrs.get('ansible_port','22'))
    ui.busy('Verifying new SSH connection...')
    hostkey=scanned_key(ip,port)
    if not known_key(ip,hostkey,port):
        ui.message('Verify SSH identity',
                   f'Target: {user}@{ip}:{port}\nFingerprint: {fingerprint(hostkey)}\n\n'
                   'Compare on a trusted server console:\n'
                   'ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub')
        require(ui.input('Confirm fingerprint','Enter SHA256 fingerprint from console')==fingerprint(hostkey),
                'Fingerprint mismatch. Inventory unchanged.')
    ui.busy('Testing SSH key and Python...')
    ssh_verify(ip,user,hostkey,port)


def verify_effective_connection(alias, inventory, attrs):
    result=ansible_run(['ansible-inventory','-i',str(inventory),'--host',alias],
                       capture_output=True,timeout=30)
    require(result.returncode==0, 'Could not check effective host variables.')
    effective=json.loads(result.stdout)
    for k in ('ansible_host','ansible_user','ansible_port'):
        expected=attrs.get(k,'22' if k=='ansible_port' else '')
        actual=effective.get(k,22 if k=='ansible_port' else '')
        require(str(actual)==str(expected),
                'Host or group variables override '+k+'. Inventory unchanged.')
    require(effective.get('ansible_connection','ssh') in ('ssh','smart'),
            'Connection editing is available only for SSH.')


def commit_host_edit(old, new, alias, name, changed=False, encrypted=None):
    moves=host_vars_moves(alias,name)
    old_rec=parse(old)[1][alias]
    new_rec=parse(new)[1][name]
    previous_status=sudo_status(alias,old_rec)
    previous_cipher=None
    if encrypted is not None:
        previous_cipher=saved_ciphertext(alias)
    moved=[]
    written=False
    try:
        for source,target in moves:
            source.rename(target)
            moved.append((source,target))
        if changed:
            with tempfile.NamedTemporaryFile(mode='w',suffix='.ini',dir=ROOT) as f:
                f.write(new); f.flush()
                verify_effective_connection(name,f.name,new_rec['attrs'])
                check_ping(name,f.name)
                if encrypted is not None:
                    check_sudo(name,f.name,encrypted)
            if encrypted is not None:
                save_vault(name,encrypted)
                written=True
        save(old,new)
    except BaseException:
        if written:
            save_vault(name,previous_cipher)
        for source,target in reversed(moved):
            target.rename(source)
        raise
    if changed:
        if encrypted is not None:
            record_sudo_status(name,new_rec,encrypted,'PASS')
    elif alias != name and previous_status[1] in ('PASS','BLAD'):
        # Preserve the date of the real test when only the inventory alias changed.
        source,target=sudo_stamp_path(alias),sudo_stamp_path(name)
        try:
            if source.is_file() and not source.is_symlink() and not target.exists() and not target.is_symlink():
                source.rename(target)
        except OSError:
            pass
    if alias != name:
        source=sudo_stamp_path(alias)
        if not source.parent.is_symlink():
            try: source.unlink(missing_ok=True)
            except OSError: pass


def edit_ui(ui):
    old,_,hosts=load()
    alias=select_host(ui,'Select server to edit',hosts)
    rec=hosts[alias]
    attrs=dict(rec['attrs'])
    local=attrs.get('ansible_connection')=='local'
    name=valid_name(ui.input('Edit '+alias,'Inventory name',alias))
    if not local:
        ip=ui.input('Edit '+alias,'SSH IPv4 address',attrs.get('ansible_host',alias))
        user=ui.input('Edit '+alias,'SSH user',attrs.get('ansible_user',''))
        port=valid_port(ui.input('Edit '+alias,'Port SSH',attrs.get('ansible_port','22')))
        attrs['ansible_host']=valid_ip(ip)
        attrs['ansible_user']=valid_user(user)
        if port!=22 or 'ansible_port' in attrs:
            attrs['ansible_port']=str(port)
    envs=[g for g in rec['groups'] if g in ENV_GROUPS]
    env=select_env(ui,envs[0] if len(envs)==1 else 'test')
    groups=[g for g in rec['groups'] if g not in ENV_GROUPS]
    require(groups,'Host has no OS group.')
    if name==alias and attrs==rec['attrs'] and envs==[env]:
        ui.message('Edit','No changes made.'); return
    new=insert(remove(old,alias),name,attrs,groups+[env])
    host_vars_moves(alias,name)
    if name != alias:
        from sakura_console import Store
        from sakura_server_cli import require_unreferenced
        require_unreferenced(Store(ROOT), alias)
    changed=connection_changed(rec['attrs'],attrs)
    details=f'Name: {alias} -> {name}\nEnvironment: {env}'
    if not local:
        details+=f'\nAddress: {attrs["ansible_host"]}\nUser: {attrs["ansible_user"]}\nPort: {attrs.get("ansible_port","22")}'
    if name!=alias:
        details+='\n\nhost_vars will be moved. Check playbooks referencing the old name.'
    if changed:
        details+='\n\nThe new connection must pass SSH tests. Existing public key must be available on the target account.'
    ui.message('Review changes',details)
    if not ui.yes('Edit','Save changes?'): return
    unlock(ui)
    encrypted=None
    if changed:
        verify_edit_target(ui,attrs)
        if vault_path(alias).exists() or vault_path(alias).is_symlink():
            saved_ciphertext(alias)
            unlock(ui,create=True)
            password=ui.input('Sudo password','Sudo password for the new connection',secret=True)
            require(password and not any(c in password for c in '\r\n\0'), 'Invalid sudo password.')
            encrypted=encrypt_password(password)
            password=None
    ui.busy('Testing access and saving inventory...')
    commit_host_edit(old,new,alias,name,changed,encrypted)
    ui.message('Saved','Inventory updated. Backup: backups/')

def delete_ui(ui):
    from sakura_console import Store
    from sakura_server_cli import require_unreferenced
    old,_,hosts=load()
    alias=select_host(ui,'Select server to remove',hosts)
    require_unreferenced(Store(ROOT), alias)
    ui.message('Remove',f'{alias}\n\nOnly the inventory entry will be removed. Encrypted Vault, host_vars and SSH access remain intact.')
    if ui.yes('Remove',f'Remove {alias} from inventory?'):
        unlock(ui)
        ui.busy('Validating and saving inventory...')
        save(old,remove(old,alias))
        ui.message('Removed',alias+' removed from inventory. Backup and host_vars retained.')


def test_host_access(alias, rec):
    try:
        check_ping(alias, INV)
    except (ValueError,OSError,subprocess.SubprocessError):
        return 'BLAD','POMIN'
    vault,_,_=sudo_status(alias,rec)
    if vault=='Brak':
        return 'PASS','BRAK HASLA'
    if vault!='Zapisane':
        return 'PASS','BLAD PLIKU'
    try:
        encrypted=saved_ciphertext(alias)
        check_sudo(alias,INV,encrypted)
        sudo='PASS'
    except (ValueError,OSError,subprocess.SubprocessError):
        sudo='BLAD'
    if 'encrypted' in locals() and not record_sudo_status(alias,rec,encrypted,sudo):
        sudo+=' (not saved)'
    return 'PASS',sudo


def test_ui(ui):
    _,_,hosts=load()
    if not hosts:
        ui.message('Access tests','No servers in inventory.')
        return
    alias=select_host(ui,'Test SSH and sudo',hosts,True)
    names=sorted(hosts) if alias=='all' else [alias]
    if alias=='all' and not ui.yes('Test SSH and sudo',f'Test all servers ({len(names)})?'):
        return
    rows=[]
    for i,name in enumerate(names,1):
        ui.busy(f'Test {i}/{len(names)}: {name} (SSH and sudo)')
        ssh,sudo=test_host_access(name,hosts[name])
        rows.append(f'{name}: SSH {access_label(ssh)} | sudo {access_label(sudo)}')
    ui.message('Access test results','\n'.join(rows)+'\n\n'
               'Sudo PASS: obtained uid=0. SKIP: SSH failed.\n'
               'Tests do not install packages or modify server configuration.')

def tui(screen):
    # Resolve the source directory even when the launcher is a symlink.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from sakura_console import console
    ui = UI(screen)
    options = ['Servers', 'Add server', 'Edit server', 'Remove from inventory',
               'Test SSH and sudo', 'Sudo password / Vault', 'Exit']
    actions = [browse, add_ui, edit_ui, delete_ui, test_ui, sudo_ui]
    console(ui, ROOT, actions, options, lambda: len(load()[2]), Cancel)


def main():
    require(os.geteuid()!=0,'Run as the non-root Ansible user, without sudo.')
    if sys.argv[1:] and sys.argv[1:] not in (['--setup-vault'], ['--check-vault']):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from sakura_cli import main as cli_main
        raise SystemExit(cli_main(ROOT, sys.modules[__name__], sys.argv[1:]))
    for cmd in ('ansible','ansible-inventory','ansible-vault','ssh','ssh-keygen','ssh-keyscan'):
        require(shutil.which(cmd),'Command not found: '+cmd)
    load()
    if sys.argv[1:] == ['--setup-vault']:
        setup_vault()
        return
    if sys.argv[1:] == ['--check-vault']:
        check_vault()
        return
    require(not sys.argv[1:], 'Usage: sakura-inventory.py [--setup-vault | --check-vault]')
    curses.wrapper(tui)


if __name__=='__main__':
    try: main()
    except (ValueError,OSError,KeyboardInterrupt,EOFError,curses.error,subprocess.SubprocessError,TypeError,KeyError) as e:
        print('Error or interruption:',str(e))
        raise SystemExit(1)
