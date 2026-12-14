/* Sakura Reports prototype: helpers, labels and the read-only view model.
 * Production renders the same model server-side (Jinja2); this file exists so
 * the design can be reviewed on synthetic fixtures without a backend. */
"use strict";

const S = window.Sakura = {};

/* ------------------------------------------------------------ escaping */
class Raw { constructor(v) { this.v = v; } toString() { return this.v; } }
S.raw = (v) => new Raw(v);
S.esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
/* Tagged template: every interpolation is escaped unless it is Raw or an array of Raw. */
S.html = (strings, ...values) => {
  let out = strings[0];
  values.forEach((v, i) => {
    if (Array.isArray(v)) out += v.map((x) => (x instanceof Raw ? x.v : S.esc(x))).join("");
    else if (v instanceof Raw) out += v.v;
    else if (v === false || v === null || v === undefined) out += "";
    else out += S.esc(v);
    out += strings[i + 1];
  });
  return new Raw(out);
};
const html = S.html;

/* ------------------------------------------------------------ icons (hand-drawn, 16 grid) */
const P = {
  ok: '<path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
  warn: '<path d="M8 2.2l6.3 11.3H1.7z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="M8 6.5v3.2" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><circle cx="8" cy="11.6" r="1" fill="currentColor"/>',
  err: '<circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M5.6 5.6l4.8 4.8M10.4 5.6l-4.8 4.8" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>',
  unk: '<circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-dasharray="2.4 1.8"/><path d="M6.3 6.4a1.8 1.8 0 113 1.3c-.7.5-1.3.9-1.3 1.8" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/><circle cx="8" cy="11.6" r=".9" fill="currentColor"/>',
  na: '<path d="M4 8h8" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>',
  notrun: '<circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M3.8 12.2l8.4-8.4" stroke="currentColor" stroke-width="1.6"/>',
  skip: '<path d="M3 8h7M8 5l3 3-3 3" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/><path d="M13 4v8" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>',
  notrec: '<circle cx="8" cy="8" r="5.5" fill="none" stroke="currentColor" stroke-width="1.6"/><circle cx="8" cy="8" r="1.4" fill="currentColor"/>',
  info: '<circle cx="8" cy="8" r="6.2" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M8 7.3v4" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/><circle cx="8" cy="4.9" r="1" fill="currentColor"/>',
  chev: '<path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/>',
  sun: '<circle cx="8" cy="8" r="3" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M8 1v2M8 13v2M1 8h2M13 8h2M3 3l1.4 1.4M11.6 11.6L13 13M3 13l1.4-1.4M11.6 4.4L13 3" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>',
  moon: '<path d="M13.5 9.6A5.7 5.7 0 016.4 2.5a5.7 5.7 0 107.1 7.1z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>',
  lock: '<rect x="3" y="7" width="10" height="7" rx="1" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M5.5 7V5a2.5 2.5 0 015 0v2" fill="none" stroke="currentColor" stroke-width="1.5"/>',
};
S.icon = (name, label) => S.raw(`<svg viewBox="0 0 16 16" ${label ? `role="img" aria-label="${S.esc(label)}"` : 'aria-hidden="true"'} focusable="false">${P[name]}</svg>`);

/* ------------------------------------------------------------ vocabulary */
/* Measurement status (producer outcome). Never conflated with severity. */
S.STATUS = {
  OK: { cls: "ok", label: "OK", icon: "ok" },
  WARNING: { cls: "warn", label: "Warning", icon: "warn" },
  ERROR: { cls: "err", label: "Error", icon: "err" },
  UNKNOWN: { cls: "unk", label: "Unknown", icon: "unk" },
  NA: { cls: "na", label: "Not applicable", icon: "na" },
  NOT_CONFIGURED: { cls: "skip", label: "Not configured", icon: "skip" },
  NOT_RECORDED: { cls: "notrec", label: "Not recorded", icon: "notrec" },
  NOT_RUN: { cls: "notrun", label: "Not run", icon: "notrun" },
  NO_DATA: { cls: "unk", label: "No data", icon: "unk" },
  NOT_ASSESSED: { cls: "na", label: "Not assessed", icon: "notrec" },
};
S.tag = (key, text) => { const s = S.STATUS[key] || S.STATUS.UNKNOWN; return html`<span class="tag tag-${s.cls}">${S.icon(s.icon)}${text || s.label}</span>`; };

