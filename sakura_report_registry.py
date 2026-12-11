"""Explicit reporting contracts for repository playbooks (RF-02).

No execution authorization is inferred from a metric schema. Legacy callbacks
retain their original adapters; the operation adapter is enforced on newly
collected events, not on historical files.
"""
from dataclasses import dataclass
import re
from types import MappingProxyType

VERSION = 1
STATES = frozenset(("OK", "NA", "UNKNOWN", "WARNING", "ERROR"))
HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}")
SAFE = re.compile(r"[A-Za-z0-9_./ @:+,%()\[\]*?~-]*")
UNIT = r"Service [A-Za-z0-9_.@:+/-]{1,160}"
PATH = r"/[A-Za-z0-9_.@:+/-]{0,159}"
ENDPOINT = r"[A-Za-z0-9.-]{1,253}:[0-9]{1,5}"
FPM = r"(?:php[0-9]+\.[0-9]+-fpm|php-fpm)"


@dataclass(frozen=True)
class Check:
    category: str
    adapter: str
    fields: tuple = ()
    patterns: tuple = ()
    required_ok: tuple = ()
    scheduled: tuple | None = None
    controlled: bool = False


_checks = {}


def operation(name, category, *, counts=(), texts=(), lists=(), percents=(),
              signed=(), flags=(), ports=(), patterns=(), required=(),
              scheduled=None, controlled=False):
    fields = tuple((key, kind) for kind, keys in (
        ("count", counts), ("text", texts), ("texts", lists),
        ("percent", percents), ("integer", signed), ("bool", flags),
        ("ports", ports)) for key in keys)
    _checks[name + ".yml"] = Check(category, "operations", fields,
                                  tuple(patterns), tuple(required),
                                  scheduled, controlled)


operation("diagnostyka-rozszerzona", "health",
          counts=("Memory total MiB", "Swap total MiB", "Swap used MiB", "Uptime seconds"),
          percents=("CPU busy percent", "Memory used percent"),
          patterns=((r"(?:Disk|Inode) percent " + PATH, "count"),),
          required=("CPU busy percent", "Memory total MiB", "Memory used percent",
                    "Swap total MiB", "Swap used MiB", "Uptime seconds"), scheduled=())
operation("journal-audyt", "logs", counts=("Error records last 24h",),
          lists=("Units with errors",), required=("Error records last 24h", "Units with errors"), scheduled=())
operation("oom-audyt", "health", counts=("OOM kills last 24h",), lists=("Victims",),
          required=("OOM kills last 24h", "Victims"), scheduled=())
operation("systemd-audyt", "health", counts=("Expected timers configured",),
          lists=("Failed services",), patterns=((UNIT, "text"),),
          required=("Failed services", "Expected timers configured"), scheduled=())
operation("certyfikaty-audyt", "security",
          patterns=((ENDPOINT + " days remaining", "integer"), (ENDPOINT, "text")),
          scheduled=("sakura_tls_targets",))
operation("mount-audyt", "health", patterns=((PATH, "text"),))
SSH_FIELDS = ("permitrootlogin", "passwordauthentication", "pubkeyauthentication",
              "kbdinteractiveauthentication", "permitemptypasswords", "x11forwarding")
operation("ssh-audyt", "security", texts=SSH_FIELDS + ("Scope",),
          required=SSH_FIELDS[:3], scheduled=())
SUDO_FIELDS = ("UID zero accounts", "Local interactive accounts with sudo rules",
               "Accounts explicitly denied sudo", "Unresolved accounts")
operation("sudo-audyt", "security", texts=("Scope",), lists=SUDO_FIELDS,
          required=SUDO_FIELDS, scheduled=())
operation("porty-audyt", "network", counts=("Listening sockets",), lists=("Listeners",),
          required=("Listening sockets", "Listeners"), scheduled=())
operation("lynis-audyt", "security", counts=("Warnings", "Suggestions"),
          percents=("Hardening index",), texts=("Lynis",), required=("Warnings", "Suggestions"))
operation("konfiguracja-integralnosc", "security", patterns=((PATH, "text"),))
operation("wazuh-agent-audyt", "security",
          texts=("Agent package", "Manager package", "Role", "Agent version",
                 "Manager connection", "Manager version", "Agent audit"),
          patterns=((UNIT, "text"),), required=("Agent package", "Manager package", "Role"),
          scheduled=())
