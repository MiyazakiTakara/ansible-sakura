/* Sakura Reports prototype: router and the three views (sign-in, list, report). */
"use strict";
(() => {
const S = window.Sakura, html = S.html, F = window.SAKURA_FIXTURES;
const app = document.getElementById("app");
const ID = /^\d{8}T\d{6}-[0-9a-f]{12}$/;
/* Prototype-only fixtures for retention and validation states. */
const EXPIRED = { "20261001T053012-3c0ffee00001": "2026-11-30T23:00:00+00:00" };
const INVALID = new Set(["20261020T053009-badc0ffee000"]);
const PAGE_SIZE = 15;
let currentJump = null;

/* ------------------------------------------------------------ session (simulated) */
const session = {
  get: () => { try { return JSON.parse(sessionStorage.getItem("sakura.session")); } catch { return null; } },
  set: (v) => sessionStorage.setItem("sakura.session", JSON.stringify(v)),
  clear: () => sessionStorage.removeItem("sakura.session"),
};
/* Only internal report paths survive a sign-in redirect. */
const safeNext = (v) => (typeof v === "string" && /^\/reports(\/\d{8}T\d{6}-[0-9a-f]{12})?$/.test(v) ? v : "/reports");

/* ------------------------------------------------------------ theme */
const theme = {
  current: () => document.documentElement.dataset.theme,
  set(t) { document.documentElement.dataset.theme = t; localStorage.setItem("sakura.theme", t); },
};
const themeButton = () => {
  const dark = theme.current() === "dark";
  return html`<button class="btn btn-quiet theme-toggle" type="button" data-action="theme" aria-label="Switch to ${dark ? "light" : "dark"} theme" title="Switch to ${dark ? "light" : "dark"} theme">${S.icon(dark ? "sun" : "moon")}<span class="visually-hidden">${dark ? "Light" : "Dark"} theme</span></button>`;
};

/* ------------------------------------------------------------ routing */
const parse = () => {
  const raw = location.hash.slice(1) || "/reports";
  const [path, query = ""] = raw.split("?");
  return { path, params: new URLSearchParams(query) };
};
const go = (path) => { location.hash = "#" + path; };
const render = () => {
  const { path, params } = parse();
  currentJump = null;
  if (S.viz) { S.viz.reset(); S.scope.hosts = null; }
  window.scrollTo(0, 0);
  if (path === "/login") return login(params);
  const user = session.get();
  if (!user) return go("/login?next=" + encodeURIComponent(safeNext(path)));
  if (path === "/reports") return list(params, user);
  const m = path.match(/^\/reports\/([^/]+)$/);
  if (m) return report(decodeURIComponent(m[1]), params, user);
  return statusPage(user, 404, "Page not found", html`<p>There is nothing at this address. Reports open at <code>/reports/&lt;report-id&gt;</code>.</p>`);
};
window.addEventListener("hashchange", render);

const shell = (user, crumbs, body) => {
  app.innerHTML = html`<a class="skip" href="#main" data-skip>Skip to content</a>
  <header class="topbar"><div class="topbar-inner">
    <a class="wordmark" href="#/reports"><b>Sakura</b> Reports</a>
    <nav class="crumbs" aria-label="Breadcrumb">${crumbs}</nav>
    <div class="topbar-tools">${themeButton()}
      <div class="account"><span class="who">Signed in as <strong>${user.name}</strong>${user.method === "sso" ? " (SSO)" : ""}</span>
        <button class="btn" type="button" data-action="signout">Sign out</button></div></div>
  </div>${F.scale ? html`<p class="scale-banner" role="note">Scale-test data: 2 synthetic reports on 40 hosts. <a href="?fixtures=default#/reports">Back to the review fixtures</a></p>` : ""}</header>
  <main id="main" tabindex="-1">${body}</main>
  <footer class="foot"><span>Read-only view of reports saved by Sakura Ansible.</span><span>Times shown in Europe/Warsaw.</span></footer>`;
};

/* ------------------------------------------------------------ status pages */
const statusPage = (user, code, title, body, extra = "") => {
  shell(user, html`<a href="#/reports">Reports</a><span aria-hidden="true">/</span><span aria-current="page">${title}</span>`,
    html`<div class="panel state-page" role="alert" aria-live="polite"><span class="code">HTTP ${code}</span><h1>${title}</h1>${body}
      <div class="actions"><a class="btn btn-primary" href="#/reports">Back to all reports</a>${extra}</div></div>`);
  document.title = title + " | Sakura Reports";
};

/* ============================================================ sign in */
const LOGIN_ERRORS = {
  invalid: ["err", "Sign-in failed", "The username or password is incorrect, or the account is disabled. Check the details and try again."],
  no_role: ["err", "Your SSO account has no access to Sakura Reports", "You signed in successfully, but your account lacks the sakura-reports-viewer role. Ask the Keycloak administrator to grant it, then sign in again."],
  sso_failed: ["err", "SSO sign-in could not be completed", "The identity provider response could not be verified, so no session was created. Try again; if it keeps failing, use a local account or contact the administrator."],
  rate_limited: ["warn", "Too many sign-in attempts", "Sign-in for this account is paused for 5 minutes. Wait, then try again."],
  expired: ["info", "Your session has ended", "Sessions end after a period of inactivity or when access changes. Sign in again to continue."],
  signed_out: ["info", "You have signed out", "Your session has ended on this device."],
  revoked: ["info", "Your access has changed", "Your session was ended because the account was disabled or its SSO role was removed."],
};
const login = (params) => {
  const next = safeNext(params.get("next") || "/reports");
  const reportId = next.split("/")[2];
  const err = LOGIN_ERRORS[params.get("error")];
  document.title = "Sign in | Sakura Reports";
  app.innerHTML = html`<main class="login-shell" id="main">
    <div class="panel login">
      <div style="display:flex;justify-content:space-between;align-items:center"><span class="wordmark"><b>Sakura</b> Reports</span>${themeButton()}</div>
      <h1>Sign in</h1>
      <p class="lede">Read-only access to reports saved by Sakura Ansible.</p>
      ${err ? html`<div class="notice notice-${err[0]}" role="${err[0] === "info" ? "status" : "alert"}">${S.icon(err[0] === "err" ? "err" : err[0] === "warn" ? "warn" : "info")}<div><strong>${err[1]}</strong><p>${err[2]}</p></div></div>` : ""}
      ${reportId && !err ? html`<div class="notice notice-info" role="status">${S.icon("lock")}<div><p>Sign in to open report <span class="mono">${reportId}</span>. You will go straight to it.</p></div></div>` : ""}
      <button class="btn btn-primary btn-block" type="button" data-action="sso" ${params.get("error") === "rate_limited" ? S.raw("") : ""}>Sign in with Keycloak SSO</button>
      <div class="divider">or use a local account</div>
      <form novalidate data-form="local">
        <div class="field"><label for="u">Username</label><input class="input input-lg" id="u" name="username" autocomplete="username" autocapitalize="none" spellcheck="false" aria-describedby="u-err"><span class="hint flag" id="u-err" hidden></span></div>
        <div class="field"><label for="p">Password</label><input class="input input-lg" id="p" name="password" type="password" autocomplete="current-password" aria-describedby="p-err"><span class="hint flag" id="p-err" hidden></span></div>
        <button class="btn btn-block" type="submit">Sign in with local account</button>
      </form>
      <p class="login-foot">There is no self-registration. Local accounts are created by the server administrator with <code>sakura-reports user add</code>.</p>
    </div></main>`;
  const form = app.querySelector("[data-form=local]");
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const u = form.username.value.trim(), p = form.password.value;
    const setErr = (el, msg) => { const hint = app.querySelector("#" + el.id + "-err"); el.setAttribute("aria-invalid", msg ? "true" : "false"); hint.hidden = !msg; hint.textContent = msg || ""; };
    setErr(form.username, u ? "" : "Enter your username.");
    setErr(form.password, p ? "" : "Enter your password.");
    if (!u) return form.username.focus();
    if (!p) return form.password.focus();
    if (u === "disabled" || p === "wrong") return go("/login?error=invalid&next=" + encodeURIComponent(next));
    session.set({ name: u, method: "local" });
    go(next);
  });
  app.querySelector("[data-action=sso]").addEventListener("click", () => {
    session.set({ name: "a.kowalska", method: "sso" });
    go(next);
  });
  (err ? app.querySelector(".notice") : form.username).focus?.();
};

