"""Explicit reporting contracts for repository playbooks (RF-02).

No execution authorization is inferred from a metric schema. Legacy callbacks
retain their original adapters; the operation adapter is enforced on newly
collected events, not on historical files.
"""
from dataclasses import dataclass
import datetime as dt
import ipaddress
import logging
import math
import re
from types import MappingProxyType

# Metric contract version, stored in every run (and every Before/After
# application check) as metric_contract_version. An operation() declaration is
# contract version 1; later versions are Revision entries that add or retire
# fixed fields and dynamic patterns, replace the required set or replace enum
# values. Earlier versions are never edited, so old runs keep validating and
# reading under the contract they were produced with.
VERSION = 1
STATES = frozenset(("OK", "NA", "UNKNOWN", "WARNING", "ERROR"))
HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}")
SAFE = re.compile(r"[A-Za-z0-9_./ @:+,%()\[\]*?~-]*")
UNIT = r"Service [A-Za-z0-9_.@:+/-]{1,160}"
PATH = r"/[A-Za-z0-9_.@:+/-]{0,159}"
ENDPOINT = r"[A-Za-z0-9.-]{1,253}:[0-9]{1,5}"
FPM = r"(?:php[0-9]+\.[0-9]+-fpm|php-fpm)"


# ------------------------------------------------------------ presentation
# Stage 1a (issue #41): units, formats and display declarations. Presentation
# never changes validation, schedules or execution rights, and never implies a
# threshold: thresholds come only from a policy declared in the rules module.

CATALOGUE_VERSION = 1
NUMERIC_KINDS = frozenset(("count", "integer", "decimal", "percent"))
CHART_TYPES = frozenset(("bar", "stacked", "bullet", "histogram", "heatmap", "scatter", "state"))
FORMATS = frozenset(("auto", "exact", "mono"))
STATS = frozenset(("min", "max", "mean", "sum", "above", "earliest", "latest", "count",
                   "count_true", "count_false", "count_by_value", "distinct"))
MAX_CHARTS = 6
LABEL = re.compile(r"[A-Za-z0-9 _./%()+,:-]{1,80}")
QUESTION = re.compile(r"[A-Za-z0-9 _./%()+,:'-]{1,140}\?")
PLACEHOLDER = re.compile(r"\{(\w*)\}")
IEC = (("B", 1), ("KiB", 1024), ("MiB", 1024**2), ("GiB", 1024**3), ("TiB", 1024**4), ("PiB", 1024**5))
TIME = (("ms", 0.001), ("s", 1), ("min", 60), ("h", 3600), ("d", 86400))


@dataclass(frozen=True)
class Unit:
    """One catalogue entry: dimension, accepted value kinds, scaling and use."""
    dimension: str
    kinds: frozenset
    label: str = ""
    ladder: tuple = ()            # ((display unit, factor from the ladder base), ...)
    base: float = 1               # factor of this source unit to the ladder base
    decimals: int | None = None   # fixed decimals; None means 3 significant digits
    stats: frozenset = frozenset()
    charts: frozenset = frozenset()
    compact_axis: bool = False    # 12k on axes, exact values in tables


def _unit(dimension, kinds, label="", *, ladder=(), base=1, decimals=None, stats=(), charts=(),
          compact=False):
    return Unit(dimension, frozenset(kinds.split()), label, ladder, base, decimals,
                frozenset(stats.split() if isinstance(stats, str) else stats),
                frozenset(charts.split() if isinstance(charts, str) else charts), compact)


