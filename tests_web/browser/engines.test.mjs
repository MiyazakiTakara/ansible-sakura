// The report page and its charts in Firefox and WebKit (issue #41, stage 9).
//
// Chromium runs every other test file. Here the same page is checked in the two other
// engines Playwright ships: every chart draws, keyboard reading, links to a measurement,
// the host filter, the backup state grid, theme changes, phone width and touch (WebKit).
//
// An engine that cannot start fails the test when SAKURA_ENGINES_REQUIRED=1 (CI installs
// both with their system libraries); elsewhere it is skipped and named in the output.
import { test, before, after, describe } from "node:test";
import assert from "node:assert/strict";
import { join } from "node:path";
import * as playwright from "playwright";
import { ARTIFACTS, overflow, preview, session } from "./helpers.mjs";

const ENGINES = (process.env.SAKURA_ENGINES || "firefox,webkit").split(",").filter(Boolean);
const REQUIRED = process.env.SAKURA_ENGINES_REQUIRED === "1";
const REPORTS = {
  comprehensive: "20261214T054005-550c618a9261", updates: "20261212T060755-e6e92a8161e5",
  maintenance: "20261211T210840-68fdf42a2a15", backup: "20261208T232020-d6dcff72b36b",
  tls: "20261211T054540-62b8e9f0fcf8", security: "20261213T190900-fe1b3b106980",
  "scale-comprehensive": "20261214T041831-d8bf9711699c",
};
const MEMORY = 'figure.viz:has(.viz-title:text-is("Which hosts use the most memory?"))';

