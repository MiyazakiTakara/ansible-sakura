/* Visual summary: charts chosen by the data a report actually contains.
 *
 * Rules kept by every chart here:
 * - values come from registered report fields; nothing is estimated;
 * - categories that overlap are never stacked or summed (security and held
 *   update candidates are both subsets of all candidates);
 * - measurement state, execution state and finding severity stay apart;
 * - a missing measurement is a state of its own, never zero or OK;
 * - every chart has a data table and links back to the measurement. */
"use strict";
(() => {
const S = window.Sakura, html = S.html, V = S.viz;
S.scope = { hosts: null };   // null = all hosts
const inScope = (h) => !S.scope.hosts || !h || S.scope.hosts.has(h);
const pct = (v) => `${Number.isInteger(v) ? v : v.toFixed(1)}%`;
const link = (text, goto) => (goto ? html`<a href="#" data-goto="${goto}">${text}</a>` : text);

/* ------------------------------------------------------------ data readers */
const DIAG = "diagnostyka-rozszerzona.yml";
const diagRows = (m) => {
  const c = m.checks.get(DIAG); if (!c) return [];
  return c.rows.filter((r) => S.op(r) && S.op(r).status !== "NA").map((r) => {
    const x = S.op(r).metrics;
    const pick = (prefix) => Object.keys(x).filter((k) => k.startsWith(prefix)).sort().map((k) => ({ mount: k.slice(prefix.length), pct: x[k] }));
    const disks = pick("Disk percent "), inodes = pick("Inode percent ");
    const top = (arr) => arr.reduce((b, d) => (!b || d.pct > b.pct ? d : b), null);
    return { host: r.host, goto: S.anchor(DIAG, r.host), cpu: x["CPU busy percent"], mem: x["Memory used percent"],
      swapUsed: x["Swap used MiB"], swapTotal: x["Swap total MiB"],
      swapPct: x["Swap total MiB"] ? Math.round((x["Swap used MiB"] / x["Swap total MiB"]) * 1000) / 10 : null,
      disks, inodes, disk: top(disks), inode: top(inodes), uptime: x["Uptime seconds"] };
  });
};
const certItems = (m) => {
  const file = "certyfikaty-audyt.yml", c = m.checks.get(file); if (!c) return { items: [], failed: [] };
  const items = [], failed = [];
  c.rows.filter((r) => S.op(r) && S.op(r).status !== "NA").forEach((r) => {
    const x = S.op(r).metrics;
    Object.keys(x).filter((k) => !k.endsWith(" days remaining") && !k.startsWith("Service ")).forEach((k) => {
      const d = x[k + " days remaining"];
      (typeof d === "number" ? items : failed).push({ host: r.host, endpoint: k, days: d, text: x[k], goto: S.anchor(file, r.host) });
    });
  });
  return { items: items.sort((a, b) => a.days - b.days), failed };
};
const AUDIT = "aktualizacje-audyt-szczegolowy.yml";
const auditRows = (m) => {
  const c = m.checks.get(AUDIT); if (!c) return [];
  return c.rows.map((r) => ({ host: r.host, a: S.ev(r, "audit"), goto: S.anchor(AUDIT, r.host) })).filter((x) => x.a);
};
const statesFor = (m, hosts, files) => {
  const out = new Map();
  hosts.forEach((h) => out.set(h, {}));
  files.forEach((f) => hosts.forEach((h) => {
    const s = S.pairState(m, f, h);
    if (!s || s.key === "SKIPPED") return;
    const k = m.assessed ? s.key : "NOT_ASSESSED";
    out.get(h)[k] = (out.get(h)[k] || 0) + 1;
  }));
  return out;
};

/* ------------------------------------------------------------ chart helpers */
const barPoints = (series, cats, fmt) => series.flatMap((s, si) => s.data.map((d, di) => {
  const v = d && typeof d === "object" ? d.value : d;
  return v ? { s: si, d: di, text: `${cats[di]}${series.length > 1 ? ", " + s.name : ""}: ${fmt ? fmt(v) : v}`, goto: d && d.goto } : null;
}).filter(Boolean));
const fig = (title, sub, build, opts = {}) => V.figure({ title, sub, build, ...opts });
const rowsHeight = (n, min = 140) => Math.max(min, 48 + Math.min(n, CAP) * 30);
/* Ranking charts draw at most CAP rows so a large inventory stays readable.
 * Which rows are drawn is stated under the chart; the data table always lists
 * every row, so nothing is hidden. */
const CAP = 20;
const capNote = (shown, total, what, order) => (total > shown ? `Showing the ${shown} ${order} of ${total} ${what}. The data table lists all ${total}.` : "");

/* ============================================================ groups */
const findingsGroup = (m) => {
  if (!m.assessed || !m.findings.length) return null;
  const fs = () => m.findings.filter((f) => inScope(f.host) && (!S.scope.hosts || f.host));
  const figs = [];
  const areas = new Set(m.findings.map((f) => (f.check ? S.checkCat(f.check) : "")));
  const findingHosts = new Set(m.findings.map((f) => f.host).filter(Boolean));
  if (m.findings.length >= 3) figs.push(fig("How severe are the findings?", "Number of findings per severity level from the saved assessment.", (c) => {
    const items = S.LEVELS.map((l) => ({ name: S.LEVEL_LABEL[l], value: fs().filter((f) => f.severity === l).length, color: c.sev[l], level: l })).filter((i) => i.value);
    const total = items.reduce((n, i) => n + i.value, 0);
    return { empty: !total, option: V.pie(c, { items, donut: true, centre: [String(total), total === 1 ? "finding" : "findings"] }),
      summary: `Donut chart. ${items.map((i) => `${i.value} ${i.name.toLowerCase()}`).join(", ")}.`,
      table: { head: ["Severity", "Findings"], num: [1], rows: items.map((i) => [i.name, i.value]) },
      points: items.map((i, d) => ({ s: 0, d, text: `${i.name}: ${i.value}` })) };
  }));
  if (m.findings.length >= 3 && areas.size >= 2) figs.push(fig("Which areas do the findings come from?", "Each finding belongs to one check, and each check to one area.", (c) => {
    const by = new Map();
    fs().forEach((f) => { const k = f.check ? S.CATEGORY[S.checkCat(f.check)] : "Whole run or report"; by.set(k, (by.get(k) || 0) + 1); });
    let items = [...by.entries()].sort((a, b) => b[1] - a[1]).map(([name, value]) => ({ name, value }));
    if (items.length > 5) items = [...items.slice(0, 4), { name: "Other areas", value: items.slice(4).reduce((n, i) => n + i.value, 0) }];
    items.forEach((i, k) => { i.color = i.name === "Other areas" ? c.bar : c.cat[k]; });
    return { empty: !items.length, option: V.pie(c, { items }), summary: `Pie chart. ${items.map((i) => `${i.name} ${i.value}`).join(", ")}.`,
      table: { head: ["Area", "Findings"], num: [1], rows: items.map((i) => [i.name, i.value]) },
      points: items.map((i, d) => ({ s: 0, d, text: `${i.name}: ${i.value}` })) };
  }));
  if (findingHosts.size >= 2) figs.push(fig("Which hosts carry the findings?", "Findings per host by severity. Findings about the whole run have no host and are not counted here.", (c) => {
    const all = m.hosts.filter(inScope).filter((h) => m.findings.some((f) => f.host === h));
    const count = (h) => m.findings.filter((f) => f.host === h).length;
    /* over CAP hosts: the hosts with most findings first */
    const hosts = all.length > CAP ? all.slice().sort((a, b) => count(b) - count(a) || a.localeCompare(b)).slice(0, CAP) : all;
    const levels = S.LEVELS.filter((l) => m.findings.some((f) => f.severity === l && all.includes(f.host)));
    const per = (list) => levels.map((l) => ({ name: S.LEVEL_LABEL[l], color: c.sev[l], data: list.map((h) => m.findings.filter((f) => f.host === h && f.severity === l).length) }));
    const series = per(hosts), totals = hosts.map(count);
    if (series.length) series[series.length - 1].totals = totals;
    const allSeries = per(all);
    return { empty: !hosts.length, option: V.bars(c, { cats: hosts, series, horizontal: true, stacked: true }),
      summary: `Stacked bar chart of findings per host. ${hosts.map((h, i) => `${h} ${totals[i]}`).join(", ")}.`,
      cap: capNote(hosts.length, all.length, "hosts with findings", "with the most findings"),
      table: { head: ["Host", ...levels.map((l) => S.LEVEL_LABEL[l]), "Total"], num: [...levels.map((_, i) => i + 1), levels.length + 1], rows: all.map((h, i) => [h, ...allSeries.map((s) => s.data[i]), count(h)]) },
      points: barPoints(series, hosts) };
  }, { height: rowsHeight(findingHosts.size) }));
  return figs.length ? { id: "findings", title: "Findings", figs } : null;
};

const resultsGroup = (m) => {
  if (!m.checks.size) return null;
  const files = [...m.checks.keys()].filter((f) => m.checks.get(f).rows.length);
  const figs = [];
  const stateSeries = (c, cats, getCounts) => {
    const keys = S.STATE_ORDER.filter(([k]) => cats.some((x) => getCounts(x)[k]));
    /* a failed or unreachable host is an execution state: dark neutral, not the measurement Error red */
    const color = { OK: c.status.OK, WARNING: c.status.WARNING, ERROR: c.status.ERROR, FAILED: c.status.NOT_RUN, UNKNOWN: c.status.UNKNOWN,
      NOT_RECORDED: c.status.NOT_RECORDED, NA: c.status.NA, NOT_RUN: c.status.NOT_RUN, NOT_ASSESSED: c.status.NOT_RECORDED };
    const series = keys.map(([k, label]) => ({ name: label, color: color[k], data: cats.map((x) => getCounts(x)[k] || 0) }));
    const totals = cats.map((x) => Object.values(getCounts(x)).reduce((a, b) => a + b, 0));
    if (series.length) series[series.length - 1].totals = totals;
    return { series, keys, totals };
  };
  const distinct = new Set(); files.forEach((f) => m.hosts.forEach((h) => { const s = S.pairState(m, f, h); if (s && s.key !== "SKIPPED") distinct.add(s.key); }));
  if (distinct.size < 2) return null;
  if (m.hosts.length >= 2) figs.push(fig("What did each host return?", "Measurement state of every planned host and check pair. Pairs skipped by the profile are not included; see Coverage.", (c) => {
    const hosts = m.hosts.filter(inScope);
    const st = statesFor(m, hosts, files);
    const shown = hosts.filter((h) => Object.keys(st.get(h)).length);
    const { series, keys, totals } = stateSeries(c, shown, (h) => st.get(h));
    return { empty: !shown.length, option: V.bars(c, { cats: shown, series, horizontal: true, stacked: true }),
      summary: `Stacked bar chart of measurement states per host. ${shown.map((h, i) => `${h}: ${keys.map(([k, l]) => st.get(h)[k] ? `${st.get(h)[k]} ${l}` : "").filter(Boolean).join(", ")}`).join(". ")}.`,
      table: { head: ["Host", ...keys.map(([, l]) => l), "Pairs"], num: [...keys.map((_, i) => i + 1), keys.length + 1], rows: shown.map((h, i) => [h, ...keys.map(([k]) => st.get(h)[k] || 0), totals[i]]) },
      points: barPoints(series, shown) };
  }, { height: rowsHeight(m.hosts.length) }));
  if (files.length >= 2) {
    figs.push(fig("What did each check return?", "The same pairs counted per check, so a check failing everywhere stands out from a single bad host.", (c) => {
      const hosts = m.hosts.filter(inScope);
      const per = new Map(files.map((f) => { const o = {}; hosts.forEach((h) => { const s = S.pairState(m, f, h); if (s && s.key !== "SKIPPED") { const k = m.assessed ? s.key : "NOT_ASSESSED"; o[k] = (o[k] || 0) + 1; } }); return [f, o]; }));
      const shown = files.filter((f) => Object.keys(per.get(f)).length);
      const names = shown.map(S.checkName);
      const { series, keys, totals } = stateSeries(c, shown, (f) => per.get(f));
      series.forEach((s) => { s.data = s.data.map((v, i) => ({ value: v, goto: "check-" + shown[i].replace(/\W/g, "-") })); });
      return { empty: !shown.length, option: V.bars(c, { cats: names, series, horizontal: true, stacked: true }),
        summary: `Stacked bar chart of measurement states per check, ${shown.length} checks.`,
        table: { head: ["Check", ...keys.map(([, l]) => l), "Hosts"], num: [...keys.map((_, i) => i + 1), keys.length + 1], rows: shown.map((f, i) => [link(S.checkName(f), "check-" + f.replace(/\W/g, "-")), ...keys.map(([k]) => per.get(f)[k] || 0), totals[i]]) },
        points: barPoints(series, names) };
    }, { height: rowsHeight(files.length), wide: files.length > 8 }));
  }
  return figs.length ? { id: "results", title: "Measurement results", figs } : null;
};

const resourcesGroup = (m, th) => {
  const rows = diagRows(m);
  const legacy = m.checks.get("diagnostyka.yml");
  const figs = [];
  const t = th || null;
  if (rows.length) {
    const scoped = () => rows.filter((r) => inScope(r.host));
    figs.push(fig("How loaded is each host?", "Recorded utilisation, darker is higher. Highest disk and inode values are the fullest mount on the host.", (c) => {
      const cols = ["CPU busy", "Memory", "Swap", "Highest disk", "Highest inode"];
      const rs = scoped();
      const cells = [];
      rs.forEach((r, y) => [r.cpu, r.mem, r.swapPct, r.disk && r.disk.pct, r.inode && r.inode.pct].forEach((v, x) => cells.push({ x, y, v: typeof v === "number" ? v : null, goto: r.goto,
        note: x === 3 && r.disk ? `Mount ${r.disk.mount}` : x === 4 && r.inode ? `Mount ${r.inode.mount}` : x === 2 ? `${r.swapUsed} of ${r.swapTotal} MiB` : x === 0 ? "Single reading, not assessed" : "" })));
      return { empty: !rs.length, option: V.heatmap(c, { xCats: cols, yCats: rs.map((r) => r.host), cells, fmt: pct }),
        summary: `Heatmap of utilisation for ${rs.length} hosts.`,
        table: { head: ["Host", ...cols], num: [1, 2, 3, 4, 5], rows: rs.map((r) => [link(r.host, r.goto), pct(r.cpu), pct(r.mem), r.swapPct === null ? "No swap" : pct(r.swapPct), r.disk ? `${pct(r.disk.pct)} ${r.disk.mount}` : "No data", r.inode ? `${pct(r.inode.pct)} ${r.inode.mount}` : "No data"]) },
        points: cells.map((x, d) => ({ s: 0, d, text: `${rs[x.y].host}, ${cols[x.x]}: ${x.v === null ? "no data" : pct(x.v)}`, goto: x.goto })) };
    }, { height: rowsHeight(rows.length, 180) }));
    figs.push(fig("Is memory use within the rule thresholds?", t ? `Bands mark the rule thresholds, ${t.memory[0]}% and ${t.memory[1]}%.` : "No thresholds: this report has no assessment.", (c) => {
      const rs = scoped().slice().sort((a, b) => b.mem - a.mem), shown = rs.slice(0, CAP);
      return { empty: !rs.length, option: V.bullet(c, { rows: shown.map((r) => ({ name: r.host, value: r.mem, goto: r.goto })), bands: t && t.memory }),
        summary: `Bullet chart of memory used per host. ${shown.map((r) => `${r.host} ${pct(r.mem)}`).join(", ")}.`,
        cap: capNote(shown.length, rs.length, "hosts", "highest"),
        table: { head: ["Host", "Memory used", "Against thresholds"], num: [1], rows: rs.map((r) => [link(r.host, r.goto), pct(r.mem), !t ? "Not assessed" : r.mem >= t.memory[1] ? "Above high threshold" : r.mem >= t.memory[0] ? "Above warning threshold" : "Below thresholds"]) },
        points: shown.map((r, d) => ({ s: t ? 1 : 0, d, text: `${r.host}: ${pct(r.mem)}`, goto: r.goto })) };
    }, { height: rowsHeight(rows.length) }));
    figs.push(fig("Which filesystems are filling up?", t ? `Recorded mounts, fullest first. Bands mark ${t.disk[0]}% and ${t.disk[1]}%.` : "Recorded mounts, fullest first.", (c) => {
      const ds = scoped().flatMap((r) => r.disks.map((d) => ({ name: `${r.host} ${d.mount}`, value: d.pct, goto: r.goto }))).sort((a, b) => b.value - a.value);
      const shown = ds.slice(0, CAP);
      return { empty: !ds.length, option: V.bullet(c, { rows: shown, bands: t && t.disk }),
        summary: `Bullet chart of disk usage for ${shown.length} of ${ds.length} mounts, fullest first.`,
        cap: capNote(shown.length, ds.length, "mounts", "fullest"),
        table: { head: ["Host and mount", "Used"], num: [1], rows: ds.map((d) => [link(d.name, d.goto), pct(d.value)]) },
        points: shown.map((d, i) => ({ s: t ? 1 : 0, d: i, text: `${d.name}: ${pct(d.value)}`, goto: d.goto })) };
    }, { height: rowsHeight(rows.reduce((n, r) => n + r.disks.length, 0)) }));
    figs.push(fig("Which hosts stand out on memory and disk?", "Each point is a host: memory used against its fullest mount. Points beyond the dashed lines crossed a rule threshold.", (c) => {
      const rs = scoped().filter((r) => r.disk);
      const out = (r) => !!t && (r.mem >= t.memory[0] || r.disk.pct >= t.disk[0]);
      return { empty: !rs.length, option: V.scatter(c, { points: rs.map((r) => ({ name: r.host, x: r.mem, y: r.disk.pct, goto: r.goto, note: `Fullest mount ${r.disk.mount}`, flag: out(r) })),
          xName: "Memory used", yName: "Fullest disk", xRefs: t ? [{ value: t.memory[0], label: `${t.memory[0]}%` }] : [], yRefs: t ? [{ value: t.disk[0], label: `${t.disk[0]}%` }] : [] }),
        summary: `Scatter plot of memory against fullest disk for ${rs.length} hosts.`,
        cap: rs.length > 12 ? "With many hosts only the points beyond a threshold are named. Hover, use the arrow keys or open the data table for the others." : "",
        table: { head: ["Host", "Memory used", "Fullest disk", "Mount"], num: [1, 2], rows: rs.map((r) => [link(r.host, r.goto), pct(r.mem), pct(r.disk.pct), r.disk.mount]) },
        points: rs.map((r, d) => ({ s: 0, d, text: `${r.host}: memory ${pct(r.mem)}, disk ${pct(r.disk.pct)} on ${r.disk.mount}`, goto: r.goto })) };
    }, { height: 280 }));
    figs.push(fig("How full are the filesystems overall?", "Distribution of all recorded mounts in 5% bins; empty ranges are gaps.", (c) => {
      const vals = scoped().flatMap((r) => r.disks.map((d) => ({ name: `${r.host} ${d.mount}`, value: d.pct })));
      const bins = Array.from({ length: 20 }, (_, i) => ({ a: i * 5, items: vals.filter((v) => Math.min(19, Math.floor(v.value / 5)) === i) })).filter((x) => x.items.length);
      return { empty: !vals.length, option: V.histogram(c, { values: vals, refs: t ? [{ value: t.disk[0], label: `${t.disk[0]}%` }, { value: t.disk[1], label: `${t.disk[1]}%` }] : [], what: "mounts" }),
        summary: `Histogram of ${vals.length} mounts by usage in 5% bins.`,
        table: { head: ["Usage", "Mounts", "Which"], num: [1], rows: bins.map((x) => [`${x.a}–${x.a + 5}%`, x.items.length, x.items.map((v) => v.name).join(", ")]) },
        points: bins.map((x, i) => ({ s: 0, d: i, text: `${x.a} to ${x.a + 5}%: ${x.items.length}, ${x.items.map((v) => v.name).join(", ")}` })) };
    }, { height: 240 }));
    figs.push(fig("How busy was the CPU during the check?", "One reading per host at the time of the check. The rules do not assess a single CPU reading.", (c) => {
      const rs = scoped();
      const shown = rs.length > CAP ? rs.slice().sort((a, b) => b.cpu - a.cpu).slice(0, CAP) : rs;
      const series = [{ name: "CPU busy", color: c.bar, data: shown.map((r) => ({ value: r.cpu, goto: r.goto })) }];
      return { empty: !rs.length, option: V.bars(c, { cats: shown.map((r) => r.host), series, unit: "%", max: 100, horizontal: true }),
        summary: `Bar chart of CPU busy per host. ${shown.map((r) => `${r.host} ${pct(r.cpu)}`).join(", ")}.`,
        cap: capNote(shown.length, rs.length, "hosts", "busiest"),
        table: { head: ["Host", "CPU busy"], num: [1], rows: rs.map((r) => [link(r.host, r.goto), pct(r.cpu)]) },
        points: barPoints(series, shown.map((r) => r.host), pct) };
    }, { height: rowsHeight(m.hosts.length) }));
    figs.push(fig("How long since each host restarted?", "Uptime in days at the time of the check.", (c) => {
      const rs = scoped().slice().sort((a, b) => b.uptime - a.uptime), shown = rs.slice(0, CAP);
      const days = (s) => Math.round((s / 86400) * 10) / 10;
      const series = [{ name: "Uptime", color: c.bar, data: shown.map((r) => ({ value: days(r.uptime), goto: r.goto })) }];
      return { empty: !rs.length, option: V.bars(c, { cats: shown.map((r) => r.host), series, horizontal: true, fmt: (v) => `${v} d` }),
        summary: `Bar chart of uptime per host.`,
        cap: capNote(shown.length, rs.length, "hosts", "longest running"),
        table: { head: ["Host", "Uptime"], num: [1], rows: rs.map((r) => [link(r.host, r.goto), S.days(r.uptime)]) },
        points: barPoints(series, shown.map((r) => r.host), (v) => `${v} days`) };
    }, { height: rowsHeight(rows.length) }));
  } else if (legacy && legacy.rows.some((r) => S.ev(r, "health"))) {
    figs.push(fig("How full is the root filesystem?", t ? `Bands mark the rule thresholds, ${t.disk[0]}% and ${t.disk[1]}%.` : "No thresholds: this report has no assessment.", (c) => {
      const rs = legacy.rows.filter((r) => S.ev(r, "health") && inScope(r.host)).map((r) => ({ name: r.host, value: S.ev(r, "health").root, goto: S.anchor("diagnostyka.yml", r.host) })).sort((a, b) => b.value - a.value);
      return { empty: !rs.length, option: V.bullet(c, { rows: rs, bands: t && t.disk }), summary: `Bullet chart of root filesystem usage for ${rs.length} hosts.`,
        table: { head: ["Host", "Root filesystem"], num: [1], rows: rs.map((r) => [link(r.name, r.goto), pct(r.value)]) },
        points: rs.map((r, d) => ({ s: t ? 1 : 0, d, text: `${r.name}: ${pct(r.value)}`, goto: r.goto })) };
    }, { height: rowsHeight(legacy.rows.length) }));
  }
  return figs.length ? { id: "resources", title: "System resources", figs } : null;
};

const securityGroup = (m, th) => {
  const figs = [];
  const { items, failed } = certItems(m);
  const t = th ? th.tls : null;
  if (items.length || failed.length) {
    figs.push(fig("How long until each certificate expires?", t ? `Days left on every verified endpoint. Dashed lines are the rule thresholds, ${t[0]} and ${t[1]} days; left of zero is expired.` : "Days left on every verified endpoint.", (c) => {
      const every = items.filter((i) => inScope(i.host));
      const its = every.length > CAP ? every.slice().sort((a, b) => a.days - b.days).slice(0, CAP) : every;
      const lo = Math.min(-10, ...its.map((i) => i.days));
      const series = [{ name: "Days remaining", color: c.bar, data: its.map((i) => ({ value: i.days, goto: i.goto, note: i.host,
        color: i.days < 0 ? c.status.ERROR : t && i.days <= t[1] ? c.status.ERROR : t && i.days <= t[0] ? c.status.WARNING : c.bar })) }];
      const opt = V.bars(c, { cats: its.map((i) => i.endpoint), series, horizontal: true, min: lo, refs: [...(t ? [{ value: t[1], label: `${t[1]} d` }, { value: t[0], label: `${t[0]} d` }] : [])],
        fmt: (v) => (v < 0 ? `Expired ${-v} d ago` : `${v} d`) });
      opt.series[0].markArea = { silent: true, itemStyle: { color: c.band[2] }, label: { show: false }, data: [[{ xAxis: lo }, { xAxis: 0 }]] };
      return { empty: !its.length, option: opt,
        summary: `Bar chart of days until certificate expiry. ${its.map((i) => `${i.endpoint} on ${i.host}: ${i.days < 0 ? "expired " + -i.days + " days ago" : i.days + " days"}`).join(", ")}.${failed.length ? ` ${failed.length} endpoints could not be verified and have no expiry date.` : ""}`,
        cap: capNote(its.length, every.length, "endpoints", "closest to expiry"),
        table: { head: ["Endpoint", "Host", "Days remaining", "Result"], num: [2], rows: [...every.map((i) => [i.endpoint, link(i.host, i.goto), i.days < 0 ? `Expired ${-i.days} d ago` : i.days, i.text]), ...failed.filter((f) => inScope(f.host)).map((f) => [f.endpoint, link(f.host, f.goto), "Not available", f.text])] },
        points: its.map((i, d) => ({ s: 0, d, text: `${i.endpoint} on ${i.host}: ${i.days < 0 ? "expired " + -i.days + " days ago" : i.days + " days"}`, goto: i.goto })) };
    }, { height: rowsHeight(items.length), note: failed.length ? `Not plotted: ${failed.map((f) => `${f.endpoint} on ${f.host} (${f.text.toLowerCase()})`).join("; ")}. A failed probe has no expiry date, so it is listed, not drawn as zero.` : null }));
  }
  const ports = m.checks.get("porty-audyt.yml");
  if (ports && ports.rows.some((r) => S.op(r) && S.op(r).metrics.Listeners)) {
    figs.push(fig("Where do the hosts listen?", "Listening sockets by bind address. The rules do not judge which ports are expected.", (c) => {
      const rs = ports.rows.filter((r) => S.op(r) && S.op(r).metrics.Listeners && inScope(r.host)).map((r) => {
        const ls = S.op(r).metrics.Listeners.map((l) => l.split(" ")[1] || "");
        const local = ls.filter((e) => /^(127\.|\[::1\]|localhost)/.test(e)).length;
        return { host: r.host, local, all: ls.length - local, goto: S.anchor("porty-audyt.yml", r.host) };
      });
      const series = [{ name: "All interfaces", color: c.cat[0], data: rs.map((r) => ({ value: r.all, goto: r.goto })) }, { name: "Local only", color: c.cat[2], data: rs.map((r) => ({ value: r.local, goto: r.goto })) }];
      series[1].totals = rs.map((r) => r.all + r.local);
      return { empty: !rs.length, option: V.bars(c, { cats: rs.map((r) => r.host), series, horizontal: true, stacked: true }),
        summary: `Stacked bar chart of listening sockets per host.`,
        table: { head: ["Host", "All interfaces", "Local only", "Total"], num: [1, 2, 3], rows: rs.map((r) => [link(r.host, r.goto), r.all, r.local, r.all + r.local]) },
        points: barPoints(series, rs.map((r) => r.host)) };
    }, { height: rowsHeight(ports.rows.length) }));
  }
  /* Execution events recorded by the callback: failure and unreachable. */
  const evs = new Map();
  m.runs.forEach((run) => run.events.forEach((e) => { if ((e.type === "failure" || e.type === "unreachable") && e.host) { const o = evs.get(e.host) || { failure: 0, unreachable: 0 }; o[e.type]++; evs.set(e.host, o); } }));
  if (evs.size) {
    figs.push(fig("Which hosts failed during execution?", "Execution events recorded by Ansible, counted per run. These are execution problems, not measurement results.", (c) => {
      const hs = [...evs.keys()].filter(inScope).sort();
      const series = [{ name: "Unreachable", color: c.status.NOT_RUN, data: hs.map((h) => evs.get(h).unreachable) }, { name: "Task failure", color: c.status.UNKNOWN, data: hs.map((h) => evs.get(h).failure) }].filter((s) => s.data.some(Boolean));
      if (series.length) series[series.length - 1].totals = hs.map((h) => evs.get(h).unreachable + evs.get(h).failure);
      return { empty: !hs.length, option: V.bars(c, { forceLegend: true, cats: hs, series, horizontal: true, stacked: true }),
        summary: `Stacked bar chart of execution events. ${hs.map((h) => `${h}: ${evs.get(h).unreachable} unreachable, ${evs.get(h).failure} failures`).join("; ")}.`,
        table: { head: ["Host", "Unreachable", "Task failure"], num: [1, 2], rows: hs.map((h) => [h, evs.get(h).unreachable, evs.get(h).failure]) },
        points: barPoints(series, hs) };
    }, { height: rowsHeight(evs.size, 120) }));
  }
  return figs.length ? { id: "security", title: "Security and exposure", figs } : null;
};

const updatesGroup = (m) => {
  const rows = auditRows(m);
  if (!rows.length) return null;
  const figs = [];
  const scoped = () => rows.filter((r) => inScope(r.host));
  figs.push(fig("How many updates wait on each host?", "Candidates split into Ubuntu security and other. Held packages are a separate count: a held package can be either kind, so it is not stacked.", (c) => {
    const rs = scoped();
    const series = [{ name: "Ubuntu security", color: c.cat[0], data: rs.map((r) => ({ value: r.a.ubuntu_security, goto: r.goto })) },
      { name: "Other candidates", color: c.cat[2], data: rs.map((r) => ({ value: r.a.kandydaci - r.a.ubuntu_security, goto: r.goto })) }];
    series[1].totals = rs.map((r) => r.a.kandydaci);
    return { option: V.bars(c, { cats: rs.map((r) => r.host), series, horizontal: true, stacked: true }),
      summary: `Stacked bar chart of update candidates per host. ${rs.map((r) => `${r.host}: ${r.a.kandydaci} candidates, ${r.a.ubuntu_security} security`).join("; ")}.`,
      table: { head: ["Host", "Ubuntu security", "Other", "All candidates"], num: [1, 2, 3], rows: rs.map((r) => [link(r.host, r.goto), r.a.ubuntu_security, r.a.kandydaci - r.a.ubuntu_security, r.a.kandydaci]) },
      points: barPoints(series, rs.map((r) => r.host)) };
  }, { height: rowsHeight(rows.length) }));
  figs.push(fig("Does the simulated upgrade cover every candidate?", "Candidates against packages the APT simulation would upgrade. A gap means packages the simulation keeps back.", (c) => {
    const rs = scoped();
    return { option: V.dumbbell(c, { rows: rs.map((r) => ({ name: r.host, a: r.a.kandydaci, b: r.a.symulacja_upgrade, goto: r.goto, note: `${r.a.symulacja_nieaktualizowane} not upgraded in the simulation` })), aName: "Candidates", bName: "Simulated upgrade" }),
      summary: `Dumbbell chart, candidates and simulated upgrades per host.`,
      table: { head: ["Host", "Candidates", "Simulated upgrade", "Not upgraded"], num: [1, 2, 3], rows: rs.map((r) => [link(r.host, r.goto), r.a.kandydaci, r.a.symulacja_upgrade, r.a.symulacja_nieaktualizowane]) },
      points: rs.map((r, d) => ({ s: 1, d, text: `${r.host}: ${r.a.kandydaci} candidates, ${r.a.symulacja_upgrade} in the simulated upgrade`, goto: r.goto })) };
  }, { height: rowsHeight(rows.length) }));
  if (rows.some((r) => typeof r.a.held_candidates === "number")) {
    figs.push(fig("Are any candidates held?", "Held candidates per host. Holds are reported, never removed automatically.", (c) => {
      const rs = scoped().filter((r) => typeof r.a.held_candidates === "number");
      const series = [{ name: "Held candidates", color: c.cat[3], data: rs.map((r) => ({ value: r.a.held_candidates, goto: r.goto })) }];
      return { option: V.bars(c, { cats: rs.map((r) => r.host), series, horizontal: true }),
        summary: `Bar chart of held candidates. ${rs.map((r) => `${r.host} ${r.a.held_candidates}`).join(", ")}.`,
        table: { head: ["Host", "Held candidates"], num: [1], rows: rs.map((r) => [link(r.host, r.goto), r.a.held_candidates]) },
        points: barPoints(series, rs.map((r) => r.host)) };
    }, { height: rowsHeight(rows.length, 120) }));
  }
  return { id: "updates", title: "Updates", figs, tiles: () => {
    const rs = scoped();
    const reboot = rs.filter((r) => r.a.restart === true);
    return [["Reboot required", `${reboot.length} of ${rs.length}`, reboot.length ? reboot.map((r) => r.host).join(", ") : "No host"],
      ["Hosts with security candidates", `${rs.filter((r) => r.a.ubuntu_security > 0).length} of ${rs.length}`, "Ubuntu security pocket"],
      ["Hosts with held candidates", `${rs.filter((r) => r.a.held_candidates > 0).length} of ${rs.length}`, rs.some((r) => typeof r.a.held_candidates !== "number") ? "Not recorded on every host" : "Package holds"]];
  } };
};

const MAINT = ["aktualizacje-pakiety.yml", "aktualizacje-instalacja.yml", "aktualizacje-security-kontrolowane.yml", "restart-kontrolowany.yml"];
const maintenanceGroup = (m) => {
  const figs = [];
  const RANK = ["OK", "Warning", "Unknown", "Error"];
  const word = (st) => ({ OK: "OK", WARNING: "Warning", UNKNOWN: "Unknown", ERROR: "Error", NA: "OK" }[st] || "Unknown");
  if (m.appChecks.length) {
    const pairs = new Map();
    m.appChecks.forEach((c) => { const k = c.host + "|" + c.playbook; if (!pairs.has(k)) pairs.set(k, { host: c.host, playbook: c.playbook }); pairs.get(k)[c.phase] = c; });
    const ps = () => [...pairs.values()].filter((p) => inScope(p.host));
    figs.push(fig("Did application checks change after maintenance?", "Status of each application check before and after the change, ordered from OK to Error.", (c) => {
      const rows = ps().map((p) => ({ name: `${S.checkName(p.playbook)}, ${p.host}`, a: p.Before ? word(p.Before.status) : null, b: p.After ? word(p.After.status) : null,
        goto: `ba-${p.host}-${p.playbook.replace(/\W/g, "-")}`, note: (p.After && p.After.note) || (p.Before && p.Before.note) || "" }));
      return { option: V.dumbbell(c, { rows, aName: "Before", bName: "After", xType: "category", xCats: RANK, fmt: (v) => v }),
        summary: `Dumbbell chart of application check status before and after maintenance. ${rows.map((r) => `${r.name}: ${r.a || "not recorded"} to ${r.b || "not recorded"}`).join("; ")}.`,
        table: { head: ["Application check", "Before", "After", "Note"], rows: rows.map((r) => [link(r.name, r.goto), r.a || "Not recorded", r.b || "Not recorded", r.note]) },
        points: rows.map((r, d) => ({ s: 2, d, text: `${r.name}: before ${r.a || "not recorded"}, after ${r.b || "not recorded"}`, goto: r.goto })) };
    }, { height: rowsHeight(pairs.size) }));
    /* Numeric values measured in both phases on the same scale: heartbeat ages. */
    const num = [];
    pairs.forEach((p) => { if (!p.Before || !p.After) return; Object.keys(p.After.metrics || {}).filter((k) => / heartbeat age seconds$/.test(k)).forEach((k) => {
      const b = p.Before.metrics[k], a = p.After.metrics[k];
      if (typeof b === "number" && typeof a === "number") num.push({ host: p.host, name: `${k.replace(" age seconds", "")}, ${S.checkName(p.playbook)}, ${p.host}`, a: b, b: a, limit: p.After.metrics[k.replace("age seconds", "maximum age seconds")], goto: `ba-${p.host}-${p.playbook.replace(/\W/g, "-")}` });
    }); });
    if (num.length) figs.push(fig("Did heartbeat age change across the maintenance?", "Heartbeat age measured before and after. The dashed line is the configured limit when all checks share one; otherwise see the table.", (c) => {
      const rows = num.filter((n) => inScope(n.host));
      const top = Math.max(...rows.map((r) => Math.max(r.a, r.b, r.limit || 0)));
      const step = top <= 1800 ? 300 : top <= 7200 ? 1800 : 3600;
      const limits = [...new Set(rows.map((r) => r.limit).filter(Boolean))];
      return { option: V.dumbbell(c, { rows, aName: "Before", bName: "After", fmt: S.age, interval: step, max: Math.ceil((top * 1.05) / step) * step,
          refs: limits.length === 1 ? [{ value: limits[0], label: `Limit ${S.age(limits[0])}` }] : [] }),
        summary: `Dumbbell chart of heartbeat age before and after. ${rows.map((r) => `${r.name}: ${S.age(r.a)} to ${S.age(r.b)}`).join("; ")}.`,
        table: { head: ["Heartbeat", "Before", "After", "Limit"], rows: rows.map((r) => [link(r.name, r.goto), S.age(r.a), S.age(r.b), r.limit ? S.age(r.limit) : "Not recorded"]) },
        points: rows.map((r, d) => ({ s: 2, d, text: `${r.name}: ${S.age(r.a)} before, ${S.age(r.b)} after`, goto: r.goto })) };
    }, { height: rowsHeight(num.length, 120) }));
  }
  const rows = [];
  MAINT.forEach((f) => { const c = m.checks.get(f); if (c) c.rows.forEach((r) => { const d = S.ev(r, "package_delta"), mt = S.ev(r, "maintenance"); if (d || mt) rows.push({ host: r.host, d, mt, goto: S.anchor(f, r.host) }); }); });
  /* one host: the tile and the package table say it; a chart compares hosts */
  if (new Set(rows.filter((r) => r.d).map((r) => r.host)).size >= 2) {
    figs.push(fig("Did package changes match the plan?", "Packages changed per host, compared with the plan recorded before the change.", (c) => {
      const rs = rows.filter((r) => r.d && inScope(r.host)).map((r) => {
        const planned = new Map((r.d.planned || []).map((p) => [p.name, p]));
        const asPlanned = r.d.actual.filter((p) => planned.get(p.name) && planned.get(p.name).new === p.new).length;
        return { ...r, asPlanned, other: r.d.actual.length - asPlanned, noPlan: !r.d.planned };
      });
      const series = [{ name: "As planned", color: c.status.OK, data: rs.map((r) => ({ value: r.asPlanned, goto: r.goto })) }, { name: "Not in plan", color: c.status.ERROR, data: rs.map((r) => ({ value: r.other, goto: r.goto })) }];
      series[1].totals = rs.map((r) => r.asPlanned + r.other);
      return { option: V.bars(c, { cats: rs.map((r) => r.host), series, horizontal: true, stacked: true }),
        summary: `Stacked bar chart of package changes against the plan. ${rs.map((r) => `${r.host}: ${r.asPlanned} as planned, ${r.other} not in plan`).join("; ")}.`,
        table: { head: ["Host", "As planned", "Not in plan", "Changed"], num: [1, 2, 3], rows: rs.map((r) => [link(r.host, r.goto), r.noPlan ? "No plan recorded" : r.asPlanned, r.noPlan ? "No plan recorded" : r.other, r.d.actual.length]) },
        points: barPoints(series, rs.map((r) => r.host)) };
    }, { height: rowsHeight(rows.length, 120) }));
  }
  const fu = rows.filter((r) => r.mt && Array.isArray(r.mt.failed_before) && Array.isArray(r.mt.failed_after));
  const fuCount = () => fu.filter((r) => inScope(r.host)).reduce((n, r) => [n[0] + r.mt.failed_before.length, n[1] + r.mt.failed_after.length], [0, 0]);
  /* all zero is a sentence (a tile), not a chart of empty marks */
  if (fu.some((r) => r.mt.failed_before.length || r.mt.failed_after.length)) {
    figs.push(fig("Did failed units change?", "Failed systemd units recorded before and after the change.", (c) => {
      const rs = fu.filter((r) => inScope(r.host));
      const mx = Math.max(2, ...rs.map((r) => Math.max(r.mt.failed_before.length, r.mt.failed_after.length)));
      return { option: V.dumbbell(c, { rows: rs.map((r) => ({ name: r.host, a: r.mt.failed_before.length, b: r.mt.failed_after.length, goto: r.goto })), aName: "Before", bName: "After", max: mx }),
        summary: `Dumbbell chart of failed units before and after. ${rs.map((r) => `${r.host}: ${r.mt.failed_before.length} to ${r.mt.failed_after.length}`).join("; ")}.`,
        table: { head: ["Host", "Before", "After", "Units after"], num: [1, 2], rows: rs.map((r) => [link(r.host, r.goto), r.mt.failed_before.length, r.mt.failed_after.length, r.mt.failed_after.join(", ") || "None"]) },
        points: rs.map((r, d) => ({ s: 2, d, text: `${r.host}: ${r.mt.failed_before.length} before, ${r.mt.failed_after.length} after`, goto: r.goto })) };
    }, { height: rowsHeight(fu.length, 120) }));
  }
  if (!figs.length && !rows.some((r) => r.mt)) return null;
  return { id: "maintenance", title: "Maintenance", figs, tiles: () => rows.filter((r) => r.mt && inScope(r.host)).length ? [
    ["Reboot required", `${rows.filter((r) => r.mt && r.mt.reboot_required && inScope(r.host)).length} of ${rows.filter((r) => r.mt && inScope(r.host)).length}`, "Never performed automatically"],
    ["Packages changed", String(rows.filter((r) => r.d && inScope(r.host)).reduce((n, r) => n + r.d.actual.length, 0)), "From the recorded package delta"],
    ...(fu.length ? [["Failed units", `${fuCount()[0]} before, ${fuCount()[1]} after`, "Recorded by the maintenance run"]] : [])] : [] };
};

const BACKUP = "backup-weryfikacja.yml";
const STATE_OF = { OK: "OK", Readable: "OK", "Archive verified": "OK", Mismatch: "ERROR", "Checksum mismatch": "ERROR", "Not checked": "NA", "Not performed": "NA" };
const backupGroup = (m) => {
  const c0 = m.checks.get(BACKUP); if (!c0) return null;
  const rs0 = c0.rows.filter((r) => S.op(r) && S.op(r).status !== "NA");
  if (!rs0.length) return null;
  const figs = [];
  const scoped = () => rs0.filter((r) => inScope(r.host)).map((r) => ({ host: r.host, x: S.op(r).metrics, goto: S.anchor(BACKUP, r.host) }));
  figs.push(fig("Did each archive pass verification?", "Recorded result of each verification step. A checksum and structure check do not prove that a restore works.", (c) => {
    const rs = scoped(), cols = ["SHA256 verification", "Archive structure", "Restore test"];
    const cells = [];
    rs.forEach((r, y) => cols.forEach((k, x) => { const v = r.x[k]; const st = STATE_OF[v]; cells.push({ x, y, v: 1, text: v || "Not recorded", goto: r.goto, color: c.tag[st === "OK" || st === "ERROR" ? st : "NA"][0] }); }));
    const opt = V.heatmap(c, { xCats: cols, yCats: rs.map((r) => r.host), cells, labelFmt: (d) => d.text });
    opt.series[0].label.color = c.ink;
    opt.series[0].label.formatter = (p) => p.data.text;
    opt.series[0].data.forEach((d, i) => { const st = STATE_OF[cells[i].text]; d.label = { color: c.tag[st === "OK" || st === "ERROR" ? st : "NA"][1], fontWeight: 600 }; });
    return { option: opt, summary: `Grid of verification results. ${rs.map((r) => `${r.host}: ${cols.map((k) => `${k} ${r.x[k]}`).join(", ")}`).join("; ")}.`,
      table: { head: ["Host", ...cols], rows: rs.map((r) => [link(r.host, r.goto), ...cols.map((k) => r.x[k] || "Not recorded")]) },
      points: cells.map((x, d) => ({ s: 0, d, text: `${rs[x.y].host}, ${cols[x.x]}: ${x.text}`, goto: x.goto })) };
  }, { height: rowsHeight(rs0.length, 140) }));
  figs.push(fig("How large is each archive?", "Archive size as recorded. A size far from the usual value is worth checking even when other steps pass.", (c) => {
    const rs = scoped();
    const series = [{ name: "Archive size", color: c.bar, data: rs.map((r) => ({ value: r.x["Archive bytes"], goto: r.goto })) }];
    return { option: V.bars(c, { cats: rs.map((r) => r.host), series, horizontal: true, fmt: S.bytes, axisFmt: S.bytes }),
      summary: `Bar chart of archive size. ${rs.map((r) => `${r.host} ${S.bytes(r.x["Archive bytes"])}`).join(", ")}.`,
      table: { head: ["Host", "Archive", "Size"], num: [2], rows: rs.map((r) => [link(r.host, r.goto), r.x.Archive, S.bytes(r.x["Archive bytes"])]) },
      points: barPoints(series, rs.map((r) => r.host), S.bytes) };
  }, { height: rowsHeight(rs0.length, 120) }));
  return { id: "backup", title: "Backup", figs };
};

/* Execution timeline: runs with recorded start and finish only. */
S.timelineFigure = (m) => {
  const timed = m.runs.filter((r) => r.started && r.finished);
  if (!timed.length) return "";
  const untimed = m.runs.filter((r) => !r.started || !r.finished);
  return fig("How long did each execution take?", "Every Ansible execution on the report clock, from its recorded start to finish. Runs with a non-zero exit code are marked.", (c) => {
    const rows = timed.map((r) => ({ name: `${r.runId} ${S.checkName(r.file)}${r.target && r.target !== (m.report.target || "") ? ", " + r.target : ""}`, start: r.started, end: r.finished, rc: r.rc, note: r.rc ? `Exit code ${r.rc}${r.note ? ". " + r.note : ""}` : "", goto: "run-" + r.runId }));
    const t0 = new Date(m.report.started || timed[0].started).getTime(), t1 = new Date(m.report.finished || timed[timed.length - 1].finished).getTime();
    return { option: V.timeline(c, { rows, t0, t1 }), summary: `Timeline of ${rows.length} executions from ${S.when(m.report.started).time} to ${S.when(m.report.finished).time}.`,
      table: { head: ["Run", "Started", "Finished", "Duration", "Exit code"], num: [4], rows: rows.map((r) => [r.name, S.when(r.start).time, S.when(r.end).time, S.duration(r.start, r.end), r.rc]) },
      points: rows.map((r, d) => ({ s: 0, d, text: `${r.name}: ${S.duration(r.start, r.end)}${r.rc ? ", exit code " + r.rc : ""}`, goto: r.goto })) };
  }, { height: rowsHeight(timed.length, 120), wide: true, level: 3,
    note: untimed.length ? `Not drawn: ${untimed.map((r) => `${r.runId} ${S.checkName(r.file)}`).join(", ")}. ${untimed.length === 1 ? "It has" : "They have"} no recorded start or finish time.` : null });
};

/* ============================================================ section */
/* Which chart groups open by default: Findings plus the group that answers
 * the report's own question. The rest start closed (and cost no chart until
 * opened). Order of groups never changes. */
const PRIMARY = { comprehensive: "results", security: "security", health: "resources", routine: "resources",
  updates: "updates", backup: "backup", applications: "results", custom: "results" };
const CAT_GROUP = { health: "resources", logs: "results", security: "security", network: "security", application: "results",
  backup: "backup", updates: "updates", maintenance: "maintenance" };
const primaryGroup = (m) => {
  if (m.profile) return PRIMARY[m.profile.id] || "results";
  if (m.appChecks.length) return "maintenance";
  const first = [...m.checks.keys()][0];
  return first ? CAT_GROUP[S.checkCat(first)] || "results" : "results";
};
S.scopeNote = () => (S.scope.hosts ? `${S.scope.hosts.size} of ${S.scope.total} hosts` : "");

S.visualSummary = (m, th) => {
  const groups = [findingsGroup(m), resultsGroup(m), resourcesGroup(m, th), securityGroup(m, th), updatesGroup(m), maintenanceGroup(m), backupGroup(m)].filter(Boolean);
  const figures = groups.reduce((n, g) => n + g.figs.length, 0);
  if (!figures) return { html: "", count: 0 };
  const hosts = m.hosts;
  S.scope.total = hosts.length;
  const primary = primaryGroup(m);
  const open = new Set(["findings", primary]);
  if (!groups.some((g) => open.has(g.id))) open.add(groups[0].id);
  const chips = html`${hosts.map((h) => html`<label class="chip"><input type="checkbox" value="${h}" checked data-scope-host><span>${h}</span></label>`)}`;
  return { count: figures, groups: groups.length, html: html`
    ${hosts.length > 1 ? html`<form class="viz-filter" data-scope aria-describedby="scope-help">
      <fieldset class="chipset"><legend>Hosts in these charts</legend>
      ${hosts.length > 12 ? html`<details class="scope-more"><summary class="btn btn-s">Choose hosts</summary><div class="chipset-in">${chips}</div></details>` : chips}
      <button class="btn btn-quiet btn-s" type="button" data-scope-all>All hosts</button></fieldset>
      <p class="scope-help" id="scope-help"><b data-scope-state>Showing all ${hosts.length} hosts.</b> This filter changes the charts and tiles in Visual summary only. Requires attention, Results, Hosts, Coverage and Execution always list every host.</p></form>` : ""}
    <div class="list-tools"><p class="hint">${S.plural(groups.length, "chart group")}, ${S.plural(figures, "chart")}. Closed groups open on request.</p>
      <div class="expand"><button class="btn btn-quiet btn-s" type="button" data-expand="#summary details.viz-group" data-open="1">Expand all groups</button>
      <button class="btn btn-quiet btn-s" type="button" data-expand="#summary details.viz-group" data-open="0">Collapse all groups</button></div></div>
    ${groups.map((g) => html`<details class="viz-group" data-group="${g.id}" ${S.raw(open.has(g.id) ? "open" : "")}>
      <summary><h3 id="vg-${g.id}">${g.title}</h3><span class="viz-count">${S.plural(g.figs.length, "chart")}</span><span class="viz-scope" data-scope-note></span>${S.icon("chev")}</summary>
      <div class="viz-body">${g.tiles ? html`<div class="tiles" data-tiles="${g.id}"></div>` : ""}
      <div class="viz-grid">${g.figs}</div></div></details>`)}`,
    tiles: groups.filter((g) => g.tiles) };
};
S.renderTiles = (groups) => groups.forEach((g) => {
  const el = document.querySelector(`[data-tiles="${g.id}"]`);
  if (el) el.innerHTML = html`${g.tiles().map(([label, value, sub]) => html`<div class="tile"><span class="tile-label">${label}</span><span class="tile-value">${value}</span><span class="tile-sub">${sub}</span></div>`)}`.v;
});
})();