_CAPACITY = dict(stats="min max sum mean", charts="bar bullet histogram")
_DURATION = dict(stats="min max mean", charts="bar histogram")
_RATE = dict(stats="min max mean", charts="bar histogram", compact=True)
UNITS = MappingProxyType({
    "percent": _unit("percentage", "percent decimal count integer", "%", decimals=1,
                     stats="min max mean above", charts="bar bullet histogram heatmap scatter"),
    "bytes": _unit("capacity", "count decimal", ladder=IEC, base=1, **_CAPACITY),
    "KiB": _unit("capacity", "count decimal", ladder=IEC, base=1024, **_CAPACITY),
    "MiB": _unit("capacity", "count decimal", ladder=IEC, base=1024**2, **_CAPACITY),
    "GiB": _unit("capacity", "count decimal", ladder=IEC, base=1024**3, **_CAPACITY),
    "ms": _unit("duration", "count integer decimal", ladder=TIME, base=0.001, **_DURATION),
    "s": _unit("duration", "count integer decimal", ladder=TIME, base=1, **_DURATION),
    "min": _unit("duration", "count integer decimal", ladder=TIME, base=60, **_DURATION),
    "h": _unit("duration", "count integer decimal", ladder=TIME, base=3600, **_DURATION),
    "d": _unit("duration", "count integer decimal", ladder=TIME, base=86400, **_DURATION),
    "days_remaining": _unit("days remaining", "integer count", "d", decimals=0,
                            stats="min above", charts="bar"),
    "celsius": _unit("temperature", "decimal integer count", "\u00b0C", decimals=1,
                     stats="min max mean above", charts="bar bullet"),
    "B/s": _unit("throughput", "count decimal",
                 ladder=tuple((n + "/s", f) for n, f in IEC), **_RATE),
    "bit/s": _unit("throughput", "count decimal",
                   ladder=(("bit/s", 1), ("kbit/s", 1e3), ("Mbit/s", 1e6), ("Gbit/s", 1e9), ("Tbit/s", 1e12)),
                   **_RATE),
    "Hz": _unit("frequency", "count decimal",
                ladder=(("Hz", 1), ("kHz", 1e3), ("MHz", 1e6), ("GHz", 1e9)), stats="min max", charts="bar"),
    "count": _unit("count", "count integer", decimals=0, stats="min max sum mean above",
                   charts="bar histogram stacked", compact=True),
    "per_s": _unit("rate", "count decimal", "/s", **_RATE),
    "per_min": _unit("rate", "count decimal", "/min", **_RATE),
    "iops": _unit("IOPS", "count decimal", "IOPS", decimals=0, **_RATE),
    "load": _unit("load average", "decimal count", decimals=2, stats="min max mean above", charts="bar"),
    "points": _unit("points", "count integer decimal", decimals=0, stats="min max mean above",
                    charts="bar bullet"),
    "version": _unit("version", "version text"),
    "timestamp": _unit("date and time", "timestamp", stats="earliest latest"),
    "text": _unit("text", "text"),
    "list": _unit("text", "texts", stats="count"),
    "bool": _unit("logical", "bool", stats="count_true count_false", charts="state"),
    "status": _unit("status", "enum text", stats="count_by_value", charts="state stacked"),
    "ip": _unit("IP address", "ip text", stats="distinct"),
    "port": _unit("port", "ports count integer", stats="count"),
    "endpoint": _unit("endpoint", "text"),
})
TABLE_ONLY = frozenset(name for name, unit in UNITS.items() if not unit.charts)


@dataclass(frozen=True)
class Field:
    """How one registered field (or pattern) is shown. All parts optional but the label.

    For a pattern, the label may use {match} (the variable part of the key,
    without the pattern's literal prefix and suffix) or {key} (the whole key).
    """
    label: str
    unit: str | None = None
    format: str = "auto"
    policy: str | None = None     # a named policy in sakura_report_rules, never numbers
    noun: str | None = None       # count noun, for example "packages"
    range: tuple | None = None    # (min, max) for points
    labels: tuple = ()            # ((value, label), ...) for bool, enum and status


@dataclass(frozen=True)
class Chart:
    type: str
    field: str
    question: str


@dataclass(frozen=True)
class Stat:
    field: str
    stat: str


@dataclass(frozen=True)
class Display:
    title: str
    fields: tuple = ()            # ((registered key or pattern, Field), ...)
    stats: tuple = ()             # Stat entries
    charts: tuple = ()            # Chart entries


def display(title, fields=None, stats=(), charts=()):
    """Build a Display from a mapping; keeps the registry entry immutable."""
    return Display(title, tuple((fields or {}).items()),
                   tuple(s if isinstance(s, Stat) else Stat(s[0], s[1]) for s in stats), tuple(charts))


