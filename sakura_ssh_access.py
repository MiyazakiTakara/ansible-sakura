"""Shared unattended SSH policy and explicit public-key enrollment."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile

SSH_OPTIONS = ("-o BatchMode=yes -o IdentitiesOnly=yes -o IdentityAgent=none "
               "-o StrictHostKeyChecking=yes -o ControlMaster=no -o ControlPath=none")


def unattended_args(key):
    return ["--private-key", str(key), "-e", json.dumps({
        "ansible_ssh_private_key_file": str(key),
        "ansible_ssh_args": SSH_OPTIONS, "ansible_ssh_common_args": "",
        "ansible_ssh_extra_args": "", "ansible_ssh_use_tty": False,
        "ansible_become_ask_pass": False})]


def unattended_env(env):
    return {k: v for k, v in env.items() if k not in ("SSH_AUTH_SOCK", "SSH_AGENT_PID")}


def configured_key(root):
    from sakura_console import Store, check_key
    cfg = Store(root).raw_config()
    return check_key(cfg) if cfg.get("ssh_key") else None


# Only the target user's authorization file is writable; no sudo or sshd changes.
INSTALL = r'''
import fcntl, os, stat, sys
from pathlib import Path
if os.geteuid() == 0:
    sys.exit(1)
key = sys.argv[1]
ssh = Path.home() / ".ssh"
ssh.mkdir(mode=0o700, exist_ok=True)
s = ssh.lstat()
if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o022:
    sys.exit(1)
fd = os.open(ssh / "authorized_keys", os.O_RDWR | os.O_CREAT |
             os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
with os.fdopen(fd, "r+", encoding="utf-8") as f:
    s = os.fstat(f.fileno())
    if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_nlink != 1 or s.st_mode & 0o022:
        sys.exit(1)
    fcntl.flock(f, fcntl.LOCK_EX)
    previous = f.read(1048577)
    if len(previous) > 1048576:
        sys.exit(1)
    # Never append an unrestricted duplicate of a previously restricted key.
    if key.split()[1] not in previous.split():
        f.write(("\n" if previous and not previous.endswith("\n") else "") +
                "restrict " + key + " sakura-automation\n")
        f.flush()
        os.fsync(f.fileno())
print("SAKURA_AUTHORIZED")
'''.strip()


def authorize(api, attrs, key, hostkey=None):
    """Use the verified interactive key; no extra password or trust prompt."""
    ip = api.valid_ip(attrs["ansible_host"])
    user = api.valid_user(attrs["ansible_user"])
    port = api.valid_port(attrs.get("ansible_port", "22"))
    if hostkey is None:
        hostkey = api.scanned_key(ip, port)
    if not api.known_key(ip, hostkey, port):
        raise ValueError("Verify the SSH host identity before authorizing automation.")
    result = api.run(["ssh-keygen", "-y", "-P", "", "-f", str(key)],
                     capture_output=True, timeout=10)
    if result.returncode:
        raise ValueError("Could not derive the automation public key.")
    public = api.public_key(result.stdout)
    if public == api.public_key(api.KEY.read_text()):
        raise ValueError("Automation requires a separate SSH key from interactive access.")
    command = "/usr/bin/python3 - " + shlex.quote(public)
    with tempfile.NamedTemporaryFile(mode="w", prefix="sakura-host-") as pinned:
        pinned.write(api.known_host_name(ip, port) + " " + hostkey + "\n")
        pinned.flush()
        result = api.run(["ssh", "-F", "/dev/null", "-T", "-p", str(port),
                          "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                          "-o", "StrictHostKeyChecking=yes", "-o", "GlobalKnownHostsFile=/dev/null",
                          "-o", "UserKnownHostsFile=" + pinned.name,
                          "-o", "HostKeyAlgorithms=ssh-ed25519", "-o", "UpdateHostKeys=no",
                          "-o", "ForwardAgent=no", "-o", "ControlMaster=no", "-o", "ControlPath=none",
                          "-o", "IdentitiesOnly=yes", "-i", str(api.KEY),
                          user + "@" + ip, command],
                         input=INSTALL + "\n", capture_output=True, timeout=45)
    if result.returncode or "SAKURA_AUTHORIZED" not in result.stdout.splitlines():
        raise ValueError("Automation key authorization failed. Inventory unchanged; check the target account's authorized_keys.")


def test(api, alias, inventory, encrypted, key):
    """Verify using the same options as the systemd runner, without changing state."""
    api.check_ping(alias, inventory, automation_key=key)
    api.check_sudo(alias, inventory, encrypted, automation_key=key)


def prepare(api, alias, inventory, attrs, encrypted, *, install=True, hostkey=None):
    key = configured_key(api.ROOT)
    if key is None:
        return False
    if install:
        authorize(api, attrs, key, hostkey)
    test(api, alias, inventory, encrypted, key)
    return True


def status(api, alias, rec):
    if rec["attrs"].get("ansible_connection") == "local":
        return "SKIP", "SKIP"
    try:
        key = configured_key(api.ROOT)
        if key is None:
            return "NOT CONFIGURED", "SKIP"
        api.verify_effective_connection(alias, api.INV, rec["attrs"])
        api.check_ping(alias, api.INV, automation_key=key)
    except (ValueError, OSError, subprocess.SubprocessError):
        return "FAIL", "SKIP"
    try:
        api.check_sudo(alias, api.INV, api.saved_ciphertext(alias), automation_key=key)
    except (ValueError, OSError, subprocess.SubprocessError):
        return "PASS", "FAIL"
    return "PASS", "PASS"