/* report.status is the stored legacy run status (e-mail uses it too). */
S.REPORT_STATUS = { "OK": "OK", "OSTRZEŻENIE": "WARNING", "WARNING": "WARNING", "BŁĄD": "ERROR", "ERROR": "ERROR" };
S.reportStatusTag = (value) => S.tag(S.REPORT_STATUS[value] || "UNKNOWN", { OK: "OK", WARNING: "Warning", ERROR: "Error" }[S.REPORT_STATUS[value]] || "Unknown status");

S.LEVELS = ["critical", "high", "medium", "low", "info"];
S.LEVEL_LABEL = { critical: "Critical", high: "High", medium: "Medium", low: "Low", info: "Info", none: "No findings", unassessed: "Not assessed" };
S.sev = (level, { big = false, text } = {}) => html`<span class="sev${big ? " sev-lg" : ""}" data-level="${level}">${S.raw(level === "none" || level === "unassessed" ? "" : '<span class="sev-meter" aria-hidden="true"><i></i><i></i><i></i><i></i></span>')}${level === "none" ? S.icon("ok") : ""}${text || S.LEVEL_LABEL[level]}</span>`;

S.EXECUTION = { complete: "Complete", partial: "Partial", failed: "Failed", not_run: "Not run", skipped: "Skipped", not_recorded: "Not recorded" };
S.SKIP_REASON = { not_configured: "Not configured for this host", unsupported_os: "Unsupported operating system", not_applicable: "Not applicable" };
S.DELIVERY = { "Wysłano": "Sent", "Nie wysłano": "Not sent" };

/* Check names: proposal, to be confirmed. Keyed by the registered playbook file. */
S.CHECKS = {
  "diagnostyka.yml": ["Base diagnostics", "health"],
  "diagnostyka-rozszerzona.yml": ["Extended diagnostics", "health"],
  "oom-audyt.yml": ["OOM kills", "health"],
  "systemd-audyt.yml": ["Systemd units", "health"],
  "journal-audyt.yml": ["Journal errors", "logs"],
  "mount-audyt.yml": ["Mounts", "health"],
  "ssh-audyt.yml": ["SSH configuration", "security"],
  "sudo-audyt.yml": ["Sudo policy", "security"],
  "porty-audyt.yml": ["Listening ports", "network"],
  "wazuh-agent-audyt.yml": ["Wazuh agent", "security"],
  "certyfikaty-audyt.yml": ["TLS certificates", "security"],
  "konfiguracja-integralnosc.yml": ["Configuration integrity", "security"],
  "lynis-audyt.yml": ["Lynis audit", "security"],
  "nginx-diagnostyka.yml": ["Nginx", "application"], "apache-diagnostyka.yml": ["Apache", "application"],
  "mysql-diagnostyka.yml": ["MySQL", "application"], "postgresql-diagnostyka.yml": ["PostgreSQL", "application"],
  "wazuh-diagnostyka.yml": ["Wazuh server", "application"], "moodle-diagnostyka.yml": ["Moodle", "application"],
  "keycloak-diagnostyka.yml": ["Keycloak", "application"], "librenms-diagnostyka.yml": ["LibreNMS", "application"],
  "glpi-diagnostyka.yml": ["GLPI", "application"], "stalwart-diagnostyka.yml": ["Stalwart Mail", "application"],
  "semaphore-diagnostyka.yml": ["Semaphore", "application"], "docker-diagnostyka.yml": ["Docker", "application"],
  "php-diagnostyka.yml": ["PHP-FPM", "application"], "cron-audyt.yml": ["Cron", "application"],
  "backup-weryfikacja.yml": ["Backup verification", "backup"],
  "infrastruktura-discover.yml": ["Infrastructure discovery", "discovery"],
  "aktualizacje-audyt-szczegolowy.yml": ["Ubuntu update audit", "updates"],
  "aktualizacje-audyt.yml": ["Update audit (legacy)", "updates"],
  "aktualizacje-security.yml": ["Security update audit (legacy)", "updates"],
  "aktualizacje-pakiety.yml": ["Package update", "maintenance"],
  "aktualizacje-instalacja.yml": ["Update installation", "maintenance"],
  "aktualizacje-security-kontrolowane.yml": ["Controlled security update", "maintenance"],
  "aktualizacje-dnf.yml": ["DNF update", "maintenance"],
  "restart-kontrolowany.yml": ["Controlled restart", "maintenance"],
  "backup-konfiguracji.yml": ["Configuration backup", "maintenance"],
  "logi-czyszczenie.yml": ["Log cleanup", "maintenance"], "apt-czyszczenie.yml": ["APT cache cleanup", "maintenance"],
  "kernel-czyszczenie.yml": ["Kernel cleanup", "maintenance"], "usluga-restart.yml": ["Service restart", "maintenance"],
  "usluga-reload.yml": ["Service reload", "maintenance"],
};
S.CATEGORY = { health: "System health", logs: "Logs", security: "Security", network: "Network",
  application: "Applications", backup: "Backup", updates: "Updates", maintenance: "Maintenance", discovery: "Discovery", other: "Other checks" };