@dataclass(frozen=True)
class Check:
    category: str
    adapter: str
    fields: tuple = ()
    patterns: tuple = ()
    required_ok: tuple = ()
    scheduled: tuple | None = None
    controlled: bool = False
    display: Display | None = None
    choices: tuple = ()           # ((key, allowed values)) for enum fields, version 1
    revisions: tuple = ()         # ((contract version, Revision)), ascending, from 2


@dataclass(frozen=True)
class Revision:
    """What one later contract version changes for one check, relative to the previous one."""
    add: tuple = ()               # ((key, kind)) fixed fields emitted from this version
    retire: tuple = ()            # fixed keys no longer emitted from this version
    add_patterns: tuple = ()      # ((pattern, kind)) dynamic keys emitted from this version
    retire_patterns: tuple = ()   # patterns no longer emitted from this version
    required: tuple | None = None  # the complete required set from this version; None keeps it
    choices: tuple = ()           # ((key, values)) the complete allowed values from this version


@dataclass(frozen=True)
class Contract:
    """The resolved producer contract of one check at one version."""
    version: int
    fields: MappingProxyType      # key -> kind
    patterns: tuple               # ((pattern, kind))
    required: frozenset
    choices: MappingProxyType     # key -> frozenset of values


_checks = {}


def operation(name, category, *, counts=(), texts=(), lists=(), percents=(),
              signed=(), flags=(), ports=(), decimals=(), ips=(), versions=(),
              timestamps=(), enums=None, patterns=(), required=(),
              scheduled=None, controlled=False, display=None, revisions=None):
    enums = dict(enums or {})
    fields = tuple((key, kind) for kind, keys in (
        ("count", counts), ("text", texts), ("texts", lists),
        ("percent", percents), ("integer", signed), ("bool", flags),
        ("ports", ports), ("decimal", decimals), ("ip", ips),
        ("version", versions), ("timestamp", timestamps), ("enum", tuple(enums))) for key in keys)
    _checks[name + ".yml"] = Check(category, "operations", fields,
                                  tuple(patterns), tuple(required),
                                  scheduled, controlled, display,
                                  tuple((k, tuple(v)) for k, v in enums.items()),
                                  tuple(sorted((revisions or {}).items())))


operation("diagnostyka-rozszerzona", "health",
          counts=("Memory total MiB", "Swap total MiB", "Swap used MiB", "Uptime seconds"),
          percents=("CPU busy percent", "Memory used percent"),
          # Equivalent to the original single pattern "(?:Disk|Inode) percent PATH":
          # the same keys and kind, split so each can have its own display.
          patterns=((r"Disk percent " + PATH, "count"), (r"Inode percent " + PATH, "count")),
          required=("CPU busy percent", "Memory total MiB", "Memory used percent",
                    "Swap total MiB", "Swap used MiB", "Uptime seconds"), scheduled=(),
          display=display("Extended diagnostics", {
              "CPU busy percent": Field("CPU busy", "percent"),
              "Memory total MiB": Field("Memory total", "MiB"),
              "Memory used percent": Field("Memory used", "percent", policy="memory"),
              "Swap total MiB": Field("Swap total", "MiB"),
              "Swap used MiB": Field("Swap used", "MiB"),
              "Uptime seconds": Field("Uptime", "s"),
              r"Disk percent " + PATH: Field("Disk {match}", "percent", policy="disk"),
              r"Inode percent " + PATH: Field("Inodes {match}", "percent", policy="inode"),
          }, stats=(("Memory used percent", "max"), ("Memory used percent", "above"),
                    ("CPU busy percent", "max")),
              charts=(Chart("bullet", "Memory used percent", "Which hosts use the most memory?"),
                      Chart("bullet", r"Disk percent " + PATH, "Which filesystems are fullest?"),
                      Chart("bar", "CPU busy percent", "Which hosts were busiest at measurement time?"),
                      Chart("histogram", r"Disk percent " + PATH, "How full are the filesystems overall?"),
                      Chart("bar", "Uptime seconds", "How long since each host restarted?"))))
