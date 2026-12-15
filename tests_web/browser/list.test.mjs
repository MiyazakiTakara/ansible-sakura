// Browser tests of the report list (issue #41, stage 7).
//
//   SAKURA_PYTHON=<viewer venv python> npm test
//
// Each suite starts tests_web/preview.py (127.0.0.1, test data only) and drives
// it with Playwright's Chromium. CHROMIUM may name a Chromium binary to use
// instead of Playwright's own download. Screenshots go to artifacts/.
import { test, before, after, describe } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdirSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { chromium } from "playwright";

const require = createRequire(import.meta.url);
const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(HERE, "..", "..");
const ARTIFACTS = join(HERE, "artifacts");
const AXE = readFileSync(require.resolve("axe-core/axe.min.js"), "utf8");
const PROTOTYPE = pathToFileURL(join(ROOT, "design", "sakura-reports", "prototype", "app.html")).href;
const PASSWORD = "Lantern-Orchard-Pebble-42";
const PYTHON = process.env.SAKURA_PYTHON || "python3";
mkdirSync(ARTIFACTS, { recursive: true });

let browser;
before(async () => { browser = await chromium.launch({ executablePath: process.env.CHROMIUM || undefined }); });
after(async () => { await browser?.close(); });

let nextPort = 18700 + Math.floor(Math.random() * 200);
function preview(...args) {
  const port = nextPort++;
  const child = spawn(PYTHON, ["-m", "tests_web.preview", "--port", String(port), ...args], {
    cwd: ROOT, env: { ...process.env, SAKURA_PREVIEW_PASSWORD: PASSWORD }, stdio: ["ignore", "pipe", "pipe"],
  });
  let log = "";
  const ready = new Promise((ok, fail) => {
    const timer = setTimeout(() => fail(new Error("preview did not start:\n" + log)), 120_000);
    const read = (chunk) => {
      log += chunk;
      if (log.includes("Sakura Reports preview:")) { clearTimeout(timer); ok(); }
    };
    child.stdout.on("data", read);
    child.stderr.on("data", read);
    child.on("exit", (code) => { clearTimeout(timer); fail(new Error(`preview exited ${code}:\n${log}`)); });
  });
  return { url: `https://localhost:${port}`, ready, stop: () => child.kill("SIGTERM"), log: () => log };
}

async function session(server, options = {}) {
  const context = await browser.newContext({ ignoreHTTPSErrors: true, viewport: { width: 1440, height: 900 }, ...options });
  const page = await context.newPage();
  const problems = [];
  page.on("console", (m) => { if (m.type() === "error" || m.type() === "warning") problems.push(m.text()); });
  page.on("pageerror", (e) => problems.push(String(e)));
  const foreign = [];
  page.on("request", (r) => { if (!r.url().startsWith(server.url) && !r.url().startsWith("data:")) foreign.push(r.url()); });
  await page.goto(server.url + "/login");
  await page.fill("#u", "preview");
  await page.fill("#p", PASSWORD);
  await Promise.all([page.waitForURL("**/reports"), page.click("button[type=submit]")]);
  await page.waitForSelector("h1");
  return { context, page, problems, foreign };
}

async function axe(page, label) {
  await page.evaluate(AXE);  // through DevTools: the page's CSP (rightly) refuses injected script tags
  const result = await page.evaluate(async () => (await window.axe.run(document, {
    runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"],
  })).violations.map((v) => `${v.id} (${v.impact}): ${v.nodes.map((n) => n.target.join(" ")).slice(0, 3).join(", ")}`));
  assert.deepEqual(result, [], `axe-core on ${label}`);
}

async function overflow(page) {
  return page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
}

const rowIds = (page) => page.$$eval("tr[data-href]", (rows) => rows.map((r) => r.dataset.href.split("/").pop()));
const background = (page) => page.evaluate(() => getComputedStyle(document.body).backgroundColor);
const LIGHT_PAGE = "rgb(245, 242, 244)";  // --page, light
const DARK_PAGE = "rgb(20, 17, 20)";      // --page, dark

