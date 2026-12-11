"""CLI inventory operations using the existing inventory and SSH validation functions."""
import getpass
import re
import sys
import tempfile

import sakura_jobs as jobs
from sakura_language import access_label


def require(condition, message):
    if not condition:
        raise ValueError(message)


def confirm(args, token):
    require(args.confirm == token, "Explicit --confirm " + token + " required.")


def password():
    require(sys.stdin.isatty(), "An interactive terminal is required for the sudo password.")
    value = getpass.getpass("Sudo password: ")
    require(value and not any(c in value for c in "\r\n\0"), "Invalid sudo password.")
    return value


def unlock(api):
    api.MASTER = api.read_vault_key()
    api.verify_vault(api.MASTER)


def verify_ssh(api, attrs, fingerprint):
    ip = api.valid_ip(attrs["ansible_host"])
    user = api.valid_user(attrs["ansible_user"])
    port = api.valid_port(attrs.get("ansible_port", "22"))
    key = api.scanned_key(ip, port)
    if not api.known_key(ip, key, port):
        require(fingerprint is not None and fingerprint == api.fingerprint(key),
                "Unknown SSH key. Compare the fingerprint on the trusted server console "
                "(ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub), then pass --fingerprint. "
                "Observed: " + api.fingerprint(key))
    elif fingerprint is not None:
        require(fingerprint == api.fingerprint(key), "SSH fingerprint mismatch.")
    api.ssh_verify(ip, user, key, port)
    return key


def referenced_jobs(store, alias):
    return [job["name"] for job in jobs.jobs(store) if job["target"] == alias]


def require_unreferenced(store, alias):
    require(not referenced_jobs(store, alias),
            "A saved schedule references this host. Edit or delete that schedule first.")


def fresh_alias(api, alias):
    directory = api.ROOT / "host_vars"
    require(not directory.is_symlink(), "Unsafe host_vars directory.")
    for suffix in ("", ".yml", ".yaml", ".json"):
        path = directory / (alias + suffix)
        require(not path.exists() and not path.is_symlink(),
                "Existing host_vars for this alias. Review and archive them manually first.")


def encrypted_password(api):
    unlock(api)
    return api.encrypt_password(password())


def add(api, args, old):
    confirm(args, "ADD")
    alias = api.valid_name(args.name)
    fresh_alias(api, alias)
    attrs = {"ansible_host": api.valid_ip(args.address), "ansible_user": api.valid_user(args.user)}
    if api.valid_port(args.port) != 22:
        attrs["ansible_port"] = str(api.valid_port(args.port))
    if args.sudo_ws:
        attrs["ansible_become_exe"] = "/usr/bin/sudo.ws"
    new = api.insert(old, alias, attrs, [api.OS_GROUPS[args.os], args.environment])
    hostkey = verify_ssh(api, attrs, args.fingerprint)
    encrypted = encrypted_password(api)
    from sakura_ssh_access import configured_key
    if configured_key(api.ROOT) is not None:
        print("Registration also authorizes the automation public key. It may remain if inventory saving fails.")
    with tempfile.NamedTemporaryFile(mode="w", suffix=".ini", dir=api.ROOT) as temp:
        temp.write(new)
        temp.flush()
        api.verify_effective_connection(alias, temp.name, attrs)
        api.check_ping(alias, temp.name)
        api.check_sudo(alias, temp.name, encrypted)
        from sakura_ssh_access import prepare
        automation = prepare(api, alias, temp.name, attrs, encrypted, hostkey=hostkey)
    fresh_alias(api, alias)
    path = api.save_vault(alias, encrypted)
    try:
        api.save(old, new)
    except BaseException:
        path.unlink()
        raise
    recorded = api.record_sudo_status(alias, api.parse(new)[1][alias], encrypted, "PASS")
    print(alias + " added. SSH/Python and sudo verified; encrypted Vault saved. Inventory backup created.")
    print("Automation SSH and sudo: " + ("PASS" if automation else "NOT CONFIGURED"))
    if not recorded:
        print("Warning: sudo verification stamp could not be saved.")