async function visitAll(page) {
  await page.evaluate(async () => {
    const frame = () => new Promise((ok) => requestAnimationFrame(() => setTimeout(ok, 20)));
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
const stats = (page) => page.evaluate(() => window.SakuraCharts.stats());
/* Engines differ in console chatter about features the page never uses; script errors always count. */
const errors = (problems) => problems.filter((p) => !/^\[JavaScript Warning|Layout was forced before the page was fully loaded/.test(p));

describe("other engines", () => {
  const server = preview("--reports", "fixtures", "--scale");
  before(() => server.ready);
  after(() => server.stop());

  for (const name of ENGINES) {
    describe(name, () => {
      let engine = null;
      let reason = "";
      before(async () => {
        try { engine = await playwright[name].launch(); }
        catch (e) { reason = String(e).split("\n").find((l) => l.trim()) || String(e); }
      });
      after(async () => { await engine?.close(); });
      const ready = (t) => {
        if (engine) return true;
        if (REQUIRED) assert.fail(`${name} did not start: ${reason}`);
        t.skip(`${name} is not available here: ${reason}`);
        return false;
      };

      for (const scheme of ["light", "dark"]) {
        test(`${name}, ${scheme}: every chart of the reviewed reports draws, no script error or overflow`, async (t) => {
          if (!ready(t)) return;
          const { context, page, problems, foreign } = await session(server, { engine, colorScheme: scheme });
          for (const [label, id] of Object.entries(REPORTS)) {
            await page.goto(`${server.url}/reports/${id}`);
            const figures = await page.locator("figure.viz[data-chart]").count();
            await expandSummary(page);
            await visitAll(page);
            const s = await stats(page);
            assert.equal(s.failed, 0, `${label}: no chart fell back`);
            assert.equal(s.live, figures, `${label}: every chart drawn`);
            assert.equal(await page.locator(".viz-plot svg").count(), figures, `${label}: one drawing per chart`);
            assert.ok((await overflow(page)) <= 0, `${label}: overflow`);
          }
          await page.goto(`${server.url}/reports/${REPORTS.comprehensive}`);
          await expandSummary(page);
          await visitAll(page);
          assert.deepEqual(errors(problems), []);
          assert.deepEqual(foreign, []);
          /* Last: WebKit reports the style element Playwright injects for a screenshot as a CSP refusal. */
          await page.screenshot({ path: join(ARTIFACTS, `engine-${name}-${scheme}-comprehensive.png`), fullPage: true });
          await context.close();
        });
      }

      test(`${name}: keyboard reading, Enter to the measurement, a click on a mark, theme change`, async (t) => {
        if (!ready(t)) return;
        const { context, page, problems } = await session(server, { engine, colorScheme: "light" });
        await page.goto(`${server.url}/reports/${REPORTS.comprehensive}`);
        await expandSummary(page);
        const plot = page.locator(`${MEMORY} .viz-plot`);
        await plot.scrollIntoViewIfNeeded();
        await plot.locator("svg").waitFor();  // this chart drawn, not just any chart
        await plot.focus();
        await page.keyboard.press("ArrowDown");
        assert.equal(await page.locator(`${MEMORY} [aria-live="polite"]`).textContent(),
          "1 of 6. db-01: 88.6%. Press Enter to open the measurement.");
        await page.keyboard.press("Enter");
        await page.waitForFunction(() => location.hash === "#m-diagnostyka-rozszerzona--db-01");
        // Theme: the drawn chart takes the dark tokens.
        await page.goto(`${server.url}/reports/${REPORTS.comprehensive}`);
        await expandSummary(page);
        await page.locator(MEMORY).scrollIntoViewIfNeeded();
        await page.waitForTimeout(200);
        const warn = () => page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue("--viz-warn").trim().toLowerCase());
        const fills = () => page.locator(`${MEMORY} .viz-plot svg path`).evaluateAll((ps) => ps.map((p) => (p.getAttribute("fill") || "").toLowerCase()));
        const light = await warn();
        assert.ok((await fills()).includes(light));
        const toggle = page.locator("[data-theme-toggle]");
        for (let i = 0; i < 3 && (await page.evaluate(() => document.documentElement.getAttribute("data-theme"))) !== "dark"; i++) await toggle.click();
        await page.waitForTimeout(200);
        const dark = await warn();
        assert.notEqual(dark, light);
        assert.ok((await fills()).includes(dark), "redrawn with the dark warning colour");
        // A click on the bar of db-01 opens its measurement.
        await page.locator(MEMORY).scrollIntoViewIfNeeded();  // the theme toggle sits at the top of the page
        await page.waitForTimeout(150);
        const bar = page.locator(`${MEMORY} .viz-plot svg path[fill="${dark}" i]`).first();
        const box = await bar.boundingBox();
        await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
        await page.waitForFunction(() => location.hash === "#m-diagnostyka-rozszerzona--db-01");
        assert.deepEqual(errors(problems), []);
        await context.close();
      });

      test(`${name}: host filter, backup state grid with words in every cell, phone width`, async (t) => {
        if (!ready(t)) return;
        const { context, page, problems } = await session(server, { engine });
        await page.goto(`${server.url}/reports/${REPORTS.comprehensive}`);
        await expandSummary(page);
        await visitAll(page);
        const before = await stats(page);
        await page.locator('[data-host-filter] label.chip:has(input[value="db-01"])').click();
        assert.match(await page.locator("[data-host-scope]").textContent(), /^Showing 5 of 6 hosts/);
        await page.locator(`${MEMORY} .viz-plot`).focus();
        await page.keyboard.press("ArrowDown");
        assert.match(await page.locator(`${MEMORY} [aria-live="polite"]`).textContent(), /^1 of 5\. mon-01/);
        await page.locator("[data-all-hosts]").click();
        assert.equal((await stats(page)).live, before.live);
        // Backup: every state cell is drawn with its word.
        await page.goto(`${server.url}/reports/${REPORTS.backup}`);
        await expandSummary(page);
        const grid = page.locator('figure.viz:has(.viz-title:text-is("Did each archive pass verification?"))');
        await grid.scrollIntoViewIfNeeded();
        await page.waitForTimeout(300);
        const words = await grid.locator(".viz-plot svg text").allTextContents();
        for (const w of ["OK", "Readable", "Mismatch", "Not checked", "Not performed"]) assert.ok(words.includes(w), `${w} drawn`);
        // Phone width.
        await page.setViewportSize({ width: 390, height: 844 });
        await page.goto(`${server.url}/reports/${REPORTS["scale-comprehensive"]}`);
        await expandSummary(page);
        await visitAll(page);
        const s = await stats(page);
        assert.equal(s.live, s.figures);
        assert.ok((await overflow(page)) <= 0, "phone overflow");
        assert.deepEqual(errors(problems), []);
        await context.close();
      });

      if (name === "webkit") {
        test("webkit, touch: a first tap shows the value, a second tap opens the measurement", async (t) => {
          if (!ready(t)) return;
          const { context, page, problems } = await session(server, { engine, hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } });
          await page.goto(`${server.url}/reports/${REPORTS.comprehensive}`);
          await expandSummary(page);
          const fig = page.locator(MEMORY);
          await fig.scrollIntoViewIfNeeded();
          await page.waitForTimeout(300);
          const warn = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue("--viz-warn").trim());
          const box = await fig.locator(`.viz-plot svg path[fill="${warn}" i]`).first().boundingBox();
          await page.touchscreen.tap(box.x + box.width / 2, box.y + box.height / 2);
          await page.waitForTimeout(150);
          assert.equal(await page.evaluate(() => location.hash), "");
          /* Every drawn chart has its own (empty until shown) tooltip element: read the tapped chart's. */
          assert.match(await fig.locator(".viz-tip").first().textContent(), /88\.6%/);
          await page.touchscreen.tap(box.x + box.width / 2, box.y + box.height / 2);
          await page.waitForFunction(() => location.hash === "#m-diagnostyka-rozszerzona--db-01");
          assert.deepEqual(errors(problems), []);
          await context.close();
        });
      }
    });
  }
});