describe("report list on the review fixtures", () => {
  const server = preview("--reports", "fixtures", "--damaged");
  before(() => server.ready);
  after(() => server.stop());

  test("renders newest first, 25 per page, with a damaged file counted", async () => {
    const { context, page, problems, foreign } = await session(server);
    const ids = await rowIds(page);
    assert.equal(ids.length, 25);
    assert.equal(ids[0], "20261214T054005-550c618a9261");
    assert.match(await page.locator(".list-meta [role=status]").innerText(), /Showing 1 to 25 of 37 reports/);
    assert.match(await page.locator(".notice-warn").innerText(), /1 published report could not be read/);
    assert.deepEqual(problems, []);
    assert.deepEqual(foreign, []);
    await context.close();
  });

  for (const scheme of ["light", "dark"]) {
    for (const [width, height] of [[1440, 900], [768, 1024], [390, 844], [320, 640]]) {
      test(`axe-core, no overflow: ${scheme} ${width}px`, async () => {
        const { context, page, problems } = await session(server, { colorScheme: scheme, viewport: { width, height } });
        assert.equal(await background(page), scheme === "dark" ? DARK_PAGE : LIGHT_PAGE);
        for (const path of ["/reports", "/reports?q=no-such-host", "/reports?status=ERROR&type=security",
                            "/reports?type=legacy", "/reports?page=2&order=oldest"]) {
          await page.goto(server.url + path);
          await page.evaluate(() => document.querySelectorAll("details").forEach((d) => { d.open = true; }));
          assert.ok((await overflow(page)) <= 0, `horizontal overflow on ${path}`);
          await axe(page, `${scheme} ${width} ${path}`);
        }
        if (width === 1440 || width === 390) {
          await page.goto(server.url + "/reports");
          await page.screenshot({ path: join(ARTIFACTS, `list-${scheme}-${width}.png`), fullPage: width > 1000 });
        }
        assert.deepEqual(problems, []);
        await context.close();
      });
    }
  }

  test("theme: follows the system, then light, dark and back; kept after reload", async () => {
    const { context, page } = await session(server, { colorScheme: "dark" });
    const toggle = page.locator("[data-theme-toggle]");
    assert.equal(await toggle.isVisible(), true);
    assert.equal(await background(page), DARK_PAGE);
    assert.match(await toggle.getAttribute("aria-label"), /follows the system/);
    await toggle.click();
    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), "light");
    assert.equal(await background(page), LIGHT_PAGE);
    await page.reload();
    assert.equal(await background(page), LIGHT_PAGE);
    await page.locator("[data-theme-toggle]").click();
    assert.equal(await background(page), DARK_PAGE);
    await page.screenshot({ path: join(ARTIFACTS, "list-dark-chosen-1440.png") });
    await page.locator("[data-theme-toggle]").click();
    assert.equal(await page.evaluate(() => document.documentElement.hasAttribute("data-theme")), false);
    assert.equal(await page.evaluate(() => localStorage.getItem("sakura-theme")), null);
    await context.close();
  });

  test("works without JavaScript: filters, order, pages and report links", async () => {
    const { context, page } = await session(server, { javaScriptEnabled: false, colorScheme: "dark" });
    assert.equal(await page.locator("[data-theme-toggle]").isVisible(), false);  // no dead control
    assert.equal(await background(page), DARK_PAGE);  // the system theme still applies
    await page.selectOption("#f-status", "ERROR");
    await page.selectOption("#order", "oldest");
    await Promise.all([page.waitForNavigation(), page.click("[data-apply]")]);
    const url = new URL(page.url());
    assert.equal(url.searchParams.get("status"), "ERROR");
    assert.equal(url.searchParams.get("order"), "oldest");
    const statuses = await page.$$eval("td.r-status", (cells) => cells.map((c) => c.innerText.trim()));
    assert.ok(statuses.length > 0 && statuses.every((s) => s === "Error"), statuses.join(","));
    await page.goto(server.url + "/reports");
    await Promise.all([page.waitForNavigation(), page.click("a[rel=next]")]);
    assert.match(page.url(), /page=2/);
    await Promise.all([page.waitForNavigation(), page.locator(".r-title a").first().click()]);
    assert.match(page.url(), /\/reports\/\d{8}T\d{6}-[0-9a-f]{12}$/);
    await context.close();
  });

  test("with JavaScript: selects apply at once, short addresses, row click opens the report", async () => {
    const { context, page, problems } = await session(server);
    await Promise.all([page.waitForNavigation(), page.selectOption("#f-sev", "critical")]);
    assert.equal(new URL(page.url()).search, "?severity=critical");
    await page.fill("#q", "ubuntu");
    await Promise.all([page.waitForNavigation(), page.press("#q", "Enter")]);
    assert.equal(new URL(page.url()).search, "?q=ubuntu&severity=critical");
    await page.goto(server.url + "/reports");
    await Promise.all([page.waitForNavigation(), page.locator("tr[data-href] td.r-when").first().click()]);
    assert.match(page.url(), /\/reports\/20261214T054005-550c618a9261$/);
    assert.deepEqual(problems, []);
    await context.close();
  });

  test("keyboard: skip link, visible focus, logical order", async () => {
    const { context, page } = await session(server);
    await page.keyboard.press("Tab");
    assert.equal(await page.evaluate(() => document.activeElement.textContent.trim()), "Skip to content");
    const order = [];
    for (let i = 0; i < 10; i++) {
      await page.keyboard.press("Tab");
      order.push(await page.evaluate(() => {
        const e = document.activeElement;
        const style = getComputedStyle(e);
        return { id: e.id || e.getAttribute("aria-label") || e.textContent.trim().slice(0, 20), outline: style.outlineStyle };
      }));
    }
    const names = order.map((o) => o.id);
    for (const expected of ["q", "f-status", "f-sev", "f-type", "order"]) assert.ok(names.includes(expected), names.join(" > "));
    assert.ok(names.indexOf("q") < names.indexOf("f-status") && names.indexOf("f-type") < names.indexOf("order"));
    assert.ok(order.every((o) => o.outline !== "none"), JSON.stringify(order));
    await context.close();
  });

  test("security: CSP and headers on the list; no inline script", async () => {
    const { context, page } = await session(server);
    const response = await page.goto(server.url + "/reports?q=%22%3E%3Cscript%3Ealert(1)%3C%2Fscript%3E");
    const headers = response.headers();
    assert.match(headers["content-security-policy"], /script-src 'self'/);
    assert.equal(headers["cache-control"], "no-store");
    assert.equal(headers["x-frame-options"], "DENY");
    assert.equal(await page.locator("script:not([src])").count(), 0);
    assert.equal(await page.inputValue("#q"), '"><script>alert(1)</script>');
    await context.close();
  });

  test("matches the approved prototype's components", async () => {
    // The same components, measured in the prototype and in the viewer, in both themes.
    const selectors = {
      "topbar": ".topbar", "wordmark": ".wordmark b", "page title": ".page-head h1", "panel": "section.panel",
      "toolbar": ".toolbar", "search": "#q", "select": "#f-status", "table head": "table.reports thead th",
      "row title": "table.reports .r-title a", "row sub": "table.reports .r-sub", "error tag": ".tag-err",
      "warning tag": ".tag-warn", "ok tag": ".tag-ok", "high": '.sev[data-level="high"]',
      "no findings": '.sev[data-level="none"]', "current page": '.pager a[aria-current="page"]', "pager": ".pager",
    };
    const props = ["color", "backgroundColor", "fontSize", "fontWeight", "fontFamily", "borderTopColor", "borderTopWidth",
      "borderRadius", "paddingTop", "paddingLeft", "minHeight", "lineHeight"];
    const measure = (page) => page.evaluate(([sel, keys]) => Object.fromEntries(Object.entries(sel).map(([name, s]) => {
      const el = document.querySelector(s);
      if (!el) return [name, null];
      const st = getComputedStyle(el);
      return [name, Object.fromEntries(keys.map((k) => [k, st[k]]))];
    })), [selectors, props]);
    for (const theme of ["light", "dark"]) {
      const proto = await browser.newContext({ viewport: { width: 1440, height: 900 } });
      const pp = await proto.newPage();
      await pp.goto(`${PROTOTYPE}?theme=${theme}#/login`);
      await pp.evaluate(() => sessionStorage.setItem("sakura.session", JSON.stringify({ name: "tester", method: "local" })));
      await pp.goto(`${PROTOTYPE}?theme=${theme}#/reports`);
      await pp.waitForSelector("table.reports");
      const expected = await measure(pp);
      await proto.close();
      const { context, page } = await session(server, { colorScheme: theme });
      const actual = await measure(page);
      for (const name of Object.keys(selectors)) {
        assert.ok(actual[name], `${name} missing in the viewer`);
        assert.ok(expected[name], `${name} missing in the prototype`);
        assert.deepEqual(actual[name], expected[name], `${theme}: ${name}`);
      }
      await context.close();
    }
  });
});