operation("journal-audyt", "logs", counts=("Error records last 24h",),
          lists=("Units with errors",), required=("Error records last 24h", "Units with errors"), scheduled=(),
          display=display("Journal errors", {
              "Error records last 24h": Field("Error records, last 24 h", "count", noun="records"),
              "Units with errors": Field("Units with errors", "list", format="mono"),
          }, stats=(("Error records last 24h", "sum"), ("Error records last 24h", "max")),
              charts=(Chart("bar", "Error records last 24h", "Which hosts logged the most errors?"),)))
operation("oom-audyt", "health", counts=("OOM kills last 24h",), lists=("Victims",),
          required=("OOM kills last 24h", "Victims"), scheduled=(),
          display=display("OOM kills", {
              "OOM kills last 24h": Field("OOM kills, last 24 h", "count", noun="kills"),
              "Victims": Field("Killed processes", "list", format="mono"),
          }, stats=(("OOM kills last 24h", "sum"),),
              charts=(Chart("bar", "OOM kills last 24h", "Which hosts had processes killed for memory?"),)))
operation("systemd-audyt", "health", counts=("Expected timers configured",),
          lists=("Failed services",), patterns=((UNIT, "text"),),
          required=("Failed services", "Expected timers configured"), scheduled=())
operation("certyfikaty-audyt", "security",
          patterns=((ENDPOINT + " days remaining", "integer"), (ENDPOINT, "text")),
          scheduled=("sakura_tls_targets",),
          display=display("TLS certificates", {
              ENDPOINT + " days remaining": Field("{match}", "days_remaining", policy="tls"),
              ENDPOINT: Field("{key}", "endpoint", format="mono"),
          }, stats=((ENDPOINT + " days remaining", "min"), (ENDPOINT + " days remaining", "above")),
              charts=(Chart("bar", ENDPOINT + " days remaining", "Which certificates expire soonest?"),)))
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
          required=("Mode", "Archive", "Archive bytes", "SHA256 verification", "Archive structure", "Restore test"),
          display=display("Backup verification", {
              "Archive": Field("Archive", "text", format="mono"),
              "Archive bytes": Field("Archive size", "bytes"),
          }, stats=(("Archive bytes", "sum"),),
              charts=(Chart("bar", "Archive bytes", "How large is each archive?"),)))
operation("infrastruktura-discover", "discovery", lists=("Detected service units",
          "Candidate web names", "Running containers"), ports=("Listening TCP ports",),
          texts=("Docker discovery", "Scope"),
          required=("Detected service units", "Candidate web names", "Listening TCP ports", "Scope"))
operation("certyfikaty-discover", "discovery",
          lists=("TCP listeners and processes", "Running relevant services", "ACME-related timers",
                 "Certbot lineages", "Candidate web names by file", "TLS directives by file (candidate)",
                 "Public server certificate metadata (on disk)", "Scope limitations"), texts=("Scope",),
          required=("TCP listeners and processes", "Running relevant services", "ACME-related timers",
                    "Certbot lineages", "Candidate web names by file", "TLS directives by file (candidate)",
                    "Public server certificate metadata (on disk)", "Scope limitations", "Scope"))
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


VERSION_TEXT = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+:~_-]{0,63}")
LOG = logging.getLogger("sakura.reports.registry")
LOG.addHandler(logging.NullHandler())


def valid_value(kind, value, choices=()):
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
    # Contract v2 kinds (stage 1a). No existing field uses them yet.
    if kind == "decimal":
        return type(value) in (int, float) and math.isfinite(value) and -10**15 <= value <= 10**15
    if kind == "ip":
        if not isinstance(value, str) or len(value) > 45 or "%" in value:
            return False
        try:
            ipaddress.ip_address(value)
        except ValueError:
            return False
        return True
    if kind == "version":
        return isinstance(value, str) and VERSION_TEXT.fullmatch(value) is not None
    if kind == "timestamp":
        if not isinstance(value, str) or len(value) > 40:
            return False
        try:
            moment = dt.datetime.fromisoformat(value)
        except ValueError:
            return False
        if moment.tzinfo is None:
            return False
        return (dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc) <= moment
                <= dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1))
    if kind == "enum":
        return isinstance(value, str) and value in choices
    return False


KINDS = frozenset(("text", "texts", "ports", "bool", "count", "integer", "percent",
                   "decimal", "ip", "version", "timestamp", "enum"))