for app in ("nginx", "apache", "wazuh", "moodle", "keycloak", "librenms", "glpi", "semaphore"):
    texts = ["HTTP check", "Service checks"]
    counts = ["HTTP status"]
    signed = []
    required = ["HTTP status"]
    if app in ("nginx", "apache"):
        texts.append("Configuration syntax")
        required.append("Configuration syntax")
    if app in ("keycloak", "glpi"):
        texts.append("Endpoint scope")
    if app == "semaphore":
        texts.append("Scope")
    if app in ("moodle", "librenms"):
        heartbeat = "Cron heartbeat" if app == "moodle" else "Poller heartbeat"
        texts.append(heartbeat)
        signed.append(heartbeat + " age seconds")
        counts.append(heartbeat + " maximum age seconds")
        required.extend((signed[0], counts[-1]))
    scheduled = ("sakura_" + app + "_url", "sakura_" + app + "_services") if app in (
        "nginx", "wazuh", "glpi") else None
    operation(app + "-diagnostyka", "application", texts=texts, counts=counts, signed=signed,
              patterns=((UNIT, "text"),), required=required, scheduled=scheduled)
for app in ("mysql", "postgresql"):
    operation(app + "-diagnostyka", "application", patterns=((UNIT, "text"),),
              texts=("Service checks", "Local authenticated query") +
                    (("Connection acceptance",) if app == "postgresql" else ()),
              required=("Local authenticated query",),
              scheduled=("sakura_mysql_services",) if app == "mysql" else None)
operation("stalwart-diagnostyka", "application", texts=("Service checks", "Mail probes", "Scope"),
          patterns=((UNIT, "text"), (r"Mail port (?:25|143|465|587|993)", "text")),
          required=("Scope",))
operation("docker-diagnostyka", "application", counts=("Container count", "Running count"),
          texts=("Containers", "Expected containers"), patterns=((UNIT, "text"),),
          lists=("Container states", "Expected containers missing",
                 "Expected containers not running", "Unhealthy or dead containers"),
          required=("Container count", "Running count", "Container states",
                    "Expected containers missing", "Expected containers not running",
                    "Unhealthy or dead containers"))
operation("php-diagnostyka", "application", texts=("Service checks", "FPM syntax", "Scope"),
          patterns=((UNIT, "text"), (r"(?:Syntax|Pools) " + FPM, "text"),
                    ("Configured pools " + FPM, "texts")), required=("Scope",))
operation("cron-audyt", "application", texts=("Service checks", "Scope"),
          counts=("Readable crontab files", "Candidate scheduled entries", "Unreadable or oversized files"),
          patterns=((UNIT, "text"),),
          required=("Readable crontab files", "Candidate scheduled entries", "Unreadable or oversized files"))
operation("backup-weryfikacja", "backup", texts=("Mode", "Result", "Archive",
          "SHA256 verification", "Archive structure", "Restore test"), counts=("Archive bytes",),
          required=("Mode", "Archive", "Archive bytes", "SHA256 verification", "Archive structure", "Restore test"))
operation("infrastruktura-discover", "discovery", lists=("Detected service units",
          "Candidate web names", "Running containers"), ports=("Listening TCP ports",),
          texts=("Docker discovery", "Scope"),
          required=("Detected service units", "Candidate web names", "Listening TCP ports", "Scope"))
# Controlled operations remain manual. Their contracts include preview/error fields.
operation("backup-konfiguracji", "maintenance", texts=("Mode", "Result", "Archive"),
          counts=("Source count", "Archive bytes"), lists=("Sources",),
          flags=("Operation applied",), required=("Mode",), controlled=True)
operation("aktualizacje-dnf", "maintenance", texts=("Mode", "Result", "Reboot required"),
          counts=("Available candidate count",), lists=("Candidates",),
          flags=("Operation applied",), required=("Mode",), controlled=True)
operation("logi-czyszczenie", "maintenance", texts=("Mode", "Result", "Scope"),
          counts=("Retention days",), flags=("Operation applied",), required=("Mode",), controlled=True)