S.CATEGORY_ORDER = ["maintenance", "health", "logs", "security", "network", "application", "backup", "updates", "discovery", "other"];
S.checkName = (file) => (S.CHECKS[file] || [file])[0];
S.checkCat = (file) => (S.CHECKS[file] || [null, (window.SAKURA_FIXTURES.registry[file] || {}).category || "other"])[1];

S.PROFILE_KIND = { health: "Health profile", security: "Security profile", applications: "Applications profile",
  backup: "Backup profile", comprehensive: "Comprehensive profile", updates: "Updates profile", routine: "Routine profile",
  check: "Single check", maintenance: "Maintenance", legacy: "Legacy report" };

/* Finding titles: rule_id is the stable contract; titles are presentation. */
S.RULES = {
  "disk.capacity": "Filesystem nearly full", "disk.inodes": "Inode usage high", "disk.producer_warning": "Disk warning below rule threshold",
  "memory.pressure": "Memory pressure", "memory.oom": "Processes killed by the OOM killer",
  "tls.expiry": "Certificate expiring", "tls.probe_failed": "TLS probe failed",
  "logs.errors": "Errors in the system journal", "service.failed_units": "Failed systemd units",
  "service.expected_inactive": "Expected service not active", "service.base_unhealthy": "Base service not active",
  "ssh.permitrootlogin": "SSH allows root login", "ssh.passwordauthentication": "SSH allows password authentication",
  "ssh.permitemptypasswords": "SSH permits empty passwords", "sudo.uid_zero": "Unexpected UID 0 accounts",
  "sudo.unresolved": "Unresolved sudo policy checks", "wazuh.agent_connection": "Wazuh agent not connected",
  "integrity.changed": "Configuration file changed", "application.stale_heartbeat": "Application heartbeat is stale",
  "application.clock_skew": "Heartbeat timestamp is in the future", "docker.container_unhealthy": "Container missing, stopped or unhealthy",
  "backup.restore_unverified": "Restore has not been tested", "updates.security": "Security updates available",
  "updates.available": "Package updates available", "updates.unplanned": "Updates outside the simulated upgrade",
  "updates.held": "Held packages", "system.reboot_required": "Reboot required",
  "maintenance.preview_changed": "Preview changed installed packages",
  "measurement.incomplete": "Measurement incomplete", "measurement.invalid": "Measurement rejected by contract",
  "measurement.missing_or_ambiguous": "Measurement missing or duplicated", "measurement.services_incomplete": "Base service measurements incomplete",
  "check.error": "Check reported an error", "check.warning": "Check reported a warning",
  "execution.not_run": "Check was not run", "execution.incomplete": "Execution incomplete",
  "execution.host_failed": "Host failed or was unreachable", "profile.no_applicable_checks": "No applicable checks for host",
  "report.error": "Report did not complete",
};
/* Thresholds belong to a rules version. Shown only where the version is known. */
S.THRESHOLDS = { 1: { disk: [75, 90], inode: [75, 90], memory: [85, 95], tls: [30, 7] } };
S.THRESHOLDS[2] = S.THRESHOLDS[1]; S.THRESHOLDS[3] = S.THRESHOLDS[1];

