// Browser tests of the report page (issue #41, stage 8).
//
//   SAKURA_PYTHON=<viewer venv python> npm test
//
// The preview publishes the 37 review fixtures and the two 40-host scale reports.
// The whole report is server-rendered: every check works without JavaScript.
import { test, before, after, describe } from "node:test";
import assert from "node:assert/strict";
import { readdirSync } from "node:fs";
import { join } from "node:path";
import { ARTIFACTS, DARK_PAGE, LIGHT_PAGE, ROOT, axe, background, measure, overflow, preview, prototypePage,
  session } from "./helpers.mjs";

const FIXTURES = join(ROOT, "design", "sakura-reports", "fixtures");
const ids = (folder) => readdirSync(join(FIXTURES, folder)).filter((f) => f.endsWith(".json")).map((f) => f.slice(0, -5)).sort();
const ALL = [...ids("reports"), ...ids("scale")];
const COMPREHENSIVE = "20261214T054005-550c618a9261";
const SCALE_SECURITY = "20261213T210450-acabd8b6fdbe";
const SCALE_COMPREHENSIVE = "20261214T041831-d8bf9711699c";
const REVIEWED = {
  comprehensive: COMPREHENSIVE, security: "20261213T190900-fe1b3b106980", updates: "20261212T060755-e6e92a8161e5",
  maintenance: "20261210T210650-e57b93f3cfc7", "timed-out": "20261209T054615-c7fd02635545",
  clean: "20261208T053128-bd669946d722", legacy: "20261102T053210-a95d3fc31a98", tls: "20261211T054540-62b8e9f0fcf8",
  backup: "20261208T232020-d6dcff72b36b", "maintenance-measured": "20261211T210840-68fdf42a2a15",
  "scale-security": SCALE_SECURITY, "scale-comprehensive": SCALE_COMPREHENSIVE,
};
const openAll = (page) => page.evaluate(() => document.querySelectorAll("details").forEach((d) => { d.open = true; }));

