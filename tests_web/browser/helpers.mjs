// Shared helpers of the browser tests (issue #41): one Chromium per test file, a preview
// server per suite (127.0.0.1, test data only), signed-in sessions and axe-core.
import { before, after } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdirSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { chromium } from "playwright";

const require = createRequire(import.meta.url);
const HERE = dirname(fileURLToPath(import.meta.url));
export const ROOT = resolve(HERE, "..", "..");
export const ARTIFACTS = join(HERE, "artifacts");
export const PROTOTYPE = pathToFileURL(join(ROOT, "design", "sakura-reports", "prototype", "app.html")).href;
export const PASSWORD = "Lantern-Orchard-Pebble-42";
export const LIGHT_PAGE = "rgb(245, 242, 244)";  // --page, light
export const DARK_PAGE = "rgb(20, 17, 20)";      // --page, dark
const AXE = readFileSync(require.resolve("axe-core/axe.min.js"), "utf8");
const PYTHON = process.env.SAKURA_PYTHON || "python3";
mkdirSync(ARTIFACTS, { recursive: true });

let shared;
before(async () => { shared = await chromium.launch({ executablePath: process.env.CHROMIUM || undefined }); });
after(async () => { await shared?.close(); });
export const browser = () => shared;

let nextPort = 18700 + Math.floor(Math.random() * 200);
export function preview(...args) {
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

/* ``options.engine``: another launched browser (Firefox, WebKit); the shared Chromium otherwise. */
export async function session(server, options = {}) {
  const { engine, ...rest } = options;
  const context = await (engine || shared).newContext({ ignoreHTTPSErrors: true, viewport: { width: 1440, height: 900 }, ...rest });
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

export async function axe(page, label) {
  await page.evaluate(AXE);  // through DevTools: the page's CSP (rightly) refuses injected script tags
  const result = await page.evaluate(async () => (await window.axe.run(document, {
    runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"],
  })).violations.map((v) => `${v.id} (${v.impact}): ${v.nodes.map((n) => n.target.join(" ")).slice(0, 3).join(", ")}`));
  assert.deepEqual(result, [], `axe-core on ${label}`);
}

export const overflow = (page) => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
export const background = (page) => page.evaluate(() => getComputedStyle(document.body).backgroundColor);

// The same components, measured in the prototype and in the viewer.
const PROPS = ["color", "backgroundColor", "fontSize", "fontWeight", "fontFamily", "borderTopColor", "borderTopWidth",
  "borderRadius", "paddingTop", "paddingLeft", "minHeight", "lineHeight"];
export const measure = (page, selectors) => page.evaluate(([sel, keys]) => Object.fromEntries(
  Object.entries(sel).map(([name, s]) => {
    const el = document.querySelector(s);
    if (!el) return [name, null];
    const st = getComputedStyle(el);
    return [name, Object.fromEntries(keys.map((k) => [k, st[k]]))];
  })), [selectors, PROPS]);

export async function prototypePage(theme, route) {
  const proto = await shared.newContext({ viewport: { width: 1440, height: 900 } });
  const pp = await proto.newPage();
  await pp.goto(`${PROTOTYPE}?theme=${theme}#/login`);
  await pp.evaluate(() => sessionStorage.setItem("sakura.session", JSON.stringify({ name: "tester", method: "local" })));
  await pp.goto(`${PROTOTYPE}?theme=${theme}#${route}`);
  return { proto, pp };
}