/* ------------------------------------------------------------ time and numbers */
const TZ = "Europe/Warsaw";
const fmtDate = new Intl.DateTimeFormat("en-GB", { timeZone: TZ, day: "numeric", month: "short", year: "numeric" });
const fmtTime = new Intl.DateTimeFormat("en-GB", { timeZone: TZ, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const fmtWeekday = new Intl.DateTimeFormat("en-GB", { timeZone: TZ, weekday: "short" });
S.when = (iso) => {
  if (!iso) return { date: "Unknown", time: "", full: "Unknown time" };
  const d = new Date(iso);
  if (isNaN(d)) return { date: iso, time: "", full: iso };
  return { date: fmtDate.format(d), time: fmtTime.format(d), weekday: fmtWeekday.format(d), full: `${fmtDate.format(d)}, ${fmtTime.format(d)}` };
};
S.duration = (a, b) => {
  if (!a || !b) return "Unknown";
  const s = Math.round((new Date(b) - new Date(a)) / 1000);
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60), r = s % 60;
  return m < 60 ? `${m} min ${r ? r + " s" : ""}`.trim() : `${Math.floor(m / 60)} h ${m % 60} min`;
};
S.bytes = (n) => { const u = ["B", "KiB", "MiB", "GiB", "TiB"]; let i = 0; let v = n; while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; } return `${v.toFixed(i ? 1 : 0)} ${u[i]}`; };
S.days = (sec) => sec >= 86400 ? `${Math.floor(sec / 86400)} d ${Math.floor((sec % 86400) / 3600)} h` : `${Math.floor(sec / 3600)} h ${Math.floor((sec % 3600) / 60)} min`;
S.age = (sec) => sec < 120 ? `${sec} s` : sec < 7200 ? `${Math.round(sec / 60)} min` : `${(sec / 3600).toFixed(1)} h`;
S.plural = (n, one, many) => `${n} ${n === 1 ? one : many || one + "s"}`;

/* ------------------------------------------------------------ view model */
/* Turns one stored report into what the views need. Reads only registered
 * fields; nothing is inferred that the report does not say. */
S.model = (id, report) => {
  const a = report.assessment || null;
  const profile = report.profile || null;
  const runs = report.runs.map((run, i) => {
    const runId = run.run_id || "run-" + String(i + 1).padStart(4, "0");
    const file = run.playbook || { health: "diagnostyka.yml", audit: "aktualizacje-audyt-szczegolowy.yml" }[run.task] || run.task;
    const stats = run.events.filter((e) => e.type === "stats");
    return { ...run, runId, file, stats: stats.length === 1 ? stats[0].hosts : null, statsCount: stats.length };
  });
  /* Per check, per host: the measured events, linked back to (run_id, event_index). */
  const checks = new Map();
  const ensure = (file) => { if (!checks.has(file)) checks.set(file, { file, rows: [], runs: [], skipped: [] }); return checks.get(file); };
  for (const run of runs) {
    const c = ensure(run.file);
    c.runs.push(run);
    const hosts = new Set([...(run.expected_hosts || []), ...Object.keys(run.stats || {})]);
    run.events.forEach((e) => { if (e.host) hosts.add(e.host); });
    for (const host of [...hosts].sort()) {
      const events = run.events.map((e, idx) => ({ e, idx })).filter(({ e }) => e.host === host && e.type !== "stats");
      const exec = a ? a.checks.find((x) => x.run_id === run.runId && x.host === host && x.phase === "run") : null;
      c.rows.push({ host, run, events, exec, measurement: exec ? exec.measurement_status : (run.not_run ? "NOT_RUN" : "NOT_ASSESSED") });
    }
  }
  if (profile) {
    profile.skipped.forEach((s) => ensure(s.check).skipped.push(s));
    profile.checks.forEach((f) => ensure(f));
  }
  const appChecks = (report.application_checks || []).map((c, i) => ({ ...c, index: i }));
  /* Findings with their source row. */
  const findings = a ? a.findings.map((f, i) => ({ ...f, index: i, value: S.findingValue(report, runs, f) })) : [];
  /* Host list = every host the report says something about. */
  const hosts = new Set(profile ? profile.expected_hosts : []);
  checks.forEach((c) => { c.rows.forEach((r) => hosts.add(r.host)); c.skipped.forEach((s) => hosts.add(s.host)); });
  appChecks.forEach((c) => hosts.add(c.host));
  return { id, report, a, profile, runs, checks, appChecks, findings, hosts: [...hosts].sort(),
    rulesVersion: a ? a.rules_version : null, legacy: !report.schema_version, assessed: !!a };
};

