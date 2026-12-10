"""Validated, host-scoped playbook parameters in the working Ansible inventory."""
import ipaddress
import json
import os
from pathlib import PurePosixPath
import re
import stat
import uuid
from urllib.parse import urlsplit

from sakura_jobs import inventory_command, inventory_targets, TARGET

FILENAME = "zz-sakura-playbooks.json"
FIELDS = {}
PLAYBOOK_FIELDS = {}


def field(key, label, kind, example, *playbooks):
    FIELDS[key] = (label, kind, example)
    for name in playbooks:
        PLAYBOOK_FIELDS.setdefault(name + ".yml", []).append(key)


field("sakura_disk_paths", "Disk paths", "paths", '["/", "/var"]', "diagnostyka-rozszerzona")
field("sakura_expected_timers", "Expected active timers", "timers", '["apt-daily.timer"]', "systemd-audyt")
field("sakura_tls_targets", "TLS endpoints", "tls", '[{"host":"example.invalid","port":443}]', "certyfikaty-audyt")
field("sakura_expected_mounts", "Expected mountpoints", "paths", '["/mnt/backup"]', "mount-audyt")
field("sakura_config_sha256", "Approved configuration hashes", "hashes", '{"/etc/example.conf":"' + "a"*64 + '"}', "konfiguracja-integralnosc")
for app in ("nginx", "mysql", "postgresql", "wazuh", "moodle", "keycloak", "librenms", "glpi"):
    playbook = app + "-diagnostyka"
    field("sakura_" + app + "_services", "Service units", "services", '["example.service"]', playbook)
    if app not in ("mysql", "postgresql"):
        field("sakura_" + app + "_url", "HTTP endpoint", "url", "https://example.invalid/", playbook)
        field("sakura_" + app + "_http_codes", "Expected HTTP status codes", "codes", "[200, 302]", playbook)
for app in ("apache", "semaphore"):
    playbook = app + "-diagnostyka"
    field("sakura_" + app + "_services", "Service units", "services", '["example.service"]', playbook)
    field("sakura_" + app + "_url", "HTTP endpoint", "url", "https://example.invalid/", playbook)
    field("sakura_" + app + "_http_codes", "Expected HTTP status codes", "codes", "[200, 302]", playbook)
field("sakura_stalwart_services", "Mail service units", "services", '["stalwart-mail.service"]', "stalwart-diagnostyka")
field("sakura_stalwart_ports", "Local SMTP and IMAP ports", "mailports", "[25, 143, 465, 587, 993]", "stalwart-diagnostyka")
field("sakura_stalwart_tls_host", "Mail TLS server name", "host", "mail.example.invalid", "stalwart-diagnostyka")
field("sakura_docker_containers", "Expected running containers", "containers", '["example-app"]', "docker-diagnostyka")
field("sakura_php_services", "PHP FPM service units", "phpunits", '["php8.5-fpm.service"]', "php-diagnostyka")
field("sakura_cron_services", "Cron service units", "cronunits", '["cron.service"]', "cron-audyt")
for app, name in (("moodle", "cron"), ("librenms", "poller")):
    key = "sakura_" + app + "_" + name + "_heartbeat"
    field(key, "Successful-run marker path", "path", "/var/lib/example/success", app + "-diagnostyka")
    field(key + "_max_age", "Maximum marker age in seconds", "age", "900", app + "-diagnostyka")
field("sakura_backup_dir", "Private backup directory", "backupdir", "/var/backups/sakura-config", "backup-konfiguracji", "backup-weryfikacja")
field("sakura_backup_paths", "Configuration paths to archive", "etcpaths", '["/etc/nginx"]', "backup-konfiguracji")
field("sakura_journal_retention_days", "Journal retention days", "retention", "90", "logi-czyszczenie")
field("sakura_old_kernel_releases", "Exact old kernel releases", "kernels", '["6.8.0-50-generic"]', "kernel-czyszczenie")
field("sakura_service_unit", "Service to restart or reload", "service", "nginx.service", "usluga-restart", "usluga-reload")