_CONTRACTS = {}


def contract(check, version=None):
    """The contract of ``check`` at a run's recorded version (None: version 1).

    None for a version this code does not know: it is never guessed.
    """
    version = 1 if version is None else version
    if type(version) is not int or not 1 <= version <= VERSION:
        return None
    cached = _CONTRACTS.get((id(check), version))
    if cached is not None and cached[0] is check:
        return cached[1]
    fields = dict(check.fields)
    patterns = list(check.patterns)
    required = set(check.required_ok)
    choices = {key: frozenset(values) for key, values in check.choices}
    for number, revision in check.revisions:
        if number > version:
            break
        for key in revision.retire:
            fields.pop(key, None)
            choices.pop(key, None)
        fields.update(revision.add)
        patterns = [p for p in patterns if p[0] not in revision.retire_patterns] + list(revision.add_patterns)
        if revision.required is not None:
            required = set(revision.required)
        choices.update((key, frozenset(values)) for key, values in revision.choices)
    result = Contract(version, MappingProxyType(fields), tuple(patterns), frozenset(required),
                      MappingProxyType(choices))
    _CONTRACTS[(id(check), version)] = (check, result)
    return result


def contract_fields(check, version=None):
    """Fixed field kinds valid for a run's recorded contract version (None: version 1)."""
    resolved = contract(check, version)
    return dict(resolved.fields) if resolved else {}


def history(check):
    """Every fixed field and pattern any contract version declared, with its one kind."""
    fields, patterns = dict(check.fields), dict(check.patterns)
    for _, revision in check.revisions:
        fields.update(revision.add)
        patterns.update(revision.add_patterns)
    return fields, patterns


def _choice_errors(where, values):
    if (not isinstance(values, tuple) or not 1 <= len(values) <= 50 or len(set(values)) != len(values)
            or not all(isinstance(v, str) and 0 < len(v) <= 80 and SAFE.fullmatch(v) for v in values)):
        return [where + ": enum values must be 1 to 50 distinct safe texts"]
    return []


def _state_errors(where, fields, patterns, required, choices):
    errors = []
    compiled = []
    for pattern, kind in patterns:
        try:
            compiled.append((re.compile(pattern), kind))
        except (re.error, TypeError):
            errors.append(where + ": invalid pattern")
    for key, kind in fields.items():
        if not isinstance(key, str) or not key or len(key) > 350 or not SAFE.fullmatch(key):
            errors.append(where + ": invalid field name")
        if kind not in KINDS:
            errors.append(where + ": unknown kind for " + str(key)[:60])
        if kind == "enum" and key not in choices:
            errors.append(where + ": enum field " + str(key)[:60] + " has no values")
        clash = next((p for p, k in compiled if isinstance(key, str) and p.fullmatch(key) and k != kind), None)
        if clash is not None:
            errors.append(where + ": field " + str(key)[:60] + " also matches a pattern of another kind")
    seen = set()
    for pattern, kind in patterns:
        if pattern in seen:
            errors.append(where + ": pattern declared twice")
        seen.add(pattern)
        if kind not in KINDS or kind == "enum":
            errors.append(where + ": unsupported kind for a pattern")
    for key in required:
        if key not in fields:
            errors.append(where + ": required " + str(key)[:60] + " is not a field of this version")
    for key in choices:
        if fields.get(key) != "enum":
            errors.append(where + ": values declared for non-enum " + str(key)[:60])
    return errors