/* ============================================================ report list */
const KIND_FILTERS = ["comprehensive", "health", "security", "applications", "backup", "updates", "routine", "check", "maintenance", "legacy"];
const list = (params, user) => {
  document.title = "Reports | Sakura Reports";
  const state = params.get("state");
  const q = (params.get("q") || "").trim().toLowerCase();
  const fStatus = params.get("status") || "", fSev = params.get("severity") || "", fKind = params.get("type") || "";
  const order = params.get("order") === "oldest" ? "oldest" : "newest";
  let rows = state === "empty" ? [] : F.index.slice();
  rows = rows.filter((r) => (!fStatus || S.REPORT_STATUS[r.status] === fStatus)
    && (!fSev || (r.highest_severity || "unassessed") === fSev)
    && (!fKind || r.kind === fKind)
    && (!q || [r.title, S.reportTitle(r.title), r.report_id, r.target || "", ...r.hosts, ...r.checks, ...r.checks.map(S.checkName)].join(" ").toLowerCase().includes(q)));
  if (order === "oldest") rows.reverse();
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const page = Math.min(pages, Math.max(1, parseInt(params.get("page"), 10) || 1));
  const shown = rows.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);
  const active = q || fStatus || fSev || fKind;
  const link = (over) => { const p = new URLSearchParams(params); Object.entries(over).forEach(([k, v]) => (v ? p.set(k, v) : p.delete(k))); return "#/reports?" + p.toString(); };
  const option = (v, label, cur) => html`<option value="${v}" ${S.raw(v === cur ? "selected" : "")}>${label}</option>`;

  let body;
  if (state === "loading") body = html`<div class="progress-line" role="progressbar" aria-label="Loading reports"></div><div class="state" role="status"><h2>Loading reports</h2><p>Reading the published report index.</p></div>`;
  else if (state === "error") body = html`<div class="state" role="alert"><h2>The report list could not be loaded</h2><p>The published report index is unreadable or failed validation, so no reports are shown. Reports already saved by Sakura Ansible are not affected.</p><p>Administrator: check <code>sakura-reports status</code> and the service log.</p><a class="btn" href="#/reports">Try again</a></div>`;
  else if (!F.index.length || state === "empty") body = html`<div class="state" role="status"><h2>No reports published yet</h2><p>Reports appear here after Sakura Ansible saves a report and publishes it for the viewer. Run a check with <code>sakura reports run</code>, or wait for the next scheduled job.</p></div>`;
  else if (!rows.length) body = html`<div class="state" role="status"><h2>No reports match these filters</h2><p>${S.plural(F.index.length, "report")} exist, but none match the current search and filters.</p><a class="btn" href="#/reports">Clear filters</a></div>`;
  else body = html`
    <div class="table-wrap" tabindex="0"><table class="data reports">
      <caption class="visually-hidden">Reports, ${order === "oldest" ? "oldest" : "newest"} first</caption>
      <thead><tr><th scope="col">Finished</th><th scope="col">Report</th><th scope="col">Scope</th><th scope="col">Status</th><th scope="col">Highest finding</th><th scope="col">Findings</th></tr></thead>
      <tbody>${shown.map((r) => { const w = S.when(r.finished); const counts = r.severity_counts; return html`<tr data-href="#/reports/${r.report_id}">
        <td class="r-when"><span class="day">${w.date}</span><span class="muted">${w.weekday} ${w.time}</span></td>
        <td class="r-title"><a href="#/reports/${r.report_id}">${S.reportTitle(r.title)}</a><span class="r-sub">${S.PROFILE_KIND[r.kind] || "Report"}, ID <span class="mono" title="${r.report_id}">${S.shortId(r.report_id)}</span></span></td>
        <td class="r-scope"><span class="mono">${r.target || "All hosts"}</span><span class="r-sub">${S.plural(r.hosts.length, "host")}, ${S.plural(r.checks.length, "check")}</span></td>
        <td>${S.reportStatusTag(r.status)}</td>
        <td>${S.sev(r.highest_severity || "unassessed")}</td>
        <td class="r-counts-cell">${counts ? (S.LEVELS.some((l) => counts[l]) ? html`<span class="r-counts">${S.LEVELS.filter((l) => counts[l]).map((l) => html`<span><b>${counts[l]}</b> ${l}</span>`)}</span>` : html`<span class="muted">None</span>`) : html`<span class="muted">Not assessed</span>`}</td></tr>`; })}
      </tbody></table></div>
    <div class="pager"><span class="muted">Page ${page} of ${pages}</span>
      <nav aria-label="Pagination">
        ${page > 1 ? html`<a class="btn" href="${link({ page: page - 1 })}">Previous</a>` : html`<span class="btn" aria-disabled="true">Previous</span>`}
        ${Array.from({ length: pages }, (_, i) => i + 1).map((n) => html`<a class="btn" href="${link({ page: n })}" ${S.raw(n === page ? 'aria-current="page"' : "")} aria-label="Page ${n}">${n}</a>`)}
        ${page < pages ? html`<a class="btn" href="${link({ page: page + 1 })}">Next</a>` : html`<span class="btn" aria-disabled="true">Next</span>`}
      </nav></div>`;

  shell(user, html`<span aria-current="page">Reports</span>`, html`<div class="page">
    <div class="page-head"><div><h1>Reports</h1><p>Every report saved and published by Sakura Ansible. Status is the stored run status; highest finding comes from the saved assessment.</p></div></div>
    <section class="panel" aria-label="Report list">
      <details class="filters-d" data-collapsible-filters open><summary class="btn">Search and filters${active ? ` (${[q, fStatus, fSev, fKind].filter(Boolean).length} active)` : ""} ${S.raw(S.icon("chev").v)}</summary>
      <form class="toolbar" data-form="filters" role="search">
        <div class="field field-search"><label for="q">Search</label><input class="input" id="q" name="q" type="search" value="${params.get("q") || ""}" placeholder="Title, report ID, host or check"></div>
        <div class="field"><label for="f-status">Status</label><select class="select" id="f-status" name="status">${option("", "Any status", fStatus)}${option("OK", "OK", fStatus)}${option("WARNING", "Warning", fStatus)}${option("ERROR", "Error", fStatus)}</select></div>
        <div class="field"><label for="f-sev">Highest finding</label><select class="select" id="f-sev" name="severity">${option("", "Any", fSev)}${[...S.LEVELS, "none", "unassessed"].map((l) => option(l, S.LEVEL_LABEL[l], fSev))}</select></div>
        <div class="field"><label for="f-type">Type</label><select class="select" id="f-type" name="type">${option("", "Any type", fKind)}${KIND_FILTERS.map((k) => option(k, S.PROFILE_KIND[k], fKind))}</select></div>
        <div>${active ? html`<a class="btn btn-quiet" href="#/reports">Clear filters</a>` : ""}<button class="btn visually-hidden" type="submit">Apply filters</button></div>
      </form></details>
      <div class="list-meta"><span role="status">${rows.length && state !== "loading" && state !== "error" ? `Showing ${(page - 1) * PAGE_SIZE + 1} to ${(page - 1) * PAGE_SIZE + shown.length} of ${S.plural(rows.length, "report")}` : ""}</span>
        <label class="nowrap">Order <select class="select" style="width:auto;display:inline-block;min-height:30px" name="order" data-order>${option("newest", "Newest first", order)}${option("oldest", "Oldest first", order)}</select></label></div>
      ${body}
    </section></div>`);

  const form = app.querySelector("[data-form=filters]");
  const apply = () => { const p = new URLSearchParams(); new FormData(form).forEach((v, k) => v && p.set(k, v)); if (order !== "newest") p.set("order", order); go("/reports?" + p.toString()); };
  form.addEventListener("submit", (e) => { e.preventDefault(); apply(); });
  form.querySelectorAll("select").forEach((s) => s.addEventListener("change", apply));
  let timer; form.q.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => { apply(); setTimeout(() => { const i = app.querySelector("#q"); i.focus(); i.setSelectionRange(i.value.length, i.value.length); }, 0); }, 450); });
  app.querySelector("[data-order]").addEventListener("change", (e) => { const p = new URLSearchParams(params); p.set("order", e.target.value); p.delete("page"); go("/reports?" + p.toString()); });
  app.querySelectorAll("tr[data-href]").forEach((tr) => tr.addEventListener("click", (e) => { if (!e.target.closest("a")) location.hash = tr.dataset.href; }));
  if (!active) collapseFiltersOnPhones();
};

