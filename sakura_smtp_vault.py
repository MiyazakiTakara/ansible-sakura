"""Store the SMTP password encrypted with the existing Sakura Vault key."""
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile

FIELD = "smtp_password_vault"


def key_path():
    path = Path.home() / ".config" / "sakura-inventory" / "vault.key"
    try:
        directory = path.parent.lstat()
        info = path.lstat()
    except OSError:
        raise ValueError("Sakura Vault key unavailable.") from None
    if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
            or directory.st_mode & 0o077
            or not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
        raise ValueError("Unsafe Sakura Vault key permissions.")
    return path


def invoke(root, action, args, data=None):
    key = key_path()
    env = dict(os.environ)
    env.update(ANSIBLE_CONFIG=str(root / "ansible.cfg"),
               ANSIBLE_VAULT_PASSWORD_FILE=str(key),
               ANSIBLE_VAULT_IDENTITY_LIST="", ANSIBLE_VAULT_ENCRYPT_IDENTITY="default",
               ANSIBLE_FORCE_COLOR="False", ANSIBLE_NOCOLOR="True",
               ANSIBLE_LOG_PATH="/dev/null", ANSIBLE_DEBUG="False", ANSIBLE_VERBOSITY="0")
    try:
        result = subprocess.run(["ansible-vault", action, "--output", "-", *args],
                                input=data, text=True, capture_output=True,
                                cwd=root, env=env, timeout=60)
    except (OSError, subprocess.SubprocessError):
        raise ValueError("SMTP Vault operation unavailable.") from None
    if result.returncode:
        raise ValueError("SMTP Vault operation failed. Existing settings unchanged.")
    return result.stdout


def encrypt(store, password):
    if not isinstance(password, str) or not password or len(password) > 16384:
        raise ValueError("Invalid SMTP password.")
    encrypted = invoke(store.root, "encrypt", ["-"], json.dumps({"smtp_password": password}) + "\n")
    if not encrypted.startswith("$ANSIBLE_VAULT;") or len(encrypted) > 131072:
        raise ValueError("Unexpected SMTP Vault encryption result.")
    if decrypt(store, encrypted) != password:
        raise ValueError("SMTP Vault verification failed.")
    return encrypted


def decrypt(store, encrypted):
    if not isinstance(encrypted, str) or not encrypted.startswith("$ANSIBLE_VAULT;") or len(encrypted) > 131072:
        raise ValueError("Invalid encrypted SMTP settings.")
    with tempfile.NamedTemporaryFile(mode="w", dir=store.base, suffix=".vault") as stream:
        stream.write(encrypted)
        stream.flush()
        output = invoke(store.root, "decrypt", [stream.name])
    try:
        values = json.loads(output)
        if set(values) != {"smtp_password"} or not isinstance(values["smtp_password"], str) or not values["smtp_password"]:
            raise ValueError()
        return values["smtp_password"]
    except (ValueError, TypeError, KeyError, RecursionError):
        raise ValueError("Invalid decrypted SMTP settings.") from None


def storage_state(raw):
    if FIELD in raw:
        if raw.get("smtp_password") or not isinstance(raw[FIELD], str) or not raw[FIELD].startswith("$ANSIBLE_VAULT;"):
            raise ValueError("Conflicting or invalid SMTP password storage.")
        return "vault"
    if raw.get("smtp_password"):
        return "legacy plaintext"
    return "not stored"


def decode(store, raw):
    state = storage_state(raw)
    result = dict(raw)
    if state == "vault":
        result["smtp_password"] = decrypt(store, result.pop(FIELD))
    return result


def encode(store, cfg, previous):
    result = dict(cfg)
    password = result.pop("smtp_password", "")
    if FIELD in result:
        raise ValueError("Unexpected encrypted setting in runtime configuration.")
    if not isinstance(password, str):
        raise ValueError("Invalid SMTP password.")
    if password:
        if storage_state(previous) == "vault" and decrypt(store, previous[FIELD]) == password:
            result[FIELD] = previous[FIELD]
        else:
            result[FIELD] = encrypt(store, password)
    return result