def contract_errors(name, check):
    """Self-check of one check's versioned contract. Empty when it is valid."""
    if check.adapter != "operations":
        return []
    errors = []
    fields, patterns = dict(check.fields), list(check.patterns)
    required, choices = set(check.required_ok), {}
    for key, values in check.choices:
        errors += _choice_errors(name + ": v1 " + str(key)[:60], values)
        choices[key] = values
    errors += _state_errors(name + ": v1", fields, patterns, required, choices)
    kinds = dict(fields)
    kinds.update(patterns)
    previous = 1
    for entry in check.revisions:
        if not (isinstance(entry, tuple) and len(entry) == 2 and isinstance(entry[1], Revision)):
            errors.append(name + ": revision is not (version, Revision)")
            continue
        number, revision = entry
        where = name + ": v" + str(number)
        if type(number) is not int or number <= previous or number > VERSION:
            errors.append(where + ": versions must rise from 2 up to the current contract version")
            continue
        previous = number
        if not any((revision.add, revision.retire, revision.add_patterns, revision.retire_patterns,
                    revision.required is not None, revision.choices)):
            errors.append(where + ": revision changes nothing")
        for key in revision.retire:
            if key not in fields:
                errors.append(where + ": retires unknown field " + str(key)[:60])
            fields.pop(key, None)
            choices.pop(key, None)
        for key, kind in revision.add:
            if key in fields:
                errors.append(where + ": adds existing field " + str(key)[:60])
            if kinds.get(key, kind) != kind:
                errors.append(where + ": " + str(key)[:60] + " changes kind; use a new name")
            kinds[key] = kind
            fields[key] = kind
        current = {p for p, _ in patterns}
        for pattern in revision.retire_patterns:
            if pattern not in current:
                errors.append(where + ": retires an unknown pattern")
        patterns = [p for p in patterns if p[0] not in revision.retire_patterns]
        for pattern, kind in revision.add_patterns:
            if pattern in {p for p, _ in patterns}:
                errors.append(where + ": adds an existing pattern")
            if kinds.get(pattern, kind) != kind:
                errors.append(where + ": a pattern changes kind; declare a new pattern")
            kinds[pattern] = kind
            patterns.append((pattern, kind))
        if revision.required is not None:
            if not isinstance(revision.required, tuple):
                errors.append(where + ": required must be a tuple")
            required = set(revision.required)
        elif required - fields.keys():
            errors.append(where + ": a retired field is still required; declare the new required set")
            required &= fields.keys()
        for key, values in revision.choices:
            errors += _choice_errors(where + " " + str(key)[:60], values)
            choices[key] = values
        errors += _state_errors(where, fields, patterns, required, choices)
    return errors


def validate_operation(filename, event, version=None):
    """Reject the entire event if it violates the producer contract of its version.

    ``version`` is the run's recorded metric_contract_version; None means a
    run saved before versions were recorded (version 1).
    """
    check = CHECKS.get(filename)
    if not check or check.adapter != "operations" or not isinstance(event, dict):
        return False
    resolved = contract(check, version)
    if resolved is None:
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
    for key, value in metrics.items():
        if not isinstance(key, str) or not key or len(key) > 350 or not SAFE.fullmatch(key):
            return False
        kind = resolved.fields.get(key)
        if kind is None:
            kind = next((kind for pattern, kind in resolved.patterns if re.fullmatch(pattern, key)), None)
        if not valid_value(kind, value, resolved.choices.get(key, ())):
            return False
        if key == "HTTP status" and not 100 <= value <= 599:
            return False
    if event["status"] == "OK":
        if not metrics or not resolved.required <= metrics.keys():
            return False
    return True


def application_version(item):
    """Contract version of a Before/After record: recorded, or 1 for records saved before stage 1a."""
    version = item.get("metric_contract_version") if isinstance(item, dict) else None
    return 1 if version is None else version


def comparable(before, after):
    """Whether a Before and an After record can be compared metric by metric.

    Both must be valid for the same host and check under their own contract
    version, and the versions must be equal: a value is never compared with
    one produced under a different definition.
    """
    if not all(isinstance(x, dict) for x in (before, after)):
        return False
    if (before.get("phase"), after.get("phase")) != ("Before", "After"):
        return False
    if before.get("host") != after.get("host") or before.get("playbook") != after.get("playbook"):
        return False
    if application_version(before) != application_version(after):
        return False
    return all(validate_operation(x.get("playbook"), {"type": "operations", "host": x.get("host"),
                                                      "status": x.get("status"), "metrics": x.get("metrics")},
                                  application_version(x))
               for x in (before, after))


# ------------------------------------------------------- display resolution

