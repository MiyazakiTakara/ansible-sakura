// Stage 9a in a real browser (issue #41): the test-only playbook in tests_web/acceptance,
// registered only in the preview process (--acceptance), with its recorded 6- and 40-host runs.
//
//   SAKURA_PYTHON=<viewer venv python> npm test
//
// Its three declared charts draw in both themes, the keyboard reads them, a mark and Enter open
// the measurement, axe-core reports nothing, and no rejected value reaches the page. Nothing in
// the web module was changed for this playbook: the Python half (tests_web/test_acceptance.py)
// proves that part.
import { test, before, after, describe } from "node:test";
import assert from "node:assert/strict";
import { join } from "node:path";
import { ARTIFACTS, axe, overflow, preview, session } from "./helpers.mjs";

const REPORTS = { 6: "20261215T070030-0a5a0000d006", 40: "20261215T071030-0a5a0000d040" };
const MEASURED = { 6: 2, 40: 30 };  // hosts whose event the producer contract accepted with values
const QUESTIONS = ["Which hosts use the most heap?", "Which hosts have the longest queues?", "How fast do the hosts answer?"];
const HEAP = 'figure.viz:has(.viz-title:text-is("Which hosts use the most heap?"))';
const QUEUE = 'figure.viz:has(.viz-title:text-is("Which hosts have the longest queues?"))';
const FORBIDDEN = ["SyntheticSecret-7f3a", "Api token", "__demo_xss", "reboot"];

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

describe("stage 9a: a new playbook without front-end changes", () => {
  const server = preview("--reports", "empty", "--acceptance");
  before(() => server.ready);
  after(() => server.stop());

  test("the list shows both runs of the new playbook", async () => {
    const { context, page, problems } = await session(server);
    for (const id of Object.values(REPORTS)) assert.equal(await page.locator(`a[href="/reports/${id}"]`).count(), 1, id);
    await axe(page, "report list with the new playbook");
    assert.deepEqual(problems, []);
    await context.close();
  });

  for (const hosts of [6, 40]) {
    for (const scheme of ["light", "dark"]) {
      test(`${hosts} hosts, ${scheme}: the declared charts draw, axe-core finds nothing, no rejected value`, async () => {
        const { context, page, problems, foreign } = await session(server, { colorScheme: scheme });
        await context.addInitScript(() => {
          window.__csp = [];
          document.addEventListener("securitypolicyviolation", (e) => window.__csp.push(e.violatedDirective));
        });
        await page.goto(`${server.url}/reports/${REPORTS[hosts]}`);
        await expandSummary(page);
        await visitAll(page);
        const titles = await page.locator("#summary figure.viz .viz-title").allTextContents();
        for (const q of QUESTIONS) assert.equal(titles.filter((t) => t === q).length, 1, q);
        for (const q of QUESTIONS) {
          const fig = page.locator(`figure.viz:has(.viz-title:text-is("${q}"))`);
          await fig.scrollIntoViewIfNeeded();
          await fig.locator(".viz-plot svg").waitFor();
          const points = await page.evaluate((el) => window.SakuraCharts.points(el), await fig.elementHandle());
          assert.ok(points.length > 0, `${q}: drawn`);
          if (q !== QUESTIONS[2]) assert.equal(points.length, Math.min(20, MEASURED[hosts]), `${q}: capped at 20`);
          if (q !== QUESTIONS[2]) {
            assert.equal(await fig.locator("table tbody tr").count(), MEASURED[hosts], `${q}: the data table lists every measured host`);
          }
        }
        const stats = await page.evaluate(() => window.SakuraCharts.stats());
        assert.equal(stats.failed, 0);
        const body = await page.evaluate(() => document.documentElement.outerHTML);
        for (const value of FORBIDDEN) assert.ok(!body.includes(value), value);
        assert.equal(await page.evaluate(() => window.__demo_xss), undefined);
        assert.ok((await overflow(page)) <= 0, "no horizontal overflow");
        await axe(page, `${hosts}-host demo report, ${scheme}`);
        assert.deepEqual(problems, []);
        assert.deepEqual(foreign, []);
        assert.deepEqual(await page.evaluate(() => window.__csp), []);
        // The sticky section bar would sit over an element screenshot; the check above ran with it in place.
        await page.evaluate(() => { document.querySelector(".sections").style.position = "static"; });
        for (const [name, sel] of [["check", "#check-sakura-demo-metrics-yml"], ["charts", "#summary"]]) {
          await page.locator(sel).screenshot({ path: join(ARTIFACTS, `acceptance-${hosts}-${scheme}-${name}.png`) });
        }
        await context.close();
      });
    }
  }

  test("keyboard reading, Enter and a click open the measurement", async () => {
    const { context, page, problems } = await session(server);
    await page.goto(`${server.url}/reports/${REPORTS[40]}`);
    await expandSummary(page);
    const plot = page.locator(`${HEAP} .viz-plot`);
    await plot.scrollIntoViewIfNeeded();
    await plot.locator("svg").waitFor();
    await plot.focus();
    await page.keyboard.press("ArrowDown");
    assert.equal(await page.locator(`${HEAP} [aria-live="polite"]`).textContent(),
      "1 of 20. demo-01: 92.5%. Press Enter to open the measurement.");
    await page.keyboard.press("ArrowDown");
    assert.match(await page.locator(`${HEAP} [aria-live="polite"]`).textContent(), /^2 of 20\. demo-38: 88\.0%\./);
    await page.keyboard.press("Enter");
    await page.waitForFunction(() => location.hash === "#m-sakura-demo-metrics--demo-38");
    assert.ok(await page.locator("#m-sakura-demo-metrics--demo-38").isVisible());
    // A click on the longest queue opens its measurement.
    const queue = page.locator(`${QUEUE} .viz-plot`);
    await queue.scrollIntoViewIfNeeded();
    await queue.locator("svg").waitFor();
    await page.waitForTimeout(150);
    const first = await page.evaluate((el) => window.SakuraCharts.points(el)[0], await page.locator(QUEUE).elementHandle());
    const host = /demo-\d\d/.exec(first)[0];
    const bars = await queue.locator("svg path").evaluateAll((ps) => ps.map((p) => {
      const b = p.getBoundingClientRect();
      return { x: b.x, y: b.y, w: b.width, h: b.height, fill: p.getAttribute("fill") };
    }).filter((b) => b.w > 4 && b.h > 4 && b.h < 40));
    const top = bars.sort((a, b) => a.y - b.y)[0];
    await page.mouse.click(top.x + top.w / 2, top.y + top.h / 2);
    await page.waitForFunction((h) => location.hash === "#m-sakura-demo-metrics--" + h, host);
    assert.deepEqual(problems, []);
    await context.close();
  });
});