describe("report page", () => {
  const server = preview("--reports", "fixtures", "--scale");
  before(() => server.ready);
  after(() => server.stop());

  test(`all ${ALL.length} reports load with every section, no console problems, no foreign requests`, async () => {
    assert.equal(ALL.length, 39);
    const { context, page, problems, foreign } = await session(server);
    for (const id of ALL) {
      const response = await page.goto(`${server.url}/reports/${id}`);
      assert.equal(response.status(), 200, id);
      for (const section of ["attention", "results", "hosts", "coverage", "execution"]) {
        assert.equal(await page.locator(`#${section}`).count(), 1, `${id}: #${section}`);
      }
      const dangling = await page.evaluate(() => [...document.querySelectorAll('a[href^="#"]')]
        .map((a) => a.getAttribute("href").slice(1)).filter((h) => h && !document.getElementById(h)));
      assert.deepEqual(dangling, [], `${id}: in-page links without a target`);
      assert.ok((await overflow(page)) <= 0, `${id}: horizontal overflow`);
    }
    assert.deepEqual(problems, []);
    assert.deepEqual(foreign, []);
    await context.close();
  });

  for (const scheme of ["light", "dark"]) {
    for (const [width, height] of [[1440, 900], [768, 1024], [390, 844], [320, 640]]) {
      const reports = width === 1440 || width === 390 ? Object.entries(REVIEWED)
        : [["comprehensive", COMPREHENSIVE], ["scale-security", SCALE_SECURITY]];
      test(`axe-core, no overflow, all groups open: ${scheme} ${width}px`, async () => {
        const { context, page, problems } = await session(server, { colorScheme: scheme, viewport: { width, height } });
        for (const [name, id] of reports) {
          await page.goto(`${server.url}/reports/${id}`);
          assert.equal(await background(page), scheme === "dark" ? DARK_PAGE : LIGHT_PAGE);
          await openAll(page);
          assert.ok((await overflow(page)) <= 0, `horizontal overflow on ${name}`);
          await axe(page, `${scheme} ${width} ${name}`);
        }
        assert.deepEqual(problems, []);
        await context.close();
      });
    }
  }

  test("works without JavaScript: every section, data tables, folded hosts and fragment links", async () => {
    const { context, page, problems } = await session(server, { javaScriptEnabled: false });
    await page.goto(`${server.url}/reports/${COMPREHENSIVE}`);
    // Chart data is JSON in data blocks, which the browser never runs; there is no inline code.
    assert.equal(await page.locator('script:not([src]):not([type="application/json"])').count(), 0);
    assert.ok(await page.locator('script[type="application/json"][data-chart-spec]').count() > 0);
    assert.equal(await page.locator("canvas").count(), 0);
    // Every chart has its data table in the markup; closed groups open by their summary.
    const figures = await page.locator(".viz").count();
    assert.ok(figures >= 15, `${figures} figures`);
    assert.equal(await page.locator(".viz table.data").count(), figures);
    const group = page.locator("details.viz-group").last();
    await group.locator(":scope > summary").click();
    assert.equal(await group.evaluate((d) => d.open), true);
    // A link from Requires attention opens the measurement inside its closed check.
    const link = page.locator("#attention details.finding").first().locator(".affected a[href^=\"#\"]").first();
    const target = (await link.getAttribute("href")).slice(1);
    await page.locator("#attention details.finding").first().locator(":scope > summary").click();
    await link.click();
    await page.waitForFunction((t) => location.hash === "#" + t, target);
    assert.equal(await page.locator(`[id="${target}"]`).isVisible(), true);
    // A folded quiet host (scale report) is reachable from the hosts matrix.
    await page.goto(`${server.url}/reports/${SCALE_SECURITY}`);
    const folded = await page.locator("details.quiet-fold th.host[id]").first().getAttribute("id");
    await page.goto(`${server.url}/reports/${SCALE_SECURITY}#${folded}`);
    await page.waitForTimeout(200);
    assert.equal(await page.locator(`[id="${folded}"]`).isVisible(), true, "Chromium opens <details> on fragment navigation");
    await page.screenshot({ path: join(ARTIFACTS, "report-nojs-1440.png") });
    assert.deepEqual(problems, []);
    await context.close();
  });

  test("with JavaScript: a hash change opens the closed groups around its target", async () => {
    const { context, page } = await session(server);
    await page.goto(`${server.url}/reports/${SCALE_COMPREHENSIVE}`);
    const folded = await page.locator("details.quiet-fold th.host[id]").first().getAttribute("id");
    await page.evaluate((h) => { location.hash = h; }, folded);
    await page.waitForFunction((h) => {
      const t = document.getElementById(h);
      let d = t.closest("details");
      while (d) { if (!d.open) return false; d = d.parentElement.closest("details"); }
      return true;
    }, folded);
    assert.equal(await page.locator(`[id="${folded}"]`).isVisible(), true);
    await context.close();
  });

  test("phone: wide tables keep every column, the host in view and a readable caption", async () => {
    for (const scheme of ["light", "dark"]) {
      const { context, page } = await session(server, { colorScheme: scheme, viewport: { width: 390, height: 844 } });
      for (const rid of [COMPREHENSIVE, SCALE_COMPREHENSIVE]) {
        await page.goto(`${server.url}/reports/${rid}`);
        await openAll(page);
        const report = await page.evaluate(() => {
          const out = [];
          for (const wrap of document.querySelectorAll(".check-body .table-wrap")) {
            const table = wrap.querySelector("table.data");
            const host = table.querySelector("tbody th.host");
            const columns = table.querySelectorAll("thead th").length;
            if (!host || wrap.scrollWidth <= wrap.clientWidth + 1) continue;
            const before = host.getBoundingClientRect().left;
            wrap.scrollLeft = wrap.scrollWidth;
            const after = host.getBoundingClientRect().left;
            const cap = table.querySelector("caption .cap");
            const hint = wrap.previousElementSibling;
            out.push({
              columns, cells: table.querySelectorAll("thead th").length,
              hostStays: Math.abs(after - before) < 1 && after >= wrap.getBoundingClientRect().left - 1,
              hostVisible: host.getBoundingClientRect().width > 20,
              capFits: !cap || cap.getBoundingClientRect().right <= window.innerWidth,
              hint: hint?.classList.contains("scroll-hint") ? getComputedStyle(hint).display !== "none" && hint.textContent : "",
              shade: getComputedStyle(wrap).backgroundImage.includes("gradient"),
            });
            wrap.scrollLeft = 0;
          }
          return out;
        });
        assert.ok(report.length > 0, `${rid}: a wide table to check`);
        for (const t of report) {
          assert.equal(t.hostStays && t.hostVisible, true, `${scheme} ${rid}: the host column stays in view`);
          assert.equal(t.capFits, true, `${scheme} ${rid}: the caption fits the screen`);
          assert.equal(t.shade, true, `${scheme} ${rid}: an edge shade shows more columns`);
          if (t.columns > 4) assert.match(t.hint, new RegExp(`^${t.columns} columns`), `${scheme} ${rid}: hint`);
        }
        assert.ok(await overflow(page) <= 1, `${scheme} ${rid}: no page overflow`);
      }
      await axe(page, `phone tables, ${scheme}`);
      await context.close();
    }
    const wide = await session(server);
    await wide.page.goto(`${server.url}/reports/${COMPREHENSIVE}`);
    assert.equal(await wide.page.locator(".scroll-hint").first().isVisible(), false, "no hint on a wide screen");
    await wide.context.close();
  });

  test("keyboard: skip link, section links, disclosures and visible focus", async () => {
    const { context, page } = await session(server);
    await page.goto(`${server.url}/reports/${COMPREHENSIVE}`);
    await page.keyboard.press("Tab");
    assert.equal(await page.evaluate(() => document.activeElement.textContent.trim()), "Skip to content");
    const seen = [];
    for (let i = 0; i < 14; i++) {
      await page.keyboard.press("Tab");
      seen.push(await page.evaluate(() => {
        const e = document.activeElement;
        return { text: (e.getAttribute("aria-label") || e.textContent).trim().replace(/\s+/g, " ").slice(0, 30),
          tag: e.tagName, outline: getComputedStyle(e).outlineStyle };
      }));
    }
    const texts = seen.map((s) => s.text);
    const at = texts.findIndex((t) => t.startsWith("Requires attention"));
    assert.ok(at >= 0, texts.join(" > "));
    assert.ok(texts.findIndex((t) => t.startsWith("Execution")) > at, "section links in visual order");
    assert.ok(seen.every((s) => s.outline !== "none"), JSON.stringify(seen));
    // Enter on a finding's summary opens it; the section link moves focus to the section.
    const summary = seen.findIndex((s) => s.tag === "SUMMARY");
    if (summary >= 0) {
      const before = await page.evaluate(() => document.activeElement.parentElement.open);
      await page.keyboard.press("Enter");
      assert.notEqual(await page.evaluate(() => document.activeElement.parentElement.open), before);
    }
    await page.locator('nav.sections a[href="#hosts"]').focus();
    await page.keyboard.press("Enter");
    await page.waitForFunction(() => location.hash === "#hosts");
    assert.ok(await page.evaluate(() => document.getElementById("hosts").getBoundingClientRect().top < 200));
    await context.close();
  });

  test("security: CSP, headers, no inline style or script, escaped report text", async () => {
    const { context, page } = await session(server);
    const response = await page.goto(`${server.url}/reports/${COMPREHENSIVE}`);
    const headers = response.headers();
    assert.match(headers["content-security-policy"], /script-src 'self'/);
    assert.match(headers["content-security-policy"], /style-src 'self'/);
    assert.equal(headers["cache-control"], "no-store");
    assert.equal(headers["x-frame-options"], "DENY");
    // Chart data is JSON in data blocks, which the browser never runs; there is no inline code.
    assert.equal(await page.locator('script:not([src]):not([type="application/json"])').count(), 0);
    assert.ok(await page.locator('script[type="application/json"][data-chart-spec]').count() > 0);
    assert.equal(await page.locator("[style]").count(), 0);
    const missing = await page.goto(`${server.url}/reports/20261214T054005-000000000000`);
    assert.equal(missing.status(), 404);
    await context.close();
  });

  test("matches the approved prototype's report components", async () => {
    const selectors = {
      "title": "h1", "meta label": ".meta dt", "meta value": ".meta dd", "verdict": ".verdict",
      "verdict cell": ".verdict > *", "section nav": "nav.sections", "section link": "nav.sections a",
      "block title": ".block-head h2", "block lead": ".block-head p", "finding": ".finding",
      "finding title": ".finding h3", "check": "details.check", "check summary": "details.check > summary",
      "check title": "details.check h3", "table head": "table.data thead th", "table cell": "table.data tbody td",
      "host cell": "table.data th.host", "error tag": ".tag-err", "ok tag": ".tag-ok", "chart group": "details.viz-group",
      "chart": ".viz", "chart title": ".viz figcaption :is(h3, h4)", "matrix": "table.matrix", "matrix head": "table.matrix thead th",
      "key": "dl.kv dt", "subhead": ".subhead",
    };
    for (const theme of ["light", "dark"]) {
      const { proto, pp } = await prototypePage(theme, `/reports/${COMPREHENSIVE}`);
      await pp.waitForSelector(".verdict");
      await openAll(pp);
      const expected = await measure(pp, selectors);
      await proto.close();
      const { context, page } = await session(server, { colorScheme: theme });
      await page.goto(`${server.url}/reports/${COMPREHENSIVE}`);
      await openAll(page);
      const actual = await measure(page, selectors);
      for (const name of Object.keys(selectors)) {
        assert.ok(actual[name], `${name} missing in the viewer`);
        assert.ok(expected[name], `${name} missing in the prototype`);
        assert.deepEqual(actual[name], expected[name], `${theme}: ${name}`);
      }
      await context.close();
    }
  });

  test("screenshots of the reviewed reports", async () => {
    for (const scheme of ["light", "dark"]) {
      const { context, page } = await session(server, { colorScheme: scheme });
      for (const [name, id] of Object.entries(REVIEWED)) {
        await page.goto(`${server.url}/reports/${id}`);
        await page.screenshot({ path: join(ARTIFACTS, `report-${name}-${scheme}-1440.png`), fullPage: true });
      }
      await context.close();
      const mobile = await session(server, { colorScheme: scheme, viewport: { width: 390, height: 844 } });
      await mobile.page.goto(`${server.url}/reports/${COMPREHENSIVE}`);
      await mobile.page.screenshot({ path: join(ARTIFACTS, `report-comprehensive-${scheme}-390.png`), fullPage: true });
      await mobile.context.close();
    }
  });
});