describe("report list states", () => {
  const empty = preview("--reports", "empty");
  const broken = preview("--reports", "fixtures", "--broken-directory");
  before(() => Promise.all([empty.ready, broken.ready]));
  after(() => { empty.stop(); broken.stop(); });

  for (const scheme of ["light", "dark"]) {
    test(`empty list: ${scheme}`, async () => {
      const { context, page } = await session(empty, { colorScheme: scheme });
      assert.equal(await page.locator(".state h2").innerText(), "No reports published yet");
      assert.equal(await page.locator("table").count(), 0);
      await axe(page, `empty ${scheme}`);
      await page.screenshot({ path: join(ARTIFACTS, `list-empty-${scheme}-1440.png`) });
      await context.close();
    });

    test(`unreadable directory: ${scheme}`, async () => {
      const { context, page } = await session(broken, { colorScheme: scheme });
      const response = await page.goto(broken.url + "/reports");
      assert.equal(response.status(), 503);
      assert.equal(await page.locator(".state h2").innerText(), "The report list could not be loaded");
      assert.equal(await page.locator("tr[data-href]").count(), 0);
      await axe(page, `error ${scheme}`);
      await page.screenshot({ path: join(ARTIFACTS, `list-error-${scheme}-1440.png`) });
      await context.close();
    });
  }
});