def default_unit(kind, key=""):
    """Kind-based default. Never implies a threshold, a direction or a colour."""
    if kind in ("count", "integer", "decimal"):
        for suffix, unit in ((" MiB", "MiB"), (" bytes", "bytes"), (" seconds", "s"), (" percent", "percent")):
            if key.endswith(suffix):
                return unit
        return "count"
    return {"percent": "percent", "bool": "bool", "text": "text", "texts": "list", "ports": "port",
            "ip": "ip", "version": "version", "timestamp": "timestamp", "enum": "status"}.get(kind, "text")


_LITERAL = r"(?:[A-Za-z0-9 ]|\\[^A-Za-z0-9])*"


def _pattern_literals(pattern):
    """Literal prefix and suffix of a pattern, used for {match} in labels."""
    prefix = re.match(_LITERAL, pattern).group(0)
    suffix = re.search(_LITERAL + r"\Z", pattern[len(prefix):]).group(0)
    unescape = lambda text: re.sub(r"\\(.)", r"\1", text)  # noqa: E731
    return unescape(prefix), unescape(suffix)


def pattern_match(pattern, key):
    prefix, suffix = _pattern_literals(pattern)
    if key.startswith(prefix) and key.endswith(suffix) and len(key) > len(prefix) + len(suffix):
        return key[len(prefix):len(key) - len(suffix)]
    return key


