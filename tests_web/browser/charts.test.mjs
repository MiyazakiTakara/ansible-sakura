// Browser tests of the interactive charts and report tools (issue #41, stage 9).
//
//   SAKURA_PYTHON=<viewer venv python> npm test
//
// The charts enhance figures that are complete without JavaScript. These tests draw every
// chart of the 39 reports in both themes, and check tooltips, keyboard reading, links to the
// measurement, host and finding filters, Expand all / Collapse all, Copy ID, resizing,
// theme changes on drawn charts, disposal, CSP, escaping and the cost of the 40-host reports.
import { test, before, after, describe } from "node:test";
import assert from "node:assert/strict";
import { readdirSync } from "node:fs";
import { join } from "node:path";
import { ROOT, axe, overflow, preview, session } from "./helpers.mjs";

const FIXTURES = join(ROOT, "design", "sakura-reports", "fixtures");
const ids = (folder) => readdirSync(join(FIXTURES, folder)).filter((f) => f.endsWith(".json")).map((f) => f.slice(0, -5)).sort();
const ALL = [...ids("reports"), ...ids("scale")];
const COMPREHENSIVE = "20261214T054005-550c618a9261";
const UPDATES = "20261212T060755-e6e92a8161e5";
const MAINTENANCE = "20261211T210840-68fdf42a2a15";
const SCALE_COMPREHENSIVE = "20261214T041831-d8bf9711699c";
const MEMORY = 'figure.viz:has(.viz-title:text-is("Which hosts use the most memory?"))';