describe("report list at scale (3000 reports)", () => {
  const server = preview("--reports", "many", "--count", "3000");
  before(() => server.ready);
  after(() => server.stop());

  test("pages load quickly and the DOM stays small", async () => {
    const { context, page } = await session(server);
    if (await page.locator(".state h2").count()) await page.waitForSelector("tr[data-href]", { timeout: 60_000 });
    const times = [];
    for (const path of ["/reports", "/reports?page=60", "/reports?page=120&order=oldest",
                        "/reports?q=web-01+security&order=severity", "/reports?status=ERROR&type=routine"]) {
      const started = Date.now();
      await page.goto(server.url + path, { waitUntil: "load" });
      times.push([path, Date.now() - started]);
      assert.ok((await page.locator("tr[data-href]").count()) <= 25);
      assert.ok((await page.evaluate(() => document.getElementsByTagName("*").length)) < 2500);
    }
    for (const [path, ms] of times) assert.ok(ms < 2000, `${path} took ${ms} ms`);
    assert.match(await page.locator(".list-meta [role=status]").innerText(), /of \d+ reports/);
    await page.goto(server.url + "/reports?page=60");
    assert.match(await page.locator(".list-meta [role=status]").innerText(), /Showing 1476 to 1500 of 3000 reports/);
    await axe(page, "scale page 60");
    await context.close();
  });
});