def valid_path(value):
    return (isinstance(value, str) and re.fullmatch(r"/[A-Za-z0-9_./@:+-]{0,159}", value)
            and not any(part in (".", "..") for part in value.split("/"))
            and str(PurePosixPath(value)) == value and not value.startswith("//"))


def valid_host(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", value):
        return False
    try:
        ipaddress.IPv4Address(value)
        return True
    except ValueError:
        return all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                   for label in value.rstrip(".").split("."))


def valid_unit(value, suffix):
    return isinstance(value, str) and re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}\." + suffix, value)


def valid_url(value):
    if not isinstance(value, str) or not re.fullmatch(r"https?://[A-Za-z0-9.:[\]-]+(?:/[A-Za-z0-9._~:/@+%=-]*)?", value) or len(value) > 350:
        return False
    try:
        u = urlsplit(value)
        if not u.hostname or u.username or u.password or u.query or u.fragment:
            return False
        if u.port is not None and not 1 <= u.port <= 65535:
            return False
        if valid_host(u.hostname):
            return True
        return isinstance(ipaddress.ip_address(u.hostname), ipaddress.IPv6Address)
    except ValueError:
        return False


def list_of(value, check, limit=64):
    return (isinstance(value, list) and len(value) <= limit and all(check(item) for item in value)
            and len({json.dumps(item, sort_keys=True) for item in value}) == len(value))