S.findingValue = (report, runs, f) => {
  if (!f.metric) return null;
  if (f.application_index !== undefined) return (report.application_checks[f.application_index].metrics || {})[f.metric];
  const run = runs.find((r) => r.runId === f.run_id);
  if (!run || f.event_index === undefined) return null;
  const e = run.events[f.event_index];
  if (!e) return null;
  return e.type === "operations" ? e.metrics[f.metric] : e[f.metric];
};

/* Coverage: execution state of every planned host/check pair (from assessment). */
S.coverage = (m) => {
  const counts = { OK: 0, WARNING: 0, ERROR: 0, NOT_RECORDED: 0, NA: 0, UNKNOWN: 0, FAILED: 0, NOT_RUN: 0, SKIPPED: 0 };
  if (!m.a) return null;
  for (const c of m.a.checks) {
    if (c.phase !== "run" && c.phase !== "profile") continue;
    if (c.execution === "not_run") counts.NOT_RUN++;
    else if (c.execution === "skipped") counts.SKIPPED++;
    else if (c.execution === "failed") counts.FAILED++;
    else if (c.measurement_status === "NOT_RECORDED") counts.NOT_RECORDED++;
    else counts[c.measurement_status in counts ? c.measurement_status : "UNKNOWN"]++;
  }
  const planned = Object.values(counts).reduce((x, y) => x + y, 0) - counts.SKIPPED;
  return { counts, planned, measured: counts.OK + counts.WARNING + counts.ERROR + counts.NA + counts.NOT_RECORDED };
};

S.highest = (a) => !a ? "unassessed" : (S.LEVELS.find((l) => a.severity_counts[l]) || "none");

/* One state per planned host/check pair. Used by the matrix, the charts and
 * their tables, so every view counts the same thing. null = not in scope. */
S.pairState = (m, file, host) => {
  const c = m.checks.get(file);
  if (!c) return null;
  const skip = c.skipped.find((x) => x.host === host);
  if (skip) return { key: "SKIPPED", label: S.SKIP_REASON[skip.reason] || skip.reason, icon: "skip", cls: "skip" };
  const row = c.rows.find((x) => x.host === host);
  if (!row) return null;
  if (row.run.not_run) return { key: "NOT_RUN", label: "Not run", icon: "notrun", cls: "notrun" };
  if (row.exec && row.exec.execution === "failed") return { key: "FAILED", label: "Host failed or unreachable", icon: "err", cls: "err", row };
  const st = S.STATUS[row.measurement] ? row.measurement : "UNKNOWN";
  return { key: st, label: S.STATUS[st].label, icon: S.STATUS[st].icon, cls: S.STATUS[st].cls, row };
};
/* Order and wording of measurement states in charts and legends. */
S.STATE_ORDER = [["OK", "OK"], ["WARNING", "Warning"], ["ERROR", "Error"], ["FAILED", "Host failed or unreachable"], ["UNKNOWN", "Unknown"],
  ["NOT_RECORDED", "Not recorded"], ["NA", "Not applicable"], ["NOT_RUN", "Not run"], ["NOT_ASSESSED", "Not assessed"]];

/* Report IDs: the time part is already shown, so the visible ID is the
 * random suffix; the full ID is in the title attribute and copy button. */
S.shortId = (id) => (id.split("-")[1] || id).slice(0, 8);

/* Maintenance runs are stored as "<playbook> | <mode>" (sakura_playbooks).
 * Shown with the English check name; the stored title stays visible. */
S.MODE = { Apply: "applied", Preview: "preview only", "Run report": "", "Run as written": "" };
S.reportTitle = (title) => {
  const m = /^([\w.-]+\.yml) \| (.+)$/.exec(title || "");
  if (!m) return title;
  const mode = S.MODE[m[2]];
  return S.checkName(m[1]) + (mode === undefined ? `, ${m[2]}` : mode ? `, ${mode}` : "");
};
