/* Per-check result renderers. Each renders only registered fields of the
 * producing playbook; unknown checks fall back to a registry-driven table. */
"use strict";
(() => {
const S = window.Sakura, html = S.html;
const R = S.renderers = {};

/* ------------------------------------------------------------ shared pieces */
S.anchor = (file, host) => "m-" + file.replace(/\.yml$/, "").replace(/[^a-z0-9-]/gi, "-") + "--" + host;
const op = (row) => { const x = row.events.find(({ e }) => e.type === "operations"); return x ? x.e : null; };
const ev = (row, type) => { const x = row.events.find(({ e }) => e.type === type); return x ? x.e : null; };
const hostCell = (file, row) => html`<th scope="row" class="host" id="${S.anchor(file, row.host)}">${row.host}</th>`;
const statusOf = (row) => { const e = op(row); return e ? e.status : null; };
const rowTag = (row) => {
  if (row.exec && row.exec.execution === "failed") return S.tag("ERROR", "Host failed");
  const st = row.measurement;
  return S.tag(st in S.STATUS ? st : "UNKNOWN");
};
const list = (items, flag) => items && items.length
  ? html`<ul class="cell-list">${items.map((x) => html`<li class="${flag ? "flag" : ""}">${x}</li>`)}</ul>`
  : html`<span class="muted">None</span>`;

S.gauge = (value, [w, h] = [], { max = 100, unit = "%", label, fmt } = {}) => {
  if (typeof value !== "number") return html`<span class="muted">No data</span>`;
  const pct = Math.max(0, Math.min(100, (value / max) * 100));
  const cls = h !== undefined && value >= h ? "err" : w !== undefined && value >= w ? "warn" : "";
  const word = cls === "err" ? "above high threshold" : cls === "warn" ? "above warning threshold" : "below thresholds";
  const ticks = [w, h].filter((t) => t !== undefined).map((t) => S.raw(`<span class="gauge-tick" style="left:${(t / max) * 100}%"></span>`));
  return html`<div class="gauge" ${S.raw(label ? `aria-label="${S.esc(label)}: ${value}${unit}, ${word}"` : "")} role="img">
    <div class="gauge-track" aria-hidden="true"><div class="gauge-fill ${cls}" style="width:${pct}%"></div>${ticks}</div>
    <span class="gauge-val ${cls}">${fmt ? fmt(value) : (Number.isInteger(value) ? value : value.toFixed(1)) + unit}</span></div>`;
};

/* Hosts without a usable measurement are listed, never silently dropped. */
const missing = (c, m) => {
  const rows = c.rows.filter((r) => !op(r) && !r.events.some(({ e }) => ["health", "audit", "maintenance", "package_delta"].includes(e.type)));
  if (!rows.length) return "";
  return html`<div><h5 class="subhead">Hosts without a measurement</h5>
    <div class="table-wrap" tabindex="0"><table class="data"><thead><tr><th scope="col">Host</th><th scope="col">State</th><th scope="col">Recorded reason</th></tr></thead><tbody>
    ${rows.map((r) => html`<tr>${hostCell(c.file, r)}<td>${r.run.not_run ? S.tag("NOT_RUN") : r.events.some(({ e }) => e.type === "unreachable") ? S.tag("ERROR", "Unreachable") : S.tag("UNKNOWN", "No measurement")}</td>
      <td>${r.run.note || (r.events.some(({ e }) => e.type === "unreachable") ? "Host did not respond to Ansible." : "No result was recorded for this host.")}</td></tr>`)}
    </tbody></table></div></div>`;
};
const naHosts = (c) => {
  const rows = c.rows.filter((r) => op(r) && op(r).status === "NA");
  const skipped = c.skipped;
  if (!rows.length && !skipped.length) return "";
  return html`<p class="na-list">${rows.length ? html`Reported as not applicable on ${rows.map((r) => r.host).join(", ")}. ` : ""}${Object.entries(skipped.reduce((acc, s) => ((acc[s.reason] = acc[s.reason] || []).push(s.host), acc), {})).map(([reason, hosts]) => html`Skipped by the profile, ${(S.SKIP_REASON[reason] || reason).toLowerCase()}: ${hosts.join(", ")}. `)}</p>`;
};
const measured = (c) => c.rows.filter((r) => op(r) && op(r).status !== "NA");
const table = (head, rows, caption) => html`<div class="table-wrap" tabindex="0"><table class="data">${caption ? html`<caption>${caption}</caption>` : ""}<thead><tr>${head.map((h) => html`<th scope="col" class="${/^(CPU|Swap|Kills|Errors|Candidates|Security|Simulated|Held|Sockets|Timers|Not upgraded|HTTP)/.test(h) ? "num" : ""}">${h}</th>`)}</tr></thead><tbody>${rows}</tbody></table></div>`;

/* ------------------------------------------------------------ health */
R["diagnostyka-rozszerzona.yml"] = (c, ctx) => {
  const t = ctx.th;
  const rows = measured(c).map((r) => {
    const m = op(r).metrics;
    const disks = Object.keys(m).filter((k) => k.startsWith("Disk percent ")).sort();
    const inodes = Object.keys(m).filter((k) => k.startsWith("Inode percent "));
    const maxInode = inodes.reduce((best, k) => (m[k] > (best ? m[best] : -1) ? k : best), null);
    return html`<tr>${hostCell(c.file, r)}<td>${rowTag(r)}</td>
      <td class="num">${m["CPU busy percent"]}%</td>
      <td>${S.gauge(m["Memory used percent"], t ? t.memory : [], { label: "Memory used" })}</td>
      <td class="num nowrap">${m["Swap used MiB"]} / ${m["Swap total MiB"]} MiB</td>
      <td><div class="disks">${disks.map((k) => html`<div class="disk"><code title="${k.slice(13)}">${k.slice(13)}</code>${S.gauge(m[k], t ? t.disk : [], { label: "Disk " + k.slice(13) })}</div>`)}</div></td>
      <td>${maxInode ? html`<div class="disk"><code>${maxInode.slice(14)}</code> ${S.gauge(m[maxInode], t ? t.inode : [], { label: "Inodes " + maxInode.slice(14) })}</div>` : html`<span class="muted">No data</span>`}</td>
      <td class="nowrap">${S.days(m["Uptime seconds"])}</td></tr>`;
  });
  return html`${rows.length ? table(["Host", "Status", "CPU busy", "Memory used", "Swap used", "Disk usage by mount", "Highest inode use", "Uptime"], rows,
    t ? `Vertical marks show the rule thresholds: memory ${t.memory[0]}% and ${t.memory[1]}%, disk and inodes ${t.disk[0]}% and ${t.disk[1]}%. A single CPU reading is not assessed.` : "Thresholds are not shown: this report has no assessment.") : ""}
    ${naHosts(c)}${missing(c, ctx.m)}`;
};

R["diagnostyka.yml"] = (c, ctx) => {
  const t = ctx.th;
  const rows = c.rows.filter((r) => ev(r, "health")).map((r) => {
    const h = ev(r, "health");
    const services = r.events.filter(({ e }) => e.type === "service").map(({ e }) => e.status.split(": "));
    return html`<tr>${hostCell(c.file, r)}<td>${rowTag(r)}</td><td>${S.gauge(h.root, t ? t.disk : [], { label: "Root filesystem" })}</td>
      <td>${services.map(([n, st]) => html`${S.tag(st === "active" ? "OK" : "ERROR", `${n}: ${st}`)} `)}</td></tr>`;
  });
  return html`${table(["Host", "Status", "Root filesystem", "Base services"], rows,
    m_legacyNote(ctx))}${missing(c, ctx.m)}`;
};
const m_legacyNote = (ctx) => ctx.m.assessed ? "Base diagnostics record root usage and three base services; the producer does not report its own status, so measurements show as Not recorded." : "Recorded root filesystem use and base service states.";

R["oom-audyt.yml"] = (c) => html`${table(["Host", "Status", "Kills in last 24 h", "Victims"], measured(c).map((r) => {
  const m = op(r).metrics;
  return html`<tr>${hostCell(c.file, r)}<td>${rowTag(r)}</td><td class="num ${m["OOM kills last 24h"] ? "flag" : ""}">${m["OOM kills last 24h"]}</td><td>${list(m.Victims)}</td></tr>`;
}))}${naHosts(c)}${missing(c)}`;

R["systemd-audyt.yml"] = (c) => html`${table(["Host", "Status", "Failed units", "Timers configured", "Watched units"], measured(c).map((r) => {
  const m = op(r).metrics;
  const units = Object.keys(m).filter((k) => k.startsWith("Service "));
  return html`<tr>${hostCell(c.file, r)}<td>${rowTag(r)}</td><td>${list(m["Failed services"], true)}</td><td class="num">${m["Expected timers configured"]}</td>
    <td>${units.length ? units.map((k) => html`${S.tag(m[k] === "active" ? "OK" : "ERROR", k.slice(8) + ": " + m[k])} `) : html`<span class="muted">None configured</span>`}</td></tr>`;
}))}${naHosts(c)}${missing(c)}`;

R["journal-audyt.yml"] = (c) => html`${table(["Host", "Status", "Errors in last 24 h", "Units with errors"], measured(c).map((r) => {
  const m = op(r).metrics;
  return html`<tr>${hostCell(c.file, r)}<td>${rowTag(r)}</td><td class="num">${m["Error records last 24h"]}</td><td>${list(m["Units with errors"])}</td></tr>`;
}))}${naHosts(c)}${missing(c)}`;

R["mount-audyt.yml"] = (c) => html`${table(["Host", "Status", "Mount point", "State"], measured(c).flatMap((r) => {
  const m = op(r).metrics;
  return Object.keys(m).filter((k) => k.startsWith("/")).sort().map((k, i) => html`<tr>${i === 0 ? hostCell(c.file, r) : html`<td></td>`}<td>${i === 0 ? rowTag(r) : ""}</td><td><code>${k}</code></td><td class="${m[k] === "Accessible" ? "" : "flag"}">${m[k]}</td></tr>`);
}))}${naHosts(c)}${missing(c)}`;

/* ------------------------------------------------------------ security */
const SSH_RISK = { permitrootlogin: "yes", passwordauthentication: "yes", permitemptypasswords: "yes", x11forwarding: "yes" };
R["ssh-audyt.yml"] = (c) => {
  const keys = ["permitrootlogin", "passwordauthentication", "pubkeyauthentication", "kbdinteractiveauthentication", "permitemptypasswords", "x11forwarding"];
  const rows = measured(c).map((r) => {
    const m = op(r).metrics;
    return html`<tr>${hostCell(c.file, r)}<td>${rowTag(r)}</td>${keys.map((k) => html`<td class="${SSH_RISK[k] === m[k] ? (k === "x11forwarding" ? "flag-warn" : "flag") : ""}"><code>${m[k] ?? "–"}</code></td>`)}</tr>`;
  });
  const scope = [...new Set(measured(c).map((r) => op(r).metrics.Scope).filter(Boolean))];
  return html`<div class="table-wrap" tabindex="0"><table class="data"><caption>Effective sshd settings. Highlighted values are the ones the rules flag. ${scope.length ? "Scope: " + scope.join(", ") + "." : ""}</caption>
    <thead><tr><th scope="col">Host</th><th scope="col">Status</th>${keys.map((k) => html`<th scope="col"><code>${k}</code></th>`)}</tr></thead><tbody>${rows}</tbody></table></div>${naHosts(c)}${missing(c)}`;
};

R["sudo-audyt.yml"] = (c) => html`${table(["Host", "Status", "UID 0 accounts", "Interactive accounts with sudo", "Explicitly denied", "Unresolved"], measured(c).map((r) => {
  const m = op(r).metrics;
  return html`<tr>${hostCell(c.file, r)}<td>${rowTag(r)}</td><td>${list(m["UID zero accounts"], m["UID zero accounts"].length !== 1)}</td>
    <td>${list(m["Local interactive accounts with sudo rules"])}</td><td>${list(m["Accounts explicitly denied sudo"])}</td><td>${list(m["Unresolved accounts"], true)}</td></tr>`;
}))}${naHosts(c)}${missing(c)}`;

R["porty-audyt.yml"] = (c) => {
  const rows = measured(c).flatMap((r) => {
    const m = op(r).metrics;
    return m.Listeners.map((l, i) => {
      const [proto, endpoint, proc] = l.split(" ");
      const idx = endpoint.lastIndexOf(":");
      const addr = endpoint.slice(0, idx), port = endpoint.slice(idx + 1);
      const local = /^(127\.|\[::1\]|localhost)/.test(addr);
      return html`<tr>${i === 0 ? hostCell(c.file, r) : html`<td></td>`}<td class="num">${i === 0 ? m["Listening sockets"] : ""}</td><td>${proto}</td><td><code>${addr}</code></td><td class="num">${port}</td><td>${local ? "Local only" : "All interfaces"}</td><td><code>${proc || "Unknown"}</code></td></tr>`;
    });
  });
  return html`${table(["Host", "Sockets", "Protocol", "Address", "Port", "Exposure", "Process"], rows, "Listening sockets as reported by ss. The rules do not judge which ports are expected; review against the intended service list.")}${naHosts(c)}${missing(c)}`;
};

R["wazuh-agent-audyt.yml"] = (c) => html`${table(["Host", "Status", "Role", "Agent version", "Manager connection", "Service"], measured(c).map((r) => {
  const m = op(r).metrics;
  const svc = Object.keys(m).filter((k) => k.startsWith("Service "));
  const conn = m["Manager connection"];
  return html`<tr>${hostCell(c.file, r)}<td>${rowTag(r)}</td><td>${m.Role}</td><td><code>${m["Agent version"] || m["Manager version"] || "–"}</code></td>
    <td class="${conn === "disconnected" || conn === "pending" ? "flag" : ""}">${conn || (m["Agent audit"] || "–")}</td><td>${svc.map((k) => S.tag(m[k] === "active" ? "OK" : "ERROR", k.slice(8) + ": " + m[k]))}</td></tr>`;
}))}${naHosts(c)}${missing(c)}`;

R["certyfikaty-audyt.yml"] = (c, ctx) => {
  const t = ctx.th ? ctx.th.tls : null;
  const items = [], failed = [];
  measured(c).forEach((r) => {
    const m = op(r).metrics;
    Object.keys(m).filter((k) => !k.endsWith(" days remaining") && !k.startsWith("Service ")).forEach((k) => {
      const days = m[k + " days remaining"];
      if (typeof days === "number") items.push({ host: r.host, endpoint: k, days });
      else failed.push({ host: r.host, endpoint: k, text: m[k] });
    });
  });
  items.sort((x, y) => x.days - y.days);
  const lo = Math.min(-10, ...items.map((i) => i.days)), hi = Math.max(120, ...items.map((i) => i.days));
  const x = (d) => ((d - lo) / (hi - lo)) * 100;
  const bars = items.map((i) => {
    const cls = t && i.days <= t[1] ? "err" : t && i.days <= t[0] ? "warn" : "";
    const left = x(Math.min(0, i.days)), width = Math.abs(x(i.days) - x(0));
    return html`<div class="hbar" id="${S.anchor(c.file, i.host)}-${i.endpoint.replace(/[^a-z0-9]/gi, "-")}">
      <span class="hbar-label"><code title="${i.endpoint} on ${i.host}">${i.endpoint}</code><span class="r-sub mono">${i.host}</span></span>
      <div class="track" role="img" aria-label="${i.endpoint}: ${i.days} days remaining">
        <div class="bar ${cls}" style="left:${i.days < 0 ? x(i.days) : x(0)}%;width:${width}%"></div>
        ${t ? S.raw(`<span class="rule" style="left:${x(t[1])}%"></span><span class="rule" style="left:${x(t[0])}%"></span>`) : ""}
        ${S.raw(`<span class="rule" style="left:${x(0)}%;opacity:.4"></span>`)}
      </div>
      <span class="val ${cls ? "flag" + (cls === "warn" ? "-warn" : "") : ""}">${i.days < 0 ? `Expired ${-i.days} d ago` : `${i.days} days`}</span></div>`;
  });
  const ticks = [...(t ? [t[1], t[0]] : [0]), 90].filter((d) => d >= lo && d <= hi);
  return html`
    ${items.length ? html`<div><h5 class="subhead">Days until expiry</h5><div class="hbars">${bars}
      <div class="hbar-axis" aria-hidden="true"><span></span><div class="ticks">${ticks.map((d) => S.raw(`<span style="left:${x(d)}%">${d === 0 ? "today" : d + " d"}</span>`))}</div><span></span></div></div>
      <p class="chart-note">${t ? `Marks at ${t[1]} and ${t[0]} days are the rule thresholds (high and medium). Expired certificates are critical.` : "No thresholds shown: report not assessed."}</p></div>` : ""}
    ${failed.length ? html`<div><h5 class="subhead">Endpoints without a verified certificate</h5>${table(["Host", "Endpoint", "Result"], failed.map((f) => html`<tr><td class="host">${f.host}</td><td><code>${f.endpoint}</code></td><td class="flag">${f.text}</td></tr>`))}</div>` : ""}
    ${table(["Host", "Status", "Endpoints"], measured(c).map((r) => html`<tr>${hostCell(c.file, r)}<td>${rowTag(r)}</td><td>${Object.keys(op(r).metrics).filter((k) => !k.endsWith("remaining") && !k.startsWith("Service ")).length}</td></tr>`))}
    ${naHosts(c)}${missing(c)}`;
};

R["konfiguracja-integralnosc.yml"] = (c) => html`${table(["Host", "Status", "File", "State"], measured(c).flatMap((r) => {
  const m = op(r).metrics;
  return Object.keys(m).filter((k) => k.startsWith("/")).sort().map((k, i) => html`<tr>${i === 0 ? hostCell(c.file, r) : html`<td></td>`}<td>${i === 0 ? rowTag(r) : ""}</td><td><code>${k}</code></td><td class="${m[k] === "Unchanged" ? "" : "flag"}">${m[k]}</td></tr>`);
}), "Files compared with their approved checksums. A change is not necessarily unauthorised; confirm it against the change record.")}${naHosts(c)}${missing(c)}`;

/* ------------------------------------------------------------ applications */
const services = (m) => Object.keys(m).filter((k) => k.startsWith("Service ") && k !== "Service checks");
const appCard = (file, r, ctx) => {
  const m = op(r).metrics;
  const hb = Object.keys(m).find((k) => / heartbeat age seconds$/.test(k));
  const hbMax = hb ? m[hb.replace("age seconds", "maximum age seconds")] : null;
  const known = new Set(["HTTP status", "HTTP check", "Service checks", ...services(m), hb, hb && hb.replace("age seconds", "maximum age seconds")]);
  const rest = Object.keys(m).filter((k) => !known.has(k)).sort();
  return html`<tr>${hostCell(file, r)}<td>${rowTag(r)}</td>
    <td class="num">${m["HTTP status"] ?? html`<span class="muted">–</span>`}${m["HTTP check"] ? html`<span class="r-sub">${m["HTTP check"]}</span>` : ""}</td>
    <td>${services(m).length ? services(m).map((k) => html`${S.tag(m[k] === "active" ? "OK" : m[k] === "unknown" ? "UNKNOWN" : "ERROR", k.slice(8) + ": " + m[k])} `) : html`<span class="muted">${m["Service checks"] || "None"}</span>`}</td>
    <td>${hb ? html`${S.gauge(m[hb], [undefined, hbMax], { max: Math.max(m[hb], hbMax) * 1.15, fmt: S.age, label: hb })}<span class="r-sub">Limit ${S.age(hbMax)}</span>` : html`<span class="muted">–</span>`}</td>
    <td>${rest.length ? html`<dl class="kv">${rest.map((k) => html`<dt>${k}</dt><dd>${Array.isArray(m[k]) ? m[k].join(", ") : m[k]}</dd>`)}</dl>` : ""}</td></tr>`;
};
const appRenderer = (c, ctx) => html`${table(["Host", "Status", "HTTP", "Services", "Heartbeat", "Other results"], measured(c).map((r) => appCard(c.file, r, ctx)))}${naHosts(c)}${missing(c)}`;
["nginx", "apache", "mysql", "postgresql", "wazuh", "moodle", "keycloak", "librenms", "glpi", "stalwart", "semaphore", "php"].forEach((n) => { R[n + "-diagnostyka.yml"] = appRenderer; });
R["cron-audyt.yml"] = appRenderer;

R["docker-diagnostyka.yml"] = (c) => html`${measured(c).map((r) => {
  const m = op(r).metrics;
  const bad = new Set([...(m["Unhealthy or dead containers"] || []), ...(m["Expected containers not running"] || [])]);
  return html`<div id="${S.anchor(c.file, r.host)}"><h5 class="subhead"><span class="mono">${r.host}</span> ${rowTag(r)} <span class="muted">${m["Running count"]} of ${m["Container count"]} running</span></h5>
    ${table(["Container", "State", "Health"], (m["Container states"] || []).map((s) => { const [n, st, h] = s.split(" "); return html`<tr><td><code>${n}</code></td><td class="${st !== "running" && bad.has(n) ? "flag" : ""}">${st}</td><td class="${bad.has(n) ? "flag" : ""}">${h === "none" ? "No health check" : h}</td></tr>`; }))}
    ${(m["Expected containers missing"] || []).length ? html`<p class="flag">Expected but missing: ${m["Expected containers missing"].join(", ")}</p>` : ""}
    ${m["Expected containers"] ? html`<p class="hint">Expected containers: ${m["Expected containers"].toLowerCase()}</p>` : ""}</div>`;
})}${naHosts(c)}${missing(c)}`;

/* ------------------------------------------------------------ backup */
R["backup-weryfikacja.yml"] = (c) => html`${table(["Host", "Status", "Archive", "Size", "SHA256", "Structure", "Restore test"], measured(c).map((r) => {
  const m = op(r).metrics;
  return html`<tr>${hostCell(c.file, r)}<td>${rowTag(r)}</td><td><code>${m.Archive}</code><span class="r-sub">${m.Result}</span></td><td class="num nowrap">${S.bytes(m["Archive bytes"])}</td>
    <td class="${m["SHA256 verification"] === "OK" ? "" : "flag"}">${m["SHA256 verification"]}</td><td>${m["Archive structure"]}</td><td>${m["Restore test"]}</td></tr>`;
}), "Checksum and structure checks confirm the archive is intact; they do not prove it can be restored.")}${naHosts(c)}${missing(c)}`;

/* ------------------------------------------------------------ updates */
R["aktualizacje-audyt-szczegolowy.yml"] = (c) => {
  const rows = c.rows.filter((r) => ev(r, "audit"));
  const max = Math.max(1, ...rows.map((r) => ev(r, "audit").kandydaci));
  return html`${table(["Host", "Status", "Candidates", "Security", "Simulated upgrade", "Not upgraded", "Held", "Reboot required", "Composition"], rows.map((r) => {
    const a = ev(r, "audit");
    const sec = a.ubuntu_security, held = a.held_candidates || 0, other = Math.max(0, a.kandydaci - sec - held);
    return html`<tr>${hostCell(c.file, r)}<td>${rowTag(r)}</td><td class="num">${a.kandydaci}</td><td class="num ${sec ? "flag" : ""}">${sec}</td><td class="num">${a.symulacja_upgrade}</td>
      <td class="num">${a.symulacja_nieaktualizowane}</td><td class="num">${a.held_candidates ?? "–"}</td><td>${a.restart ? html`<span class="flag-warn">Yes</span>` : "No"}</td>
      <td><div class="ubar" role="img" aria-label="${sec} security, ${other} other, ${held} held of ${a.kandydaci}" style="width:${Math.max(8, (a.kandydaci / max) * 100)}%">
        <span class="sec" style="flex:${sec}"></span><span class="oth" style="flex:${other}"></span><span class="held" style="flex:${held}"></span></div></td></tr>`;
  }), "Composition: red is security candidates, grey other candidates, hatched held packages. Bar length is relative to the host with the most candidates. Nothing was installed.")}
  ${naHosts(c)}${missing(c)}`;
};

/* ------------------------------------------------------------ maintenance */
const maintenance = (c, ctx) => html`${c.rows.map((r) => {
  const d = ev(r, "package_delta"), mt = ev(r, "maintenance");
  const planned = new Map(((d && d.planned) || []).map((p) => [p.name, p]));
  return html`<div id="${S.anchor(c.file, r.host)}">
    <h5 class="subhead"><span class="mono">${r.host}</span> ${mt ? (mt.preview ? "Preview only, nothing changed" : "Changes applied") : ""}</h5>
    ${d ? table(["Package", "Before", "After", "Planned"], d.actual.map((p) => {
      const pl = planned.get(p.name);
      return html`<tr><td><code>${p.name}</code></td><td><code>${p.old ?? "not installed"}</code></td><td><code>${p.new ?? "removed"}</code></td><td>${!d.planned ? html`<span class="muted">No plan recorded</span>` : pl && pl.new === p.new ? "As planned" : html`<span class="flag">Not in plan</span>`}</td></tr>`;
    }), `${S.plural(d.actual.length, "package")} changed.`) : html`<p class="muted">No package changes recorded.</p>`}
    ${mt ? html`<dl class="kv">
      <dt>Reboot required</dt><dd>${mt.reboot_required ? html`<span class="flag-warn">Yes, not performed automatically</span>` : "No"}</dd>
      ${mt.rebooted !== null ? html`<dt>Rebooted</dt><dd>${mt.rebooted ? `Yes, ${mt.reboot_seconds ?? "unknown"} s` : "No"}</dd>` : ""}
      <dt>Services checked</dt><dd>${mt.services_checked ? mt.services_checked.join(", ") : "Not recorded"}</dd>
      <dt>Failed units before</dt><dd>${mt.failed_before ? (mt.failed_before.join(", ") || "None") : "Not recorded"}</dd>
      <dt>Failed units after</dt><dd>${mt.failed_after ? (mt.failed_after.join(", ") || "None") : "Not recorded"}</dd></dl>` : ""}
  </div>`;
})}${missing(c)}`;
["aktualizacje-pakiety.yml", "aktualizacje-instalacja.yml", "aktualizacje-security-kontrolowane.yml", "restart-kontrolowany.yml"].forEach((f) => { R[f] = maintenance; });

/* Before / After application checks around controlled maintenance. */
S.beforeAfter = (m) => {
  const key = (c) => c.host + "|" + c.playbook;
  const pairs = new Map();
  m.appChecks.forEach((c) => { if (!pairs.has(key(c))) pairs.set(key(c), { host: c.host, playbook: c.playbook }); pairs.get(key(c))[c.phase] = c; });
  const rank = { OK: 0, NA: 0, WARNING: 1, UNKNOWN: 2, ERROR: 3 };
  return table(["Host", "Application check", "Before", "After", "Change"], [...pairs.values()].map((p) => {
    const b = p.Before, a = p.After;
    const worse = b && a && rank[a.status] > rank[b.status];
    const note = (a && a.note) || (b && b.note) || "";
    return html`<tr id="ba-${p.host}-${p.playbook.replace(/\W/g, "-")}"><td class="host">${p.host}</td><td>${S.checkName(p.playbook)}<span class="r-sub mono">${p.playbook}</span></td>
      <td>${b ? S.tag(b.status in S.STATUS ? b.status : "UNKNOWN") : S.tag("NO_DATA")}</td><td>${a ? S.tag(a.status in S.STATUS ? a.status : "UNKNOWN") : S.tag("NO_DATA", "Not checked")}</td>
      <td><span class="ba-change ${worse ? "worse" : ""}">${!a ? "No After check recorded" : worse ? "Worse after maintenance" : b && a.status === b.status ? "Unchanged" : "Changed"}</span>${note ? html`<span class="r-sub">${note}</span>` : ""}</td></tr>`;
  }), "Each application check ran once before and once after the change. Maintenance is only accepted when every After check is OK.");
};

/* ------------------------------------------------------------ fallback */
R.generic = (c) => {
  const reg = window.SAKURA_FIXTURES.registry[c.file];
  const allowed = (k) => reg && (k in reg.fields || reg.patterns.some(([p]) => new RegExp("^(?:" + p + ")$").test(k)));
  let hidden = 0;
  const rows = measured(c).map((r) => {
    const m = op(r).metrics;
    const keys = Object.keys(m).filter((k) => (allowed(k) ? true : (hidden++, false))).sort();
    return html`<tr>${hostCell(c.file, r)}<td>${rowTag(r)}</td><td><dl class="kv">${keys.map((k) => html`<dt>${k}</dt><dd>${Array.isArray(m[k]) ? m[k].join(", ") : m[k]}</dd>`)}</dl></td></tr>`;
  });
  return html`${table(["Host", "Status", "Recorded values"], rows, "Shown with the generic layout: only fields registered for this check are displayed.")}${hidden ? html`<p class="hint">${S.plural(hidden, "unregistered field")} not shown.</p>` : ""}${naHosts(c)}${missing(c)}`;
};
})();