operation("apt-czyszczenie", "maintenance", texts=("Mode", "Result"),
          counts=("Cached DEB bytes before", "Cached DEB bytes after"),
          flags=("Operation applied",), required=("Mode",), controlled=True)
operation("kernel-czyszczenie", "maintenance", texts=("Mode", "Result", "Running kernel"),
          lists=("Remaining bootable releases", "Packages planned for removal"),
          flags=("Operation applied",), required=("Mode",), controlled=True)
for name in ("usluga-restart", "usluga-reload"):
    operation(name, "maintenance", texts=("Mode", "Result", "Service", "State before",
              "State after") + (("Configuration validation",) if name == "usluga-reload" else ()),
              flags=("Operation applied",), required=("Mode",), controlled=True)

# Explicit legacy adapters; these keep their original callback contracts.
for filename, category, adapter, controlled in (
    ("diagnostyka.yml", "health", "health", False),
    ("aktualizacje-audyt-szczegolowy.yml", "updates", "audit", False),
    ("aktualizacje-audyt.yml", "updates", "legacy", False),
    ("aktualizacje-security.yml", "updates", "legacy", False),
    ("aktualizacje-instalacja.yml", "maintenance", "package_delta", True),
    ("aktualizacje-pakiety.yml", "maintenance", "package_delta", True),
    ("aktualizacje-security-kontrolowane.yml", "maintenance", "package_delta", True),
    ("restart-kontrolowany.yml", "maintenance", "maintenance", True),
):
    _checks[filename] = Check(category, adapter, controlled=controlled)

CHECKS = MappingProxyType(_checks)
OPERATIONS_READ_ONLY = frozenset(name for name, check in CHECKS.items()
                                if check.adapter == "operations" and not check.controlled)
OPERATIONS_CONTROLLED = frozenset(name for name, check in CHECKS.items()
                                 if check.adapter == "operations" and check.controlled)
REVIEWED_REPORTS = MappingProxyType({name: check.scheduled for name, check in CHECKS.items()
                                     if check.scheduled is not None})


def valid_value(kind, value):
    def text(v):
        return isinstance(v, str) and len(v) <= 350 and SAFE.fullmatch(v) is not None
    if kind == "text":
        return text(value)
    if kind == "texts":
        return isinstance(value, list) and len(value) <= 250 and all(text(v) for v in value)
    if kind == "ports":
        return (isinstance(value, list) and len(value) <= 250 and
                all(type(v) is int and 1 <= v <= 65535 for v in value))
    if kind == "bool":
        return type(value) is bool
    if kind == "count":
        return type(value) is int and 0 <= value <= 10**18
    if kind == "integer":
        return type(value) is int and -10**18 <= value <= 10**18
    if kind == "percent":
        return type(value) in (int, float) and 0 <= value <= 100
    return False


def validate_operation(filename, event):
    """Reject the entire event if it violates the known producer contract."""
    check = CHECKS.get(filename)
    if not check or check.adapter != "operations" or not isinstance(event, dict):
        return False
    if set(event) != {"type", "host", "status", "metrics"} or event["type"] != "operations":
        return False
    if not isinstance(event["host"], str) or not HOST.fullmatch(event["host"]):
        return False
    if not isinstance(event["status"], str) or event["status"] not in STATES:
        return False
    metrics = event["metrics"]
    if not isinstance(metrics, dict) or len(metrics) > 250:
        return False
    fields = dict(check.fields)
    for key, value in metrics.items():
        if not isinstance(key, str) or not key or len(key) > 350 or not SAFE.fullmatch(key):
            return False
        kind = fields.get(key)
        if kind is None:
            kind = next((kind for pattern, kind in check.patterns if re.fullmatch(pattern, key)), None)
        if not valid_value(kind, value):
            return False
        if key == "HTTP status" and not 100 <= value <= 599:
            return False
    if event["status"] == "OK":
        if not metrics or not set(check.required_ok) <= metrics.keys():
            return False
    return True


def adapt_events(filename, events):
    """Do not persist rejected payloads or include their values in diagnostics."""
    accepted = []
    rejected = 0
    for event in events:
        if event.get("type") == "operations" and not validate_operation(filename, event):
            rejected += 1
        else:
            accepted.append(event)
    return accepted, rejected