def validate(key, value):
    if key not in FIELDS:
        raise ValueError("Unsupported playbook parameter. Use config schema.")
    label, kind, _ = FIELDS[key]
    checks = {
        "path": lambda x: valid_path(x),
        "paths": lambda x: list_of(x, valid_path),
        "etcpaths": lambda x: list_of(x, lambda p: valid_path(p) and p.startswith("/etc/")),
        "backupdir": lambda x: valid_path(x) and re.fullmatch(r"/var/backups/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", x),
        "service": lambda x: valid_unit(x, "service"),
        "services": lambda x: list_of(x, lambda p: valid_unit(p, "service")),
        "timers": lambda x: list_of(x, lambda p: valid_unit(p, "timer")),
        "url": valid_url,
        "host": valid_host,
        "mailports": lambda x: bool(x) and list_of(x, lambda p: type(p) is int and p in (25, 143, 465, 587, 993)),
        "containers": lambda x: list_of(x, lambda p: isinstance(p, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", p)),
        "phpunits": lambda x: list_of(x, lambda p: isinstance(p, str) and re.fullmatch(r"(?:php[0-9]+\.[0-9]+-fpm|php-fpm)\.service", p)),
        "cronunits": lambda x: list_of(x, lambda p: p in ("cron.service", "crond.service")),
        "codes": lambda x: bool(x) and list_of(x, lambda p: type(p) is int and 100 <= p <= 599),
        "age": lambda x: type(x) is int and 1 <= x <= 86400,
        "retention": lambda x: type(x) is int and 30 <= x <= 3650,
        "kernels": lambda x: list_of(x, lambda p: isinstance(p, str) and re.fullmatch(r"[0-9][A-Za-z0-9.+~-]{2,100}", p)),
        "hashes": lambda x: isinstance(x, dict) and len(x) <= 64 and all(
            valid_path(p) and p.startswith("/etc/") and isinstance(h, str)
            and re.fullmatch(r"[a-f0-9]{64}", h) for p, h in x.items()),
        "tls": lambda x: list_of(x, lambda p: isinstance(p, dict) and set(p) == {"host", "port"}
                                 and valid_host(p["host"]) and type(p["port"]) is int and 1 <= p["port"] <= 65535),
    }
    if not checks[kind](value):
        raise ValueError("Invalid value for " + label + " (" + key + "). See config schema.")
    return value


def decode(key, text):
    if key not in FIELDS:
        raise ValueError("Unsupported playbook parameter. Use config schema.")
    kind = FIELDS[key][1]
    if kind in ("url", "path", "backupdir", "service", "host"):
        return validate(key, text.strip())
    try:
        return validate(key, json.loads(text))
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Invalid JSON or value for " + key + ". See config schema.") from None


def validate_mapping(values):
    if not isinstance(values, dict) or len(values) > len(FIELDS):
        raise ValueError("Expected an object containing supported playbook parameters.")
    return {key: validate(key, value) for key, value in values.items()}


def known_host(store, host):
    _, hosts = inventory_targets(store)
    if not isinstance(host, str) or not re.fullmatch(TARGET, host) or host not in hosts:
        raise ValueError("Choose one existing, unambiguous inventory host.")


def safe_directory(path, create=False):
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError("Host variables directory must be owned by the Ansible user, not a symlink or writable by others.")
    return True


def managed_path(store, host, create=False):
    if not isinstance(host, str) or not re.fullmatch(TARGET, host):
        raise ValueError("Invalid host name.")
    root = store.root / "host_vars"
    directory = root / host
    if safe_directory(root, create):
        for suffix in (".yml", ".yaml", ".json"):
            candidate = root / (host + suffix)
            if create and (candidate.exists() or candidate.is_symlink()):
                raise ValueError("Standalone host_vars file exists. Move it into the host directory manually before editing.")
        safe_directory(directory, create)
    return directory / FILENAME


def managed_values(store, host):
    from sakura_console import private_read
    path = managed_path(store, host)
    try:
        data = private_read(path)
    except FileNotFoundError:
        return {}
    except (ValueError, OSError, UnicodeError, RecursionError):
        raise ValueError("Managed playbook parameter file cannot be safely read.") from None
    return validate_mapping(data)


def effective_values(store, host):
    try:
        raw = inventory_command(store, "ansible-inventory", "-i", str(store.root / "inventory.ini"), "--host", host)
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Could not read effective inventory variables. No values were displayed.") from None


def same(a, b):
    return json.dumps(a, sort_keys=True, ensure_ascii=True) == json.dumps(b, sort_keys=True, ensure_ascii=True)


def display_value(key, value):
    if value is None:
        return "(not set)"
    try:
        validate(key, value)
    except (ValueError, TypeError, RecursionError):
        return "(invalid or templated; value hidden)"
    return json.dumps(value, ensure_ascii=True)


def view(store, host):
    known_host(store, host)
    return managed_values(store, host), effective_values(store, host)


def set_values(store, host, changes=None, remove=(), expected=None):
    """Modify only the reserved file. Validate Ansible's effective result and roll back on failure."""
    from sakura_console import atomic_json, private_dir
    changes = validate_mapping(changes or {})
    remove = set(remove)
    if not (changes or remove) or not remove <= FIELDS.keys() or remove & changes.keys():
        raise ValueError("Choose supported parameters to set or reset.")
    with store.lock():
        known_host(store, host)
        old = managed_values(store, host)
        if expected is not None and not same(old, expected):
            raise ValueError("Parameters changed during editing. Reopen them.")
        if not remove <= old.keys():
            raise ValueError("Only Sakura-managed parameters can be reset.")
        before = effective_values(store, host)
        new = {**old, **changes}
        for key in remove:
            del new[key]
        path = managed_path(store, host, create=True)
        existed = path.exists()
        if path.is_symlink() or (existed and not path.is_file()):
            raise ValueError("Unsafe managed parameter file.")
        if existed:
            backup = private_dir(store.base / "parameter-backups") / (host + "-" + uuid.uuid4().hex + ".json")
            atomic_json(backup, old)
        if not same(managed_values(store, host), old):
            raise ValueError("Parameter file changed during editing. Retry.")
        atomic_json(path, new)
        try:
            after = effective_values(store, host)
            if any(key not in after or not same(after[key], value) for key, value in new.items()):
                raise ValueError("Another inventory source overrides a managed parameter. No changes saved.")
            edited = changes.keys() | remove
            if not same({k: v for k, v in before.items() if k not in edited},
                        {k: v for k, v in after.items() if k not in edited}):
                raise ValueError("Unrelated effective variables changed. No changes saved.")
        except BaseException:
            if existed:
                atomic_json(path, old)
            else:
                path.unlink(missing_ok=True)
            raise
        return new


def schema_lines(playbook=None):
    if playbook and playbook not in PLAYBOOK_FIELDS:
        raise ValueError("No configurable fields for this playbook.")
    keys = PLAYBOOK_FIELDS[playbook] if playbook else sorted(FIELDS)
    return [f"{key} | {FIELDS[key][0]} | example: {FIELDS[key][2]}" for key in keys]


def configuration_lines(store, host, values=False):
    managed, effective = view(store, host)
    lines = []
    for key in sorted(FIELDS):
        if key not in effective and key not in managed:
            if values:
                lines.append(key + " | not set")
            continue
        source = "managed" if key in managed and key in effective and same(managed[key], effective[key]) else (
            "overridden" if key in managed else "external")
        shown = display_value(key, effective.get(key))
        state = "invalid" if shown.startswith("(invalid") or key not in effective else source
        lines.append(key + " | " + state + (" | " + shown if values else ""))
    return lines


def parameters_ui(ui, store, filename=None):
    _, hosts = inventory_targets(store)
    if not hosts:
        ui.message("Playbook parameters", "No inventory hosts available.")
        return
    host = hosts[ui.menu("Configure host", hosts)]
    if filename is None:
        names = sorted(PLAYBOOK_FIELDS)
        filename = names[ui.menu("Playbook parameters", names)]
    if filename not in PLAYBOOK_FIELDS:
        ui.message("Playbook parameters", "This playbook has no persistent configuration fields.")
        return
    keys = PLAYBOOK_FIELDS[filename]
    while True:
        managed, effective = view(store, host)
        def label(key):
            value = effective.get(key)
            state = ("managed" if key in managed and key in effective and same(managed[key], value)
                     else "overridden" if key in managed else "external" if key in effective else "not set")
            return FIELDS[key][0] + " [" + state + "]"
        selected = ui.menu(filename, [label(key) for key in keys] + ["Back"], hint=host)
        if selected == len(keys):
            return
        key = keys[selected]
        field_label, kind, example = FIELDS[key]
        current = display_value(key, effective.get(key))
        choices = ["View value", "Set value"]
        if key in managed:
            choices.append("Reset managed value")
        choices.append("Back")
        action = choices[ui.menu(field_label, choices, hint=host)]
        if action == "Back":
            continue
        if action == "View value":
            ui.message(field_label, key + "\nHost: " + host + "\nEffective: " + current +
                       "\nExample: " + example)
            continue
        if action == "Reset managed value":
            if ui.message("Reset parameter", host + "\n" + key +
                          "\nRemove Sakura's value. Existing inventory defaults may take effect.",
                          confirm="reset"):
                set_values(store, host, remove=[key], expected=managed)
                ui.message("Saved", "Managed value removed. No playbook executed.")
            continue
        default = ""
        if current and not current.startswith("("):
            default = effective[key] if kind in ("url", "path", "backupdir", "service", "host") else current
        ui.message(field_label, key + "\nHost: " + host + "\nExample: " + example)
        value = decode(key, ui.input(field_label, "Value (JSON for lists, objects and numbers)", default))
        if ui.message("Review parameter", host + "\n" + key + "\nOld: " + current +
                      "\nNew: " + display_value(key, value) + "\nOnly local inventory will change.",
                      confirm="save"):
            ui.busy("Validating inventory...")
            set_values(store, host, {key: value}, expected=managed)
            ui.message("Saved", "Effective value verified. No playbook executed.")