def display_errors(name, check, policies=None):
    """Self-check of one display declaration. Empty when it is valid.

    ``policies`` maps policy names to their unit (from sakura_report_rules);
    when given, every policy reference must exist and match the field unit.
    """
    d = check.display
    if d is None:
        return []
    errors = []
    if not isinstance(d, Display):
        return [name + ": display is not a Display"]
    if not isinstance(d.title, str) or not LABEL.fullmatch(d.title):
        errors.append(name + ": invalid title")
    # A display covers every version, so historical runs keep their labels.
    kinds, patterns = history(check)
    declared = {}
    for key, field in d.fields:
        where = name + ": " + str(key)[:60]
        if key in declared:
            errors.append(where + ": declared twice")
            continue
        if not isinstance(field, Field):
            errors.append(where + ": not a Field")
            continue
        kind = kinds.get(key, patterns.get(key))
        if kind is None:
            errors.append(where + ": not a registered field or pattern")
            continue
        unit_name = field.unit or default_unit(kind, key)
        declared[key] = (field, unit_name, kind)
        template = field.label if isinstance(field.label, str) else ""
        names = PLACEHOLDER.findall(template)
        allowed = ("match", "key") if key in patterns else ()
        if any(n not in allowed for n in names) or "{" in PLACEHOLDER.sub("", template) \
                or "}" in PLACEHOLDER.sub("", template):
            errors.append(where + ": unknown label placeholder")
        if not LABEL.fullmatch(PLACEHOLDER.sub("x", template)):
            errors.append(where + ": invalid label")
        unit = UNITS.get(unit_name)
        if unit is None:
            errors.append(where + ": unknown unit")
            continue
        if kind not in unit.kinds:
            errors.append(where + ": unit " + unit_name + " does not accept kind " + kind)
        if field.format not in FORMATS:
            errors.append(where + ": unknown format")
        elif field.format == "mono" and unit_name not in TABLE_ONLY:
            errors.append(where + ": mono is for text values")
        if field.noun is not None and (unit_name != "count" or not LABEL.fullmatch(field.noun)):
            errors.append(where + ": invalid noun")
        if unit_name == "points" and not (isinstance(field.range, tuple) and len(field.range) == 2
                                          and all(type(x) in (int, float) for x in field.range)
                                          and field.range[0] < field.range[1]):
            errors.append(where + ": points need a (min, max) range")
        if field.labels and (unit_name not in ("bool", "status") or not all(
                isinstance(pair, tuple) and len(pair) == 2 and isinstance(pair[1], str)
                and LABEL.fullmatch(pair[1]) for pair in field.labels)):
            errors.append(where + ": invalid value labels")
        if field.policy is not None:
            if not isinstance(field.policy, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", field.policy):
                errors.append(where + ": invalid policy name")
            elif policies is not None:
                if field.policy not in policies:
                    errors.append(where + ": unknown policy " + field.policy)
                elif policies[field.policy] != unit_name:
                    errors.append(where + ": policy unit differs from field unit")
            if not unit.kinds & NUMERIC_KINDS:
                errors.append(where + ": policy on a non-numeric unit")
    seen_stats = set()
    for stat in d.stats:
        if not isinstance(stat, Stat):
            errors.append(name + ": stat is not a Stat")
            continue
        where = name + ": stat " + str(stat.stat) + " of " + str(stat.field)[:60]
        if (stat.field, stat.stat) in seen_stats:
            errors.append(where + ": declared twice")
        seen_stats.add((stat.field, stat.stat))
        if stat.field not in declared:
            errors.append(where + ": field not declared in display")
            continue
        field, unit_name, _ = declared[stat.field]
        unit = UNITS.get(unit_name)
        if stat.stat not in STATS or unit is None or stat.stat not in unit.stats:
            errors.append(where + ": statistic not allowed for unit " + unit_name)
        if stat.stat == "above" and field.policy is None:
            errors.append(where + ": 'above' needs a declared policy")
    if len(d.charts) > MAX_CHARTS:
        errors.append(name + ": more than " + str(MAX_CHARTS) + " charts")
    seen_charts = set()
    for chart in d.charts:
        if not isinstance(chart, Chart):
            errors.append(name + ": chart is not a Chart")
            continue
        where = name + ": chart " + str(chart.type) + " of " + str(chart.field)[:60]
        if (chart.type, chart.field) in seen_charts:
            errors.append(where + ": declared twice")
        seen_charts.add((chart.type, chart.field))
        if chart.type not in CHART_TYPES:
            errors.append(where + ": unknown chart type")
        if chart.field not in declared:
            errors.append(where + ": field not declared in display")
        elif chart.type not in UNITS.get(declared[chart.field][1], UNITS["text"]).charts:
            errors.append(where + ": chart type not allowed for unit " + declared[chart.field][1])
        if not isinstance(chart.question, str) or not QUESTION.fullmatch(chart.question):
            errors.append(where + ": invalid question")
    return errors


def registry_errors(policies=None):
    return [error for name, check in CHECKS.items()
            for error in contract_errors(name, check) + display_errors(name, check, policies)]


def presentation(name, policies=None):
    """The validated display of a registered check, or None for the kind-based fallback.

    An invalid declaration is logged without data and ignored at run time; the
    registry self-check test fails on it.
    """
    check = CHECKS.get(name)
    if check is None or check.display is None:
        return None
    errors = display_errors(name, check, policies)
    if errors:
        LOG.warning("Invalid display declaration for %s ignored (%d problems)", name, len(errors))
        return None
    return check.display


def field_spec(name, key, policies=None, version=None):
    """Label, unit, format and policy for one metric key of a registered check.

    ``version`` is the contract version recorded with the measurement (None:
    version 1): a key is resolved with the fields and patterns of that version,
    so a historical report keeps its meaning after later contract changes.
    Keys unknown to that version return None: the viewer shows nothing for them.
    ``declaration`` is the fixed key or pattern the key matched.
    """
    check = CHECKS.get(name)
    resolved = contract(check, version) if check is not None else None
    if resolved is None:
        return None
    kind = resolved.fields.get(key)
    pattern = None
    if kind is None:
        pattern, kind = next(((p, k) for p, k in resolved.patterns if re.fullmatch(p, key)), (None, None))
        if kind is None:
            return None
    d = presentation(name, policies)
    field = dict(d.fields).get(pattern or key) if d else None
    if field is None:
        return {"label": key, "unit": default_unit(kind, key), "format": "auto", "policy": None,
                "kind": kind, "declaration": pattern or key}
    label = field.label
    if pattern is not None:
        label = label.replace("{match}", pattern_match(pattern, key)).replace("{key}", key)
    return {"label": label, "unit": field.unit or default_unit(kind, key), "format": field.format,
            "policy": field.policy, "kind": kind, "declaration": pattern or key}


def adapt_events(filename, events, version=None):
    """Do not persist rejected payloads or include their values in diagnostics.

    New runs record the current VERSION, so they are validated against it.
    """
    version = VERSION if version is None else version
    accepted = []
    rejected = 0
    for event in events:
        if event.get("type") == "operations" and not validate_operation(filename, event, version):
            rejected += 1
        else:
            accepted.append(event)
    return accepted, rejected