/* ============================================================ report detail */
const expandButtons = (selector, what) => html`<div class="expand" role="group" aria-label="Expand or collapse ${what}">
  <button class="btn btn-quiet btn-s" type="button" data-expand="${selector}" data-open="1">Expand all</button>
  <button class="btn btn-quiet btn-s" type="button" data-expand="${selector}" data-open="0">Collapse all</button></div>`;
const copyId = (id) => html`<button class="btn btn-quiet btn-s copy" type="button" data-action="copy" data-copy="${id}" aria-label="Copy full report ID ${id}">Copy ID</button>`;

const report = (id, params, user) => {
  if (EXPIRED[id]) return statusPage(user, 410, "This report has expired", html`<p>Report <span class="mono">${id}</span> was removed by the report retention policy on ${S.when(EXPIRED[id]).full}. Links to it, including ones in e-mail, no longer open it.</p><p>If you still need it, ask the administrator whether it is in a controller backup.</p>`);
  if (INVALID.has(id)) return statusPage(user, 422, "This report can't be displayed", html`<p>Report <span class="mono">${id}</span> exists, but it failed validation when it was published, so it is not shown. Nothing was rewritten or deleted.</p><p>Administrator: <code>sakura-reports status</code> lists rejected reports with the reason.</p>`);
  const raw = ID.test(id) ? F.reports[id] : null;
  if (!raw) return statusPage(user, 404, "Report not found", html`<p>No published report has the ID <span class="mono">${id}</span>. Check the link, or find the report in the list.</p>`);

  const m = S.model(id, raw);
  const r = raw;
  const th = m.rulesVersion ? S.THRESHOLDS[m.rulesVersion] : null;
  const ctx = { m, th };
  const highest = S.highest(m.a);
  const cov = S.coverage(m);
  const kind = r.profile ? (S.PROFILE_KIND[r.profile.id] || "Profile") : m.legacy ? "Legacy report" : r.application_checks ? "Maintenance with application checks" : m.runs.some((x) => (F.registry[x.file] || {}).controlled) ? "Maintenance" : "Single check";
  const hostsN = m.hosts.length;
  const title = S.reportTitle(r.title);
  document.title = title + " | Sakura Reports";

  /* ---- findings, grouped by rule and severity */
  const groups = new Map();
  m.findings.forEach((f) => { const k = f.severity + "|" + f.rule_id; if (!groups.has(k)) groups.set(k, { severity: f.severity, rule: f.rule_id, rec: f.recommendation, items: [] }); groups.get(k).items.push(f); });
  /* Within a severity: execution failures first (data is missing), then concrete
   * risks, then the producer fallbacks that only say "the check said so". */
  const tier = (rule) => /^(execution|report|profile)\./.test(rule) ? 0 : /^(check|measurement)\./.test(rule) ? 2 : 1;
  const sorted = [...groups.values()].sort((a, b) => S.LEVELS.indexOf(a.severity) - S.LEVELS.indexOf(b.severity)
    || tier(a.rule) - tier(b.rule) || b.items.length - a.items.length);
  const valueText = (f) => {
    if (f.value === null || f.value === undefined) return "";
    if (Array.isArray(f.value)) return f.value.length ? f.value.join(", ") : "None";
    if (typeof f.value === "boolean") return f.value ? "Yes" : "No";
    const t = th || {};
    const thr = /^disk\./.test(f.rule_id) && t.disk ? ` (thresholds ${t.disk[0]}% / ${t.disk[1]}%)` : f.rule_id === "memory.pressure" && t.memory ? ` (thresholds ${t.memory[0]}% / ${t.memory[1]}%)` : f.rule_id === "tls.expiry" && t.tls ? ` days (thresholds ${t.tls[0]} / ${t.tls[1]})` : "";
    const unit = /percent/i.test(f.metric || "") ? "%" : "";
    return `${f.value}${unit}${thr}`;
  };
  const where = (g) => {
    const hosts = [...new Set(g.items.map((f) => f.host).filter(Boolean))];
    const checks = [...new Set(g.items.map((f) => f.check).filter(Boolean))];
    const h = hosts.length === 0 ? (checks.length ? "Whole run" : "Whole report") : hosts.length <= 3 ? hosts.join(", ") : `${hosts.length} hosts`;
    const c = checks.length === 0 ? "" : checks.length <= 2 ? checks.map(S.checkName).join(", ") : `${checks.length} checks`;
    return c ? `${h} in ${c}` : h;
  };
  const goto = (f) => f.application_index !== undefined ? `ba-${f.host}-${f.check.replace(/\W/g, "-")}` : f.check && f.host ? S.anchor(f.check, f.host) : null;
  const findingGroup = (g, i) => html`<details class="finding" data-level="${g.severity}" data-hosts="${[...new Set(g.items.map((f) => f.host || ""))].join(" ")}" data-checks="${[...new Set(g.items.map((f) => f.check || ""))].join(" ")}">
    <summary>${S.sev(g.severity)}<div><h3>${g.rule === "tls.expiry" && g.severity === "critical" ? "Certificate expired" : S.RULES[g.rule] || g.rule}</h3><p class="where">${where(g)}</p>
      <p class="rec"><b>Recommended:</b> ${g.rec}</p></div>
      <span class="toggle">${S.plural(g.items.length, "item")} ${S.icon("chev")}</span></summary>
    <div class="affected"><div class="table-wrap" tabindex="0"><table class="data"><caption class="visually-hidden">Affected hosts and checks</caption>
      <thead><tr><th scope="col">Host</th><th scope="col">Check</th><th scope="col">Recorded value</th><th scope="col">Source</th></tr></thead><tbody>
      ${g.items.map((f) => { const a = goto(f); return html`<tr><td class="host">${f.host || "All"}</td><td>${f.check ? S.checkName(f.check) : "Report"}${f.phase !== "run" && f.phase !== "report" ? html` <span class="muted">(${f.phase})</span>` : ""}</td>
        <td>${f.metric ? html`<code>${f.metric}</code>${valueText(f) ? html`: ${valueText(f)}` : ""}` : html`<span class="muted">No single value</span>`}</td>
        <td>${a ? html`<a href="#/reports/${id}" data-goto="${a}">View measurement</a>` : html`<span class="muted">${f.run_id || "Profile plan"}</span>`}</td></tr>`; })}
      </tbody></table></div>
      <p class="rule">Rule ${g.rule}, rules version ${m.rulesVersion}</p></div></details>`;
  const top = sorted.filter((g) => ["critical", "high", "medium"].includes(g.severity));
  const low = sorted.filter((g) => !["critical", "high", "medium"].includes(g.severity));

  let attention;
  if (!m.assessed) attention = html`<div class="panel all-clear">${S.icon("info")}<div><h3>No assessment for this report</h3><p>This report was saved before automatic assessment existed, so there are no findings or recommendations. None are inferred now. Review the recorded measurements below.</p></div></div>`;
  else if (!m.findings.length) attention = html`<div class="panel all-clear">${S.icon("ok")}<div><h3>Nothing requires attention</h3><p>The saved assessment (rules version ${m.rulesVersion}) produced no findings. ${cov && cov.counts.UNKNOWN + cov.counts.FAILED + cov.counts.NOT_RUN ? "Some host-check pairs were not measured; see Coverage." : `All ${cov ? cov.planned : ""} planned host-check pairs were measured.`}</p></div></div>`;
  else attention = html`
    <details class="filters-d" data-collapsible-filters open><summary class="btn">Filter findings ${S.icon("chev")}</summary>
    <div class="filters" role="group" aria-label="Filter findings">
      <fieldset class="chipset"><legend>Severity</legend>${S.LEVELS.map((l) => { const n = m.a.severity_counts[l]; return html`<label class="chip"><input type="checkbox" value="${l}" data-sev ${S.raw(n ? "checked" : "disabled")}><span>${S.sev(l, { text: `${S.LEVEL_LABEL[l]} ${n}` })}</span></label>`; })}</fieldset>
      <div class="field"><label for="f-host">Host</label><select class="select" id="f-host" data-host><option value="">All hosts</option>${m.hosts.map((h) => html`<option value="${h}">${h}</option>`)}</select></div>
    </div></details>
    <div class="list-tools"><p class="hint" role="status" data-findings-count></p>${expandButtons("#attention .finding", "findings")}</div>
    <div class="findings">${top.map(findingGroup)}</div>
    ${low.length ? html`<h3 class="subhead quiet-findings">Low and informational</h3><div class="findings">${low.map(findingGroup)}</div>` : ""}`;

  /* ---- results by category */
  const checksByCat = new Map();
  m.checks.forEach((c) => { const cat = S.checkCat(c.file); if (!checksByCat.has(cat)) checksByCat.set(cat, []); checksByCat.get(cat).push(c); });
  const findingsFor = (file) => m.findings.filter((f) => f.check === file && f.application_index === undefined);
  const tally = (c) => {
    const counts = {};
    c.rows.forEach((row) => { const k = row.exec && row.exec.execution === "failed" ? "FAILED" : row.measurement; counts[k] = (counts[k] || 0) + 1; });
    if (c.skipped.length) counts.SKIPPED = c.skipped.length;
    const order = ["ERROR", "FAILED", "WARNING", "UNKNOWN", "NOT_RUN", "OK", "NOT_RECORDED", "NA", "SKIPPED", "NOT_ASSESSED"];
    const map = { FAILED: ["ERROR", "failed"], SKIPPED: ["NOT_CONFIGURED", "skipped"] };
    return order.filter((k) => counts[k]).map((k) => { const [st, word] = map[k] || [k]; return S.tag(st, `${counts[k]} ${word || (S.STATUS[st] || {}).label || k}`.replace(/ (OK|Warning|Error|Unknown)$/, (x) => x)); });
  };
  const long = m.checks.size > 5;
  const checkBlock = (c) => {
    const fs = findingsFor(c.file);
    const worst = S.LEVELS.find((l) => fs.some((f) => f.severity === l));
    const problem = c.rows.some((x) => !["OK", "NA", "NOT_RECORDED", "NOT_ASSESSED"].includes(x.measurement)) || fs.length || (!m.assessed && m.checks.size <= 3);
    /* Long reports open only the checks that need action now: a high or
       critical finding about the check's own result, or a measurement that
       returned Error or Unknown. Findings that only say a host or run did not
       deliver (execution.*, measurement.missing_or_ambiguous) repeat in every
       check of an unreachable host; they are already grouped once in Requires
       attention, and the host shows as failed in Hosts and Coverage, so they
       do not open every panel. Closed panels keep their counts in the header. */
    const own = (f) => !/^execution\./.test(f.rule_id) && f.rule_id !== "measurement.missing_or_ambiguous";
    const urgent = fs.some((f) => ["critical", "high"].includes(f.severity) && own(f)) ||
      c.rows.some((x) => ["ERROR", "UNKNOWN"].includes(x.measurement) && !(x.exec && x.exec.execution === "failed"));
    const openByDefault = long ? urgent : problem;
    const noStatus = c.rows.some((x) => x.measurement === "NOT_RECORDED");
    const render = S.renderers[c.file] || S.renderers.generic;
    const notes = [...new Set(c.runs.map((x) => x.note).filter(Boolean))];
    return html`<details class="check" id="check-${c.file.replace(/\W/g, "-")}" data-problem="${problem ? "yes" : "no"}" ${S.raw(openByDefault ? "open" : "")}>
      <summary><div><h4>${S.checkName(c.file)} <span class="file">${c.file}</span></h4></div>
        <div class="tally">${worst ? S.sev(worst, { text: S.plural(fs.length, "finding") }) : ""}${tally(c)}</div>${S.icon("chev")}</summary>
      <div class="check-body">${notes.length ? html`<p class="note">Run note: ${notes.join(" ")}</p>` : ""}${noStatus ? html`<p class="note">This check does not report its own status, so rows show Not recorded. Problems appear only as findings from the assessment rules.</p>` : ""}${c.rows.length || c.skipped.length ? render(c, ctx) : html`<p class="note">This check was planned but has no recorded run.</p>`}</div></details>`;
  };
  const results = html`${S.CATEGORY_ORDER.filter((cat) => checksByCat.has(cat)).map((cat) => html`<section class="category" aria-labelledby="cat-${cat}"><h3 id="cat-${cat}">${S.CATEGORY[cat]}</h3>
    ${cat === "maintenance" && m.appChecks.length ? html`<details class="check" open><summary><div><h4>Application checks before and after</h4></div><div class="tally">${m.appChecks.some((x) => x.phase === "After" && x.status !== "OK") ? S.tag("WARNING", "After checks not all OK") : S.tag("OK", "All After checks OK")}</div>${S.icon("chev")}</summary><div class="check-body">${S.beforeAfter(m)}</div></details>` : ""}
    ${checksByCat.get(cat).filter((c) => c.rows.length).map(checkBlock)}
    ${(() => { const none = checksByCat.get(cat).filter((c) => !c.rows.length); return none.length ? html`<p class="na-list">Planned but not configured on any selected host, so not run: ${none.map((c) => S.checkName(c.file)).join(", ")}. Details under Coverage.</p>` : ""; })()}</section>`)}`;

  /* ---- host x check matrix */
  /* Checks are rows (many, grouped by area), hosts are columns (few): reads
   * down a column for a host and across a row for a check. */
  const SHORT = { OK: "OK", WARNING: "Warn", ERROR: "Error", FAILED: "Failed", UNKNOWN: "Unknown", NA: "N/A", NOT_RECORDED: "No status", NOT_RUN: "Not run", SKIPPED: "Skipped" };
  const cell = (file, host) => {
    const s = S.pairState(m, file, host);
    if (!s) return html`<td class="m-out"><span class="mcell" title="${host}, ${S.checkName(file)}: not in scope"><span class="visually-hidden">Not in scope</span><span aria-hidden="true">·</span></span></td>`;
    const key = m.assessed || ["SKIPPED", "NOT_RUN", "FAILED"].includes(s.key) ? s.key : "NOT_ASSESSED";
    const text = `${host}, ${S.checkName(file)}: ${key === "NOT_ASSESSED" ? "Recorded, not assessed" : s.label}`;
    const inner = html`${S.icon(key === "NOT_ASSESSED" ? "notrec" : s.icon)}<span class="mtext">${key === "NOT_ASSESSED" ? "Recorded" : SHORT[s.key] || s.label}</span>`;
    return s.row && !s.row.run.not_run ? html`<td class="m-${key === "NOT_ASSESSED" ? "notrec" : s.cls}"><a class="mcell" href="#/reports/${id}" data-goto="${S.anchor(file, host)}" title="${text}" aria-label="${text}">${inner}</a></td>`
      : html`<td class="m-${s.cls}"><span class="mcell" title="${text}" aria-label="${text}" role="img">${inner}</span></td>`;
  };
  const byCat = S.CATEGORY_ORDER.map((cat) => [cat, [...m.checks.keys()].filter((f) => S.checkCat(f) === cat)]).filter(([, fs]) => fs.length);
  const matrix = html`<div class="matrix-wrap" tabindex="0"><table class="matrix"><caption class="visually-hidden">Measurement state for every check (rows) and host (columns)</caption>
    <thead><tr><th scope="col">Check</th>${m.hosts.map((h) => html`<th scope="col" class="mono">${h}</th>`)}</tr></thead>
    ${byCat.map(([cat, fs]) => html`<tbody><tr class="mgroup"><th scope="rowgroup" colspan="${m.hosts.length + 1}">${S.CATEGORY[cat]}</th></tr>
      ${fs.map((f) => html`<tr><th scope="row"><a href="#/reports/${id}" data-goto="check-${f.replace(/\W/g, "-")}">${S.checkName(f)}</a></th>${m.hosts.map((h) => cell(f, h))}</tr>`)}</tbody>`)}
  </table></div>
    <ul class="legend" style="margin-top:12px">${[["OK", "ok"], ["WARNING", "warn"], ["ERROR", "err"], ["UNKNOWN", "unk"], ["NA", "na"], ["NOT_CONFIGURED", "skip"], ["NOT_RUN", "notrun"], ...(m.assessed ? [["NOT_RECORDED", "notrec"]] : [["NOT_ASSESSED", "notrec"]])].map(([k, ic]) => html`<li><span class="m-${ic}" style="display:inline-flex">${S.icon(ic)}</span><span>${k === "NOT_CONFIGURED" ? "Skipped by the profile" : S.STATUS[k].label}</span></li>`)}<li><span class="m-out" aria-hidden="true">·</span><span>Not in scope</span></li></ul>`;

  /* ---- coverage */
  const skippedByReason = {};
  (r.profile ? r.profile.skipped : []).forEach((s) => { (skippedByReason[s.reason] = skippedByReason[s.reason] || []).push(s); });
  const notRun = m.runs.filter((x) => x.not_run);
  const coverage = html`
    ${r.profile ? html`<dl class="kv" style="margin-bottom:24px"><dt>Profile</dt><dd>${r.profile.title} <span class="mono muted">${r.profile.id}, plan version ${r.profile.version}</span></dd>
      <dt>Selected hosts</dt><dd>${r.profile.expected_hosts.join(", ")}</dd><dt>Planned checks</dt><dd>${S.plural(r.profile.checks.length, "check")}, ${S.plural(r.profile.entries.length, "execution")}</dd>
      ${r.profile.refreshes_apt_metadata ? html`<dt>Side effect</dt><dd>Refreshes APT package metadata; installs nothing.</dd>` : ""}
      <dt>Hosts with no applicable check</dt><dd>${r.profile.uncovered_hosts.length ? html`<span class="flag-warn">${r.profile.uncovered_hosts.join(", ")}</span>` : "None"}</dd></dl>` : html`<p class="hint" style="margin-bottom:16px">${m.legacy ? "Legacy reports have no recorded plan. Scope is taken from the hosts Ansible reported; it may not match what was intended." : "Single check. Scope is the validated target recorded with the run."}</p>`}
    ${Object.keys(skippedByReason).length ? html`<details class="check cov-skips" ${S.raw(Object.values(skippedByReason).reduce((n, x) => n + x.length, 0) > 12 ? "" : "open")}><summary><div><h3 class="subhead" style="margin:0">Skipped host and check pairs</h3></div><div class="tally">${S.tag("NOT_CONFIGURED", `${Object.values(skippedByReason).reduce((n, x) => n + x.length, 0)} skipped by plan`)}</div>${S.icon("chev")}</summary><div class="check-body">${S.raw(Object.entries(skippedByReason).map(([reason, items]) => html`<div class="table-wrap" tabindex="0" style="margin-bottom:16px"><table class="data"><caption>${S.SKIP_REASON[reason] || reason}: ${S.plural(items.length, "pair")}. Skipped pairs are not counted as healthy.</caption><thead><tr><th scope="col">Check</th><th scope="col">Hosts</th></tr></thead><tbody>${Object.entries(items.reduce((acc, s) => ((acc[s.check] = acc[s.check] || []).push(s.host), acc), {})).map(([chk, hs]) => html`<tr><td>${S.checkName(chk)} <span class="mono muted">${chk}</span></td><td class="mono">${hs.join(", ")}</td></tr>`)}</tbody></table></div>`.v).join(""))}</div></details>` : ""}
    ${notRun.length ? html`<h3 class="subhead">Checks not run</h3><div class="table-wrap" tabindex="0"><table class="data"><thead><tr><th scope="col">Check</th><th scope="col">Target</th><th scope="col">Reason</th></tr></thead><tbody>${notRun.map((x) => html`<tr><td>${S.checkName(x.file)}</td><td class="mono">${x.target}</td><td>${x.note}</td></tr>`)}</tbody></table></div>` : ""}
    ${!Object.keys(skippedByReason).length && !notRun.length && r.profile ? html`<p class="hint">No checks were skipped and every planned execution ran.</p>` : ""}`;

  /* ---- execution metadata */
  const execution = html`
    <dl class="kv kv-cols" style="margin-bottom:24px">
      <dt>Started</dt><dd>${S.when(r.started).full}</dd><dt>Finished</dt><dd>${S.when(r.finished).full}</dd><dt>Duration</dt><dd>${S.duration(r.started, r.finished)}</dd>
      <dt>Report format</dt><dd>${r.schema_version ? `Schema version ${r.schema_version}` : "Legacy, no schema version (read without migration)"}</dd>
      <dt>Assessment</dt><dd>${m.a ? `Rules version ${m.rulesVersion}, saved with the report and never recalculated` : "None"}</dd>
      <dt>Metric contract</dt><dd>${[...new Set(m.runs.map((x) => x.metric_contract_version).filter(Boolean))].map((v) => "Version " + v).join(", ") || "Not recorded"}</dd>
      <dt>E-mail</dt><dd>${S.DELIVERY[r.delivery.status] || r.delivery.status}${r.delivery.attempts > 1 ? `, after ${r.delivery.attempts} attempts` : ""}</dd>
      ${r.maintenance_attempted !== undefined ? html`<dt>Maintenance attempted</dt><dd>${r.maintenance_attempted ? "Yes" : "No"}</dd>` : ""}
    </dl>
    ${S.viz ? S.timelineFigure(m) : ""}
    <details class="check" data-runs style="margin-top:16px"><summary><div><h3 class="subhead" style="margin:0">Runs and exit codes</h3></div><div class="tally">${m.runs.some((x) => x.rc) ? S.tag("ERROR", S.plural(m.runs.filter((x) => x.rc).length, "non-zero exit", "non-zero exits")) : S.tag("OK", "All exit codes 0")}</div>${S.icon("chev")}</summary><div class="check-body">
    <div class="table-wrap" tabindex="0"><table class="data"><caption>${S.plural(m.runs.length, "Ansible execution")}. Exit code 124 means the run timed out or was interrupted.</caption>
      <thead><tr><th scope="col">Run</th><th scope="col">Check</th><th scope="col">Target</th><th scope="col">Hosts</th><th scope="col">Started</th><th scope="col">Duration</th><th scope="col" class="num">Exit code</th><th scope="col">Note</th></tr></thead>
      <tbody>${m.runs.map((x) => html`<tr id="run-${x.runId}"><td class="mono">${x.runId}</td><td>${S.checkName(x.file)}</td><td class="mono">${x.target || "Not recorded"}</td><td>${(x.expected_hosts || Object.keys(x.stats || {})).length || "Unknown"}</td>
        <td class="nowrap">${x.started ? S.when(x.started).time : "Not started"}</td><td class="nowrap">${x.started ? S.duration(x.started, x.finished) : "–"}</td><td class="num ${x.rc ? "flag" : ""}">${x.rc}</td><td>${x.note || ""}</td></tr>`)}</tbody></table></div></div></details>
    <details class="check" style="margin-top:12px"><summary><div><h3 class="subhead" style="margin:0">Ansible recap per host</h3></div><div></div>${S.icon("chev")}</summary><div class="check-body">
      <div class="table-wrap" tabindex="0"><table class="data"><thead><tr><th scope="col">Run</th><th scope="col">Host</th><th scope="col" class="num">OK</th><th scope="col" class="num">Changed</th><th scope="col" class="num">Failed</th><th scope="col" class="num">Unreachable</th><th scope="col" class="num">Skipped</th><th scope="col" class="num">Rescued</th><th scope="col" class="num">Ignored</th></tr></thead>
      <tbody>${m.runs.flatMap((x) => Object.entries(x.stats || {}).map(([h, s]) => html`<tr><td class="mono">${x.runId}</td><td class="host">${h}</td>${["ok", "changed", "failures", "unreachable", "skipped", "rescued", "ignored"].map((k) => html`<td class="num ${(k === "failures" || k === "unreachable") && s[k] ? "flag" : ""}">${s[k] ?? "–"}</td>`)}</tr>`))}</tbody></table></div></div></details>`;

  /* ---- verdict band */
  const total = m.a ? S.LEVELS.reduce((n, l) => n + m.a.severity_counts[l], 0) : 0;
  const covParts = cov ? [["ok", cov.counts.OK, "OK"], ["warn", cov.counts.WARNING, "Warning"], ["err", cov.counts.ERROR, "Error"], ["notrec", cov.counts.NOT_RECORDED, "Recorded, no producer status"], ["na", cov.counts.NA, "Not applicable"], ["unk", cov.counts.UNKNOWN + cov.counts.FAILED, "Unknown or failed"], ["notrun", cov.counts.NOT_RUN, "Not run"]] : [];
  /* Hosts with an execution failure or no response in any run (callback events). */
  const troubled = new Set(m.runs.flatMap((x) => x.events.filter((e) => (e.type === "failure" || e.type === "unreachable") && e.host).map((e) => e.host)));
  const groupsN = sorted.length;
  const verdict = html`<div class="verdict">
    <div class="kpi kpi-main" role="group" aria-labelledby="v-find"><h2 id="v-find">Requires attention</h2>
      ${m.a ? html`<div class="kpi-hero"><span class="hero">${total}</span><span class="hero-unit">${total === 1 ? "finding" : "findings"}${total ? html`<span class="muted">, ${S.plural(groupsN, "group")}</span>` : ""}</span></div>
        <div class="kpi-sev">${S.sev(highest, { big: true, text: highest === "none" ? "No findings" : `Highest: ${S.LEVEL_LABEL[highest]}` })}</div>
        ${total ? html`<div class="sevbar" role="img" aria-label="${S.LEVELS.filter((l) => m.a.severity_counts[l]).map((l) => `${m.a.severity_counts[l]} ${l}`).join(", ")}">${S.LEVELS.filter((l) => m.a.severity_counts[l]).map((l) => S.raw(`<span class="${l}" style="flex:${m.a.severity_counts[l]}"></span>`))}</div>
        <ul class="sevcounts">${S.LEVELS.filter((l) => m.a.severity_counts[l]).map((l) => html`<li><b>${m.a.severity_counts[l]}</b> ${l}</li>`)}</ul>` : html`<p>The assessment found nothing to act on.</p>`}`
        : html`<div class="kpi-hero"><span class="hero hero-quiet">Not assessed</span></div><p>Saved before assessment existed. No findings are shown or inferred.</p>`}</div>
    <div class="kpi" role="group" aria-labelledby="v-status"><h2 id="v-status">Report status</h2>
      <div class="kpi-tag">${S.reportStatusTag(r.status)}</div>
      <p>The stored run status, the same one the e-mail shows. Separate from finding severity.</p></div>
    <div class="kpi" role="group" aria-labelledby="v-cov"><h2 id="v-cov">Coverage</h2>
      ${cov ? html`<div class="kpi-num">${cov.measured}<small> of ${cov.planned}</small></div><p>planned host and check pairs returned a measurement${cov.planned ? ` (${Math.round((cov.measured / cov.planned) * 100)}%)` : ""}</p>
        <div class="coverage-bar" role="img" aria-label="${covParts.filter((p) => p[1]).map((p) => `${p[1]} ${p[2]}`).join(", ")}">${covParts.filter((p) => p[1]).map((p) => S.raw(`<span class="${p[0]}" style="flex:${p[1]}"></span>`))}</div>
        <ul class="legend">${covParts.filter((p) => p[1]).map((p) => html`<li><b>${p[1]}</b> ${p[2]}</li>`)}${cov.counts.SKIPPED ? html`<li><b>${cov.counts.SKIPPED}</b> skipped by plan</li>` : ""}</ul>`
        : html`<div class="kpi-num kpi-quiet">Not recorded</div><p>Legacy reports carry no plan, so coverage can't be computed.</p>`}</div>
    <div class="kpi" role="group" aria-labelledby="v-hosts"><h2 id="v-hosts">Hosts</h2>
      <div class="kpi-num">${hostsN}</div>
      <p>${troubled.size ? html`<span class="flag">${S.plural(troubled.size, "host")} failed or did not respond</span>: ${[...troubled].sort().join(", ")}` : "Every host responded to Ansible."}</p></div>
  </div>`;

  const vs = S.visualSummary ? S.visualSummary(m, th) : { html: "", count: 0 };
  const sections = [["attention", "Requires attention", m.assessed ? total : null], ...(vs.count ? [["summary", "Visual summary", vs.count]] : []), ["results", "Results", m.checks.size], ["hosts", "Hosts", hostsN], ["coverage", "Coverage", null], ["execution", "Execution", m.runs.length]];
  shell(user, html`<a href="#/reports">Reports</a><span aria-hidden="true">/</span><span aria-current="page">${title}</span>`, html`<div class="page">
    <header class="report-head">
      <p class="kind">${kind}</p>
      <h1>${title}</h1>
      ${title !== r.title ? html`<p class="stored-title">Stored as <span class="mono">${r.title}</span></p>` : ""}
      <dl class="meta">
        <div><dt>Finished</dt><dd>${S.when(r.finished).full}</dd></div>
        <div><dt>Duration</dt><dd>${S.duration(r.started, r.finished)}</dd></div>
        <div><dt>Target</dt><dd class="mono">${r.target || "All hosts (legacy)"}</dd></div>
        <div><dt>Scope</dt><dd>${S.plural(hostsN, "host")}, ${S.plural(m.checks.size, "check")}</dd></div>
        <div class="meta-id"><dt>Report ID</dt><dd><span class="mono" title="${id}">${S.shortId(id)}</span>${copyId(id)}</dd></div>
      </dl>
    </header>
    ${!m.assessed ? html`<div class="banner banner-legacy" role="note">${S.icon("info")}<div><strong>Not assessed</strong><p>This report predates automatic assessment and is shown as recorded. Findings, severities and recommendations are not available, and none are inferred. The stored file is not rewritten.</p></div></div>` : ""}
    ${verdict}
    <nav class="sections" aria-label="Report sections"><ol>${sections.map(([k, label, n]) => html`<li><a href="#/reports/${id}" data-goto="${k}">${label}${n !== null ? html` <span class="count">${n}</span>` : ""}</a></li>`)}</ol></nav>
    <section class="block" id="attention" aria-labelledby="h-attention"><div class="block-head"><h2 id="h-attention">Requires attention</h2>
      ${m.assessed && m.findings.length ? html`<p>Findings from the saved assessment, most severe first. Each one links to the measurement it is based on. Recommendations are fixed guidance; nothing is changed automatically.</p>` : ""}</div>${attention}</section>
    ${vs.count ? html`<section class="block" id="summary" aria-labelledby="h-summary"><div class="block-head"><h2 id="h-summary">Visual summary</h2>
      <p>Charts of the recorded values. They help compare hosts and spot outliers; the evidence stays in Results below. Each chart has a data table, and selecting a mark opens its measurement.</p></div>${vs.html}</section>` : ""}
    <section class="block" id="results" aria-labelledby="h-results"><div class="block-head"><h2 id="h-results">Results by check</h2>
      <div class="block-tools"><label class="nowrap hint"><input type="checkbox" data-problems> Only checks with problems</label>${expandButtons("#results details.check", "checks")}</div>
      <p>Every recorded measurement, grouped by area. ${m.checks.size > 5 ? "This report has many checks, so only checks with a high or critical finding, an error or a missing measurement are open; every other check keeps its counts in the header and opens with a click or Expand all." : "Checks with findings or non-OK results are expanded."}</p></div>${results}</section>
    <section class="block" id="hosts" aria-labelledby="h-hosts"><div class="block-head"><h2 id="h-hosts">Hosts</h2><p>Measurement state of every planned pair: checks in rows, grouped by area, hosts in columns. Select a cell to open its measurement, or a check name to open the check.</p></div>${matrix}</section>
    <section class="block" id="coverage" aria-labelledby="h-cov"><div class="block-head"><h2 id="h-cov">Coverage</h2><p>What was planned, what was skipped and why. A skipped or missing measurement is never counted as healthy.</p></div>${coverage}</section>
    <section class="block" id="execution" aria-labelledby="h-exec"><div class="block-head"><h2 id="h-exec">Execution</h2></div>${execution}</section>
  </div>`);

  /* ---- behaviour */
  const jump = (target) => {
    const el = document.getElementById(target);
    if (!el) return;
    const tr = el.closest("tr"); if (tr && tr.hidden) revealQuiet(tr.closest("table"));
    let d = el.closest("details"); while (d) { d.open = true; d = d.parentElement.closest("details"); }
    el.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
    const row = el.closest("tr") || el;
    document.querySelectorAll(".anchor-hit").forEach((x) => x.classList.remove("anchor-hit"));
    row.classList.add("anchor-hit");
    (el.matches("section,th,div") ? el : row).setAttribute("tabindex", "-1");
    el.focus({ preventScroll: true });
  };
  currentJump = jump;
  const navLinks = [...app.querySelectorAll(".sections a")];
  const io = new IntersectionObserver((entries) => entries.forEach((en) => { if (en.isIntersecting) navLinks.forEach((l) => l.setAttribute("aria-current", String(l.dataset.goto === en.target.id))); }), { rootMargin: "-20% 0px -70% 0px" });
  sections.forEach(([k]) => io.observe(document.getElementById(k)));

  const applyFilters = () => {
    const levels = new Set([...app.querySelectorAll("[data-sev]:checked")].map((x) => x.value));
    const host = (app.querySelector("[data-host]") || {}).value || "";
    let shown = 0;
    app.querySelectorAll(".finding").forEach((d) => {
      const ok = levels.has(d.dataset.level) && (!host || d.dataset.hosts.split(" ").includes(host));
      d.hidden = !ok; if (ok) shown++;
      d.querySelectorAll("tbody tr").forEach((tr) => { tr.hidden = !!host && tr.querySelector(".host").textContent !== host && tr.querySelector(".host").textContent !== "All"; });
    });
    const out = app.querySelector("[data-findings-count]");
    if (out) out.textContent = shown === app.querySelectorAll(".finding").length ? `${S.plural(shown, "finding group")}` : `Showing ${shown} of ${S.plural(app.querySelectorAll(".finding").length, "finding group")}`;
  };
  app.querySelectorAll("[data-sev],[data-host]").forEach((x) => x.addEventListener("change", applyFilters));
  applyFilters();
  const prob = app.querySelector("[data-problems]");
  prob.addEventListener("change", () => app.querySelectorAll("#results details.check").forEach((d) => { d.hidden = prob.checked && d.dataset.problem === "no"; }));
  collapseFiltersOnPhones();
  foldQuietRows(new Set(m.findings.filter((f) => f.host && f.check).map((f) => S.anchor(f.check, f.host))));

  /* charts: mount, link marks to measurements, scope by host */
  if (S.viz) {
    S.viz.onGoto = jump;
    S.viz.mount(app);
    S.renderTiles(vs.tiles || []);
    const scope = app.querySelector("[data-scope]");
    if (scope) {
      const boxes = [...scope.querySelectorAll("[data-scope-host]")];
      const apply = () => {
        const on = boxes.filter((b) => b.checked).map((b) => b.value);
        S.scope.hosts = on.length === boxes.length ? null : new Set(on);
        S.viz.refresh(); S.renderTiles(vs.tiles || []);
        const state = S.scope.hosts ? `Showing ${on.length} of ${boxes.length} hosts: ${on.join(", ")}.` : `Showing all ${boxes.length} hosts.`;
        scope.querySelector("[data-scope-state]").textContent = state;
        app.querySelectorAll("[data-scope-note]").forEach((n) => { n.textContent = S.scopeNote(); });
        announce(state + " Charts updated; other sections unchanged.");
      };
      boxes.forEach((b) => b.addEventListener("change", () => { if (!boxes.some((x) => x.checked)) b.checked = true; apply(); }));
      scope.querySelector("[data-scope-all]").addEventListener("click", () => { boxes.forEach((b) => { b.checked = true; }); apply(); });
    }
  }
  const at = params.get("at"); if (at) setTimeout(() => jump(at), 0);
};

/* Large inventories: inside a result table with more than 12 hosts, the
 * hosts whose row is plain OK (no finding, no flagged cell) fold behind one button, so
 * the rows that need reading come first. Nothing is removed: the button
 * reveals them, Expand all does too, and a link to a folded measurement
 * reveals its table before scrolling. */
const QUIET_MIN_HOSTS = 12;
const revealQuiet = (table) => {
  if (!table) return;
  table.querySelectorAll("tr.quiet-row").forEach((tr) => { tr.hidden = false; });
  const b = table.closest(".table-wrap").nextElementSibling;
  if (b && b.matches("[data-quiet]")) b.remove();
};
const foldQuietRows = (withFindings) => app.querySelectorAll("#results .check-body table.data").forEach((t) => {
  const groups = [];
  [...t.tBodies[0].rows].forEach((tr) => { if (tr.querySelector("th.host")) groups.push([tr]); else if (groups.length) groups[groups.length - 1].push(tr); });
  if (groups.length <= QUIET_MIN_HOSTS) return;
  const quiet = groups.filter((g) => g[0].querySelector(".tag-ok") && !withFindings.has(g[0].querySelector("th.host").id) &&
    !g.some((tr) => tr.querySelector(".flag, .flag-warn, .gauge-val.warn, .gauge-val.err")));
  if (quiet.length < 6) return;
  quiet.flat().forEach((tr) => { tr.hidden = true; tr.classList.add("quiet-row"); });
  const b = document.createElement("button");
  b.type = "button"; b.className = "btn btn-quiet btn-s quiet-more"; b.dataset.quiet = "";
  b.textContent = `Show ${quiet.length} more hosts with an OK result`;
  b.addEventListener("click", () => { revealQuiet(t); announce(`${quiet.length} hosts shown`); });
  t.closest(".table-wrap").after(b);
});

/* Filters fold away on narrow screens so results come first. */
const collapseFiltersOnPhones = () => {
  if (matchMedia("(max-width: 720px)").matches) app.querySelectorAll("[data-collapsible-filters]").forEach((d) => { d.open = false; });
};

/* ------------------------------------------------------------ global actions */
const announce = (text) => { let el = document.getElementById("announcer"); if (!el) { el = document.createElement("p"); el.id = "announcer"; el.className = "visually-hidden"; el.setAttribute("aria-live", "polite"); document.body.append(el); } el.textContent = ""; setTimeout(() => { el.textContent = text; }, 30); };
document.addEventListener("click", (e) => {
  const x = e.target.closest("[data-expand]");
  if (x) { const open = x.dataset.open === "1"; app.querySelectorAll(x.dataset.expand).forEach((d) => { if (!d.hidden) d.open = open; if (open) d.querySelectorAll("table.data").forEach(revealQuiet); }); announce(open ? "Expanded" : "Collapsed"); return; }
  const a = e.target.closest("[data-action]");
  const g = e.target.closest("[data-goto]");
  if (g && currentJump) { e.preventDefault(); currentJump(g.dataset.goto); return; }
  if (!a) {
    const skip = e.target.closest("[data-skip]");
    if (skip) { e.preventDefault(); document.getElementById("main").focus(); }
    return;
  }
  if (a.dataset.action === "theme") {
    theme.set(theme.current() === "dark" ? "light" : "dark");
    document.querySelectorAll("[data-action=theme]").forEach((b) => { b.outerHTML = themeButton().v; });
    document.querySelector("[data-action=theme]").focus();
    if (S.viz) S.viz.refresh();
  }
  if (a.dataset.action === "copy") {
    const done = (ok) => { a.textContent = ok ? "Copied" : "Copy failed"; announce(ok ? "Full report ID copied" : "Copy failed. The full ID is in the tooltip."); setTimeout(() => { a.textContent = "Copy ID"; }, 2000); };
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(a.dataset.copy).then(() => done(true), () => done(false));
    else done(false);
  }
  if (a.dataset.action === "signout") { session.clear(); go("/login?error=signed_out"); }
});
render();
})();