/* CSP violations are reported to the page; collect them from the first script on. */
async function watchCsp(context) {
  await context.addInitScript(() => {
    window.__csp = [];
    document.addEventListener("securitypolicyviolation", (e) => window.__csp.push(`${e.violatedDirective} ${e.blockedURI} ${e.sample || ""}`));
  });
}
const stats = (page) => page.evaluate(() => window.SakuraCharts.stats());
/* Scroll the whole page so every chart in an open group has been on screen once. */
async function visitAll(page) {
  await page.evaluate(async () => {
    const frame = () => new Promise((ok) => requestAnimationFrame(() => setTimeout(ok, 16)));
    for (let y = 0; y <= document.documentElement.scrollHeight; y += Math.max(300, window.innerHeight / 2)) {
      window.scrollTo(0, y);
      await frame();
    }
    await frame();
    window.scrollTo(0, 0);
  });
}
async function expandSummary(page) {
  const button = page.locator('#summary [data-expand-group] button[data-open="1"]');
  if (await button.count()) await button.click();
}
const tipText = (page) => page.evaluate(() => {
  const tips = [...document.querySelectorAll(".viz-tip")].filter((t) => getComputedStyle(t).display !== "none" && getComputedStyle(t).visibility !== "hidden" && t.textContent.trim());
  return tips.map((t) => t.textContent.replace(/\s+/g, " ").trim()).join(" | ");
});
const cssVar = (page, name) => page.evaluate((n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim(), name);

describe("interactive charts", () => {
  const server = preview("--reports", "fixtures", "--scale");
  before(() => server.ready);
  after(() => server.stop());

  for (const scheme of ["light", "dark"]) {
    test(`all ${ALL.length} reports draw every chart once open, ${scheme}: no CSP violation, script error or overflow`, async () => {
      assert.equal(ALL.length, 39);
      const { context, page, problems, foreign } = await session(server, { colorScheme: scheme });
      await watchCsp(context);
      let drawn = 0;
      for (const id of ALL) {
        await page.goto(`${server.url}/reports/${id}`);
        const figures = await page.locator("figure.viz[data-chart]").count();
        await expandSummary(page);
        await visitAll(page);
        const s = await stats(page);
        assert.equal(s.figures, figures, `${id}: every spec was read`);
        assert.equal(s.failed, 0, `${id}: no chart fell back to the static figure`);
        assert.equal(s.live, figures, `${id}: every chart in an open group was drawn`);
        assert.equal(await page.locator(".viz-plot svg").count(), figures, `${id}: one drawing per chart`);
        assert.equal(await page.locator("figure.viz.has-chart .viz-static:visible").count(), 0, `${id}: static bars hidden`);
        assert.deepEqual(await page.evaluate(() => window.__csp), [], `${id}: CSP violations`);
        assert.ok((await overflow(page)) <= 0, `${id}: horizontal overflow`);
        drawn += figures;
      }
      assert.ok(drawn > 300, `${drawn} charts drawn`);
      assert.deepEqual(problems, []);
      assert.deepEqual(foreign, []);
      await context.close();
    });
  }

  test("tooltips give the exact value with its unit; a click opens the measurement", async () => {
    const { context, page, problems } = await session(server);
    await page.goto(`${server.url}/reports/${COMPREHENSIVE}`);
    await expandSummary(page);
    const figure = page.locator(MEMORY);
    await figure.scrollIntoViewIfNeeded();
    await page.waitForFunction((sel) => document.querySelector(sel.replace(/:has\(.*\)$/, "")) && window.SakuraCharts.stats().live > 0, MEMORY);
    const warn = await cssVar(page, "--viz-warn");
    const bar = figure.locator(`.viz-plot svg path[fill="${warn}" i]`).first();
    const box = await bar.boundingBox();
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.waitForTimeout(100);
    const tip = await tipText(page);
    assert.match(tip, /88\.6%/);
    assert.match(tip, /db-01/);
    assert.match(tip, /Select to open the measurement/);
    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
    await page.waitForFunction(() => location.hash === "#m-diagnostyka-rozszerzona--db-01");
    const target = await page.evaluate(() => {
      const t = document.getElementById("m-diagnostyka-rozszerzona--db-01");
      const closed = [];
      for (let n = t; n; n = n.parentElement) if (n.tagName === "DETAILS" && !n.open) closed.push(n.id);
      const r = t.getBoundingClientRect();
      return { closed, focused: document.activeElement === t, inView: r.top >= 0 && r.top < innerHeight };
    });
    assert.deepEqual(target, { closed: [], focused: true, inView: true });
    assert.deepEqual(problems, []);
    await context.close();
  });

  test("keyboard: Tab reaches a chart, arrows read every value, Enter opens it, Escape clears", async () => {
    const { context, page, problems } = await session(server);
    await page.goto(`${server.url}/reports/${COMPREHENSIVE}`);
    await expandSummary(page);
    const plot = page.locator(`${MEMORY} .viz-plot`);
    await plot.scrollIntoViewIfNeeded();
    await page.waitForTimeout(150);
    await plot.focus();
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Tab");  // reached by the keyboard, so the focus ring shows
    assert.equal(await plot.evaluate((el) => el === document.activeElement), true);
    const ring = await plot.evaluate((el) => getComputedStyle(el).outlineStyle);
    assert.equal(ring, "solid", "visible focus");
    const label = await plot.getAttribute("aria-label");
    assert.match(label, /Which hosts use the most memory\?/);
    assert.match(label, /arrow keys/);
    const live = page.locator(`${MEMORY} [aria-live="polite"]`);
    await page.keyboard.press("ArrowDown");
    assert.equal(await live.textContent(), "1 of 6. db-01: 88.6%. Press Enter to open the measurement.");
    assert.match(await tipText(page), /88\.6%/);
    await page.keyboard.press("End");
    assert.match(await live.textContent(), /^6 of 6\. mail-01: 41\.0%/);
    await page.keyboard.press("ArrowDown");
    assert.match(await live.textContent(), /^1 of 6\./, "wraps around");
    await page.keyboard.press("Escape");
    assert.equal(await live.textContent(), "");
    await page.keyboard.press("Home");
    await page.keyboard.press("Enter");
    await page.waitForFunction(() => location.hash === "#m-diagnostyka-rozszerzona--db-01");
    assert.equal(await page.evaluate(() => document.activeElement.id), "m-diagnostyka-rozszerzona--db-01");
    assert.deepEqual(problems, []);
    await context.close();
  });

  test("a theme change redraws charts already on screen with the new tokens", async () => {
    const { context, page, problems } = await session(server, { colorScheme: "light" });
    await page.goto(`${server.url}/reports/${COMPREHENSIVE}`);
    await expandSummary(page);
    await page.locator(MEMORY).scrollIntoViewIfNeeded();
    await page.waitForTimeout(150);
    const fills = () => page.locator(`${MEMORY} .viz-plot svg`).evaluate((svg) => [...svg.querySelectorAll("path, text")]
      .map((n) => n.getAttribute("fill")).filter(Boolean));
    const lightWarn = await cssVar(page, "--viz-warn");
    const lightInk2 = await cssVar(page, "--ink-2");
    assert.ok((await fills()).some((f) => f.toLowerCase() === lightWarn.toLowerCase()));
    const toggle = page.locator("[data-theme-toggle]");
    for (let i = 0; i < 3 && (await page.evaluate(() => document.documentElement.getAttribute("data-theme"))) !== "dark"; i++) await toggle.click();
    await page.waitForTimeout(100);
    const darkWarn = await cssVar(page, "--viz-warn");
    const darkInk2 = await cssVar(page, "--ink-2");
    assert.notEqual(darkWarn.toLowerCase(), lightWarn.toLowerCase());
    const after = (await fills()).map((f) => f.toLowerCase());
    assert.ok(after.includes(darkWarn.toLowerCase()), "bar in the dark warning colour");
    assert.ok(after.includes(darkInk2.toLowerCase()), "axis labels in the dark secondary ink");
    assert.ok(!after.includes(lightWarn.toLowerCase()) && !after.includes(lightInk2.toLowerCase()), "no light colour left");
    assert.deepEqual(problems, []);
    await context.close();
  });

  test("host filter: charts and their tables follow, the rest of the page does not; repeated changes stay bounded", async () => {
    const { context, page, problems } = await session(server);
    await watchCsp(context);
    await page.goto(`${server.url}/reports/${COMPREHENSIVE}`);
    await expandSummary(page);
    await visitAll(page);
    const filter = page.locator("[data-host-filter]");
    assert.ok(await filter.isVisible());
    const before = await stats(page);
    const resultsRows = await page.locator("#results tbody tr").count();
    await filter.locator('label.chip:has(input[value="db-01"])').click();
    const scope = await page.locator("[data-host-scope]").textContent();
    assert.match(scope, /^Showing 5 of 6 hosts: mail-01, mon-01, ol-app-01, web-01, web-02\./);
    assert.match(scope, /Charts updated; other sections unchanged\./);
    assert.equal(await page.locator("#vg-resources [data-group-scope]").textContent(), "5 of 6 hosts");
    // The memory chart reads five values; its data table hides db-01 and keeps the others.
    const plot = page.locator(`${MEMORY} .viz-plot`);
    await plot.focus();
    await page.keyboard.press("ArrowDown");
    assert.match(await page.locator(`${MEMORY} [aria-live="polite"]`).textContent(), /^1 of 5\. mon-01: 72\.9%/);
    const hidden = await page.locator(`${MEMORY} table.data tbody tr`).evaluateAll((rows) => rows.filter((r) => r.hidden).map((r) => r.cells[0].textContent.trim()));
    assert.deepEqual(hidden, ["db-01"]);
    assert.match(await page.locator(`${MEMORY} .chart-scope`).textContent(), /Selected hosts: 5 of 6 in this chart\./);
    // Findings, Results and the other sections never change with the chart filter.
    assert.equal(await page.locator("#results tbody tr").count(), resultsRows);
    assert.equal(await page.locator("#attention details.finding[hidden]").count(), 0);
    // The execution timeline is outside Visual summary: it keeps every run and gets no filter note.
    assert.equal(await page.locator("#execution .chart-scope:visible").count(), 0);
    // Repeated changes: no error, no growth in drawings or live charts.
    const chips = filter.locator("label.chip");
    const n = await chips.count();
    for (let i = 0; i < 40; i++) await chips.nth((i * 7) % n).click();
    await filter.locator("[data-all-hosts]").click();
    const after = await stats(page);
    assert.equal(after.live, before.live);
    assert.equal(await page.locator(".viz-plot svg").count(), before.live);
    assert.match(await page.locator("[data-host-scope]").textContent(), /^Showing all 6 hosts\./);
    assert.equal(await page.locator("#summary table.data tbody tr[hidden]").count(), 0);
    // One host always stays selected.
    for (let i = 1; i < n; i++) await chips.nth(i).click();
    await chips.nth(0).click();
    assert.equal(await filter.locator("input:checked").count(), 1);
    assert.match(await page.locator("[data-host-scope]").textContent(), /At least one host stays selected/);
    assert.deepEqual(await page.evaluate(() => window.__csp), []);
    assert.deepEqual(problems, []);
    await context.close();
  });

  test("a chart that a host filter empties says so instead of drawing zero", async () => {
    const { context, page, problems } = await session(server);
    await page.goto(`${server.url}/reports/${UPDATES}`);
    await expandSummary(page);
    await visitAll(page);
    const held = page.locator('figure.viz:has(.viz-title:text-is("Are any candidates held?"))');
    const filter = page.locator("[data-host-filter]");
    const chips = await filter.locator("input[data-chart-host]").evaluateAll((xs) => xs.map((x) => x.value));
    // Keep a single host that is not in the held chart.
    const keep = chips.find((h) => h === "ol-app-01") || chips[chips.length - 1];
    for (const h of chips) if (h !== keep) await filter.locator(`label.chip:has(input[value="${h}"])`).click();
    assert.ok(await held.locator("p.hint:text-is('No values for the selected hosts. Choose more hosts, or All hosts.')").isVisible());
    assert.equal(await held.locator(".viz-plot").isVisible(), false);
    assert.deepEqual(problems, []);
    await context.close();
  });

  test("findings filter, Expand all and Collapse all; closing a group disposes its charts", async () => {
    const { context, page, problems } = await session(server);
    await page.goto(`${server.url}/reports/${COMPREHENSIVE}`);
    const groups = page.locator("#attention details.finding");
    const total = await groups.count();
    const box = page.locator("[data-finding-filters]");
    assert.ok(await box.isVisible());
    await box.locator('label.chip:has(input[value="high"])').click();
    const high = await page.locator('#attention details.finding[data-level="high"]').count();
    assert.equal(await page.locator("#attention details.finding:not([hidden])").count(), total - high);
    assert.match(await page.locator("[data-findings-count]").textContent(), new RegExp(`^Showing ${total - high} of ${total} finding groups\\.`));
    await box.locator("#f-host").selectOption("mon-01");
    const shown = await page.locator("#attention details.finding:not([hidden])").evaluateAll((ds) => ds.map((d) => d.dataset.hosts));
    assert.ok(shown.length > 0 && shown.every((h) => h.split(" ").includes("mon-01")));
    await page.locator('#attention [data-expand-group] button[data-open="1"]').click();
    assert.equal(await page.locator("#attention details.finding:not([hidden]):not([open])").count(), 0);
    assert.equal(await page.locator("#attention details.finding[hidden][open]").count(), 0, "filtered groups stay closed");
    await page.locator('#attention [data-expand-group] button[data-open="0"]').click();
    assert.equal(await page.locator("#attention details.finding[open]").count(), 0);
    // Checks.
    await page.locator('#results [data-expand-group] button[data-open="1"]').click();
    assert.equal(await page.locator("#results details.check:not([open])").count(), 0);
    await page.locator('#results [data-expand-group] button[data-open="0"]').click();
    assert.equal(await page.locator("#results details.check[open]").count(), 0);
    // Chart groups: closing disposes every chart in them; opening draws them again.
    await expandSummary(page);
    await visitAll(page);
    const open = await stats(page);
    assert.equal(open.live, open.figures);
    await page.locator('#summary [data-expand-group] button[data-open="0"]').click();
    await page.waitForFunction(() => !document.querySelector("#summary .viz-plot svg"));
    const closed = await stats(page);
    const outside = await page.locator("figure.viz[data-chart]:not(#summary figure)").count();
    assert.equal(closed.live, outside, "only charts outside the groups stay");
    assert.equal(await page.locator("#summary .viz-plot svg").count(), 0);
    for (let i = 0; i < 10; i++) {
      await page.locator('#summary [data-expand-group] button[data-open="1"]').click();
      await page.locator('#summary [data-expand-group] button[data-open="0"]').click();
    }
    await expandSummary(page);
    await visitAll(page);
    assert.equal((await stats(page)).live, open.figures);
    assert.equal(await page.locator(".viz-plot svg").count(), open.figures);
    assert.deepEqual(problems, []);
    await context.close();
  });

  test("Copy ID puts the full report ID on the clipboard", async () => {
    const { context, page, problems } = await session(server);
    await context.grantPermissions(["clipboard-read", "clipboard-write"], { origin: server.url });
    await page.goto(`${server.url}/reports/${COMPREHENSIVE}`);
    const button = page.locator("button[data-copy]");
    assert.ok(await button.isVisible());
    assert.equal(await button.getAttribute("aria-label"), `Copy ID: the full report ID ${COMPREHENSIVE}`);
    await button.click();
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), COMPREHENSIVE);
    assert.equal(await button.textContent(), "Copied");
    await page.waitForFunction(() => [...document.querySelectorAll('[role="status"]')].some((s) => s.textContent === "Full report ID copied."));
    assert.deepEqual(problems, []);
    await context.close();
  });

  test("charts follow the width of their card: window resizing and the phone breakpoint", async () => {
    const { context, page, problems } = await session(server);
    await page.goto(`${server.url}/reports/${COMPREHENSIVE}`);
    await expandSummary(page);
    const plot = page.locator(`${MEMORY} .viz-plot`);
    await plot.scrollIntoViewIfNeeded();
    await page.waitForTimeout(150);
    const widths = async () => plot.evaluate((el) => [el.clientWidth, el.querySelector("svg").getBoundingClientRect().width]);
    for (const width of [1440, 1024, 800, 390, 320, 1280]) {
      await page.setViewportSize({ width, height: 900 });
      await page.waitForTimeout(200);
      const [box, svg] = await widths();
      assert.ok(Math.abs(box - svg) <= 2, `${width}px: drawing ${svg} in a ${box} card`);
      assert.ok((await overflow(page)) <= 0, `${width}px: overflow`);
    }
    assert.deepEqual(problems, []);
    await context.close();
  });

  test("hostile text in chart data stays text in tooltips, labels and the live region", async () => {
    const { context, page, problems } = await session(server);
    await watchCsp(context);
    const HOSTILE = '<img src=x onerror="window.__xss=1">"\'&amp;';
    await page.route(`${server.url}/reports/${COMPREHENSIVE}`, async (route) => {
      const response = await route.fetch();
      let body = await response.text();
      body = body.replace(/(<script type="application\/json" data-chart-spec>)(.*?)(<\/script>)/gs, (_, a, json, b) => {
        const spec = JSON.parse(json);
        const poison = (v) => (Array.isArray(v) ? v.map(poison) : v && typeof v === "object"
          ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, ["label", "name", "text", "summary", "when", "atext", "btext"].includes(k) && typeof x === "string" ? x + HOSTILE : poison(x)]))
          : v);
        return a + JSON.stringify(poison(spec)).replace(/</g, "\\u003c").replace(/>/g, "\\u003e").replace(/&/g, "\\u0026") + b;
      });
      await route.fulfill({ response, body });
    });
    await page.goto(`${server.url}/reports/${COMPREHENSIVE}`);
    await expandSummary(page);
    await visitAll(page);
    for (const plot of await page.locator(".viz-plot").all()) {
      await plot.scrollIntoViewIfNeeded();
      await plot.focus();
      await page.keyboard.press("ArrowDown");
      await page.keyboard.press("ArrowDown");
    }
    const found = await page.evaluate(() => ({
      xss: window.__xss, images: document.querySelectorAll(".viz-plot img, .viz-tip img, figure img").length,
      live: [...document.querySelectorAll('figure [aria-live="polite"]')].some((p) => p.textContent.includes("<img src=x")),
      tip: [...document.querySelectorAll(".viz-tip")].some((t) => t.textContent.includes("<img src=x")),
    }));
    assert.deepEqual(found, { xss: undefined, images: 0, live: true, tip: true });
    assert.deepEqual(await page.evaluate(() => window.__csp), []);
    assert.deepEqual(problems, []);
    await context.close();
  });

  test("without JavaScript: static bars, data tables and notes; no tool is shown", async () => {
    const { context, page } = await session(server, { javaScriptEnabled: false });
    await page.goto(`${server.url}/reports/${COMPREHENSIVE}`);
    assert.equal(await page.locator(".viz-plot").count(), 0);
    assert.ok(await page.locator("#vg-findings .viz-static").first().isVisible());
    for (const tool of ["[data-host-filter]", "[data-finding-filters]", "[data-expand-group]", "button[data-copy]"]) {
      assert.equal(await page.locator(`${tool}:visible`).count(), 0, tool);
    }
    assert.ok(await page.locator(`#report-id:text-is("${COMPREHENSIVE}")`).isVisible());
    await context.close();
  });

  for (const scheme of ["light", "dark"]) {
    test(`axe-core with charts drawn, filters narrowed and a tooltip open: ${scheme}`, async () => {
      for (const [width, height] of [[1440, 900], [390, 844]]) {
        const { context, page, problems } = await session(server, { colorScheme: scheme, viewport: { width, height } });
        for (const id of [COMPREHENSIVE, UPDATES, MAINTENANCE]) {
          await page.goto(`${server.url}/reports/${id}`);
          await expandSummary(page);
          await visitAll(page);
          if (await page.locator("[data-host-filter]").count()) await page.locator("[data-host-filter] label.chip").first().click();
          const plot = page.locator(".viz-plot").first();
          await plot.focus();
          await page.keyboard.press("ArrowDown");
          await axe(page, `${scheme} ${width} ${id}`);
        }
        assert.deepEqual(problems, []);
        await context.close();
      }
    });
  }

  test("40-host report: lazy start, bounded work and memory over repeated use", async () => {
    const { context, page, problems } = await session(server);
    const cdp = await context.newCDPSession(page);
    await page.goto(`${server.url}/reports/${SCALE_COMPREHENSIVE}`);
    const atLoad = await page.evaluate(() => {
      const nav = performance.getEntriesByType("navigation")[0];
      return { ...window.SakuraCharts.stats(), ready: nav.domContentLoadedEventEnd, loaded: nav.loadEventEnd };
    });
    assert.ok(atLoad.live < atLoad.figures, `lazy start: ${atLoad.live} of ${atLoad.figures} drawn at load`);
    assert.ok(atLoad.loaded < 4000, `load event at ${Math.round(atLoad.loaded)} ms`);
    await page.evaluate(() => {
      window.__long = 0;
      new PerformanceObserver((list) => list.getEntries().forEach((e) => { window.__long = Math.max(window.__long, e.duration); }))
        .observe({ type: "longtask", buffered: false });
    });
    const t0 = Date.now();
    await expandSummary(page);
    await visitAll(page);
    const opened = Date.now() - t0;
    assert.equal((await stats(page)).live, atLoad.figures);
    const heap = async () => { await cdp.send("HeapProfiler.collectGarbage"); return (await cdp.send("Runtime.getHeapUsage")).usedSize; };
    const start = await heap();
    const chips = page.locator("[data-host-filter] label.chip");
    await page.locator("[data-host-filter] summary").click();  // more than 12 hosts: behind "Choose hosts"
    for (let round = 0; round < 3; round++) {
      for (let i = 0; i < 12; i++) await chips.nth(i * 3).click();
      await page.locator("[data-all-hosts]").click();
      await page.locator('#summary [data-expand-group] button[data-open="0"]').click();
      await expandSummary(page);
      await visitAll(page);
    }
    const end = await heap();
    const s = await stats(page);
    assert.equal(s.live, atLoad.figures);
    assert.equal(await page.locator(".viz-plot svg").count(), atLoad.figures);
    const longest = await page.evaluate(() => window.__long);
    console.log(`  40-host report: ${atLoad.figures} charts, ${atLoad.live} drawn at load, load event ${Math.round(atLoad.loaded)} ms,`
      + ` all groups drawn in ${opened} ms, longest task ${Math.round(longest)} ms, heap ${(start / 1e6).toFixed(1)} -> ${(end / 1e6).toFixed(1)} MB`);
    assert.ok(end - start < 15e6, `heap grew by ${((end - start) / 1e6).toFixed(1)} MB over repeated use`);
    assert.ok(longest < 1500, `longest task ${Math.round(longest)} ms`);
    assert.deepEqual(problems, []);
    await context.close();
  });
});