def edit(store, api, args, old, hosts):
    confirm(args, "EDIT")
    alias = args.host
    require(alias in hosts, "Unknown inventory host.")
    rec = hosts[alias]
    name = api.valid_name(args.name or alias)
    attrs = dict(rec["attrs"])
    local = attrs.get("ansible_connection") == "local"
    if local and any(v is not None for v in (args.address, args.user, args.port, args.fingerprint)):
        raise ValueError("Connection editing is available only for SSH hosts.")
    if args.address is not None:
        attrs["ansible_host"] = api.valid_ip(args.address)
    if args.user is not None:
        attrs["ansible_user"] = api.valid_user(args.user)
    if args.port is not None:
        attrs["ansible_port"] = str(api.valid_port(args.port))
    groups = list(rec["groups"])
    if args.environment is not None:
        groups = [g for g in groups if g not in api.ENV_GROUPS] + [args.environment]
    if args.os is not None:
        groups = [api.OS_GROUPS[args.os]] + [g for g in groups if g not in api.OS_GROUPS.values()]
    require(bool(set(groups) & set(api.OS_GROUPS.values())), "Host has no supported OS group.")
    changed = api.connection_changed(rec["attrs"], attrs)
    if name != alias:
        require_unreferenced(store, alias)
        fresh_alias(api, name)
    if name == alias and attrs == rec["attrs"] and groups == rec["groups"]:
        print("No changes.")
        return
    new = api.insert(api.remove(old, alias), name, attrs, groups)
    unlock(api)
    encrypted = None
    hostkey = None
    if changed:
        hostkey = verify_ssh(api, attrs, args.fingerprint)
        path = api.vault_path(alias)
        if path.exists() or path.is_symlink():
            api.saved_ciphertext(alias)
            encrypted = api.encrypt_password(password())
        else:
            raise ValueError("Store and test a sudo password first (server sudo).")
    api.commit_host_edit(old, new, alias, name, changed, encrypted, hostkey)
    print("Inventory updated. Backup created. Review group-target schedules and external references.")


def command(store, api, args):
    if api is None:
        raise ValueError("Inventory interface unavailable.")
    action = args.server_action
    with store.lock():
        old, _, hosts = api.load()
        if action == "add":
            add(api, args, old)
            return 0
        if action == "edit":
            edit(store, api, args, old, hosts)
            return 0
        alias = args.host
        require(alias in hosts, "Unknown inventory host.")
        rec = hosts[alias]
        if action == "show":
            print(alias)
            print("  Groups: " + ", ".join(rec["groups"]))
            for key, label in (("ansible_host", "Address"), ("ansible_user", "SSH user"),
                               ("ansible_port", "SSH port"), ("ansible_connection", "Connection")):
                value = rec["attrs"].get(key, "22" if key == "ansible_port" else "")
                print("  " + label + ": " + (value if isinstance(value, str) and
                      re.fullmatch(r"[A-Za-z0-9_.:@-]{1,253}", value) else "(unset or hidden)"))
            vault, result, _ = api.sudo_status(alias, rec)
            print("  Vault: " + access_label(vault) + " | sudo: " + access_label(result))
        elif action == "test":
            ssh, sudo = api.test_host_access(alias, rec)
            print(alias + " | SSH: " + access_label(ssh) + " | sudo: " + access_label(sudo))
            from sakura_ssh_access import status
            auto_ssh, auto_sudo = status(api, alias, rec)
            print("  Automation SSH: " + auto_ssh + " | sudo: " + auto_sudo)
            if ssh != "PASS" or sudo not in ("PASS", "PASS (not saved)") or "FAIL" in (auto_ssh, auto_sudo):
                return 1
            if sudo == "PASS (not saved)":
                print("  Warning: remote sudo passed; local test status not saved.")
                return 2
            return 0
        elif action == "automation":
            confirm(args, "AUTHORIZE")
            from sakura_ssh_access import prepare
            api.verify_effective_connection(alias, api.INV, rec["attrs"])
            api.check_exact_host(alias, api.INV)
            encrypted = api.saved_ciphertext(alias)
            require(prepare(api, alias, api.INV, rec["attrs"], encrypted),
                    "Configure a dedicated automation SSH key first.")
            print(alias + " | Automation SSH: PASS | sudo: PASS")
        elif action == "sudo":
            confirm(args, "SAVE")
            encrypted = encrypted_password(api)
            api.check_ping(alias, api.INV)
            api.check_sudo(alias, api.INV, encrypted)
            api.save_vault(alias, encrypted)
            recorded = api.record_sudo_status(alias, rec, encrypted, "PASS")
            print("Sudo verified and encrypted. No password changed on the remote host.")
            if not recorded:
                print("Warning: sudo verification stamp could not be saved.")
        elif action == "remove":
            confirm(args, "REMOVE")
            require_unreferenced(store, alias)
            api.save(old, api.remove(old, alias))
            print(alias + " removed from inventory. Backup and host_vars retained. SSH access unchanged.")
        else:
            raise ValueError("Unknown server command.")
    return 0
