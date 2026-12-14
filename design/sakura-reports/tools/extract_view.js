/* Extracts what the accepted prototype shows for every fixture report, as JSON.
 * The output (tests/data/prototype-view/) is the reference the production view
 * model (sakura_reports_view.py, stage 2) is compared with. Synthetic data only.
 *
 * Usage: NODE_PATH=<dir with playwright> node extract_view.js <prototype dir> <output dir>
 * Set CHROMIUM to a Chromium binary if Playwright's own download is not available. */
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');
const [proto, outDir] = process.argv.slice(2);
(async () => {
  const b = await chromium.launch({ executablePath: process.env.CHROMIUM || undefined });
  const p = await (await b.newContext({ viewport: { width: 1440, height: 900 } })).newPage();
  const errors = [];
  p.on('pageerror', (e) => errors.push(e.message));
  fs.mkdirSync(outDir, { recursive: true });
  let count = 0;
  /* The review set and the 40-host scale set (app.html?fixtures=scale). */
  for (const set of ['default', 'scale']) {
  await p.goto('file://' + proto + '/app.html?fixtures=' + set + '#/login');
  await p.evaluate(() => sessionStorage.setItem('sakura.session', JSON.stringify({ name: 'tester', method: 'local' })));
  await p.goto('file://' + proto + '/app.html#/login');
  const ids = await p.evaluate(() => Object.keys(window.SAKURA_FIXTURES.reports).filter((id) => /^\d{8}T\d{6}-[0-9a-f]{12}$/.test(id)).sort());
  for (const id of ids) {
    count++;
    await p.goto('file://' + proto + '/app.html#/reports/' + id);
    await p.waitForSelector('#execution');
    const data = await p.evaluate((id) => {
      const S = window.Sakura, raw = window.SAKURA_FIXTURES.reports[id], m = S.model(id, raw);
      const text = (el) => (el ? el.textContent.replace(/\s+/g, ' ').trim() : null);
      const cells = (tr) => [...tr.cells].map(text);
      const pairs = {};
      m.checks.forEach((c, file) => { pairs[file] = {}; m.hosts.forEach((h) => { const s = S.pairState(m, file, h); pairs[file][h] = s ? s.key : null; }); });
      const quiet = document.querySelector('#attention h3.quiet-findings');
      return {
        id, hosts: m.hosts, highest: S.highest(m.a), coverage: S.coverage(m), assessed: m.assessed, legacy: m.legacy,
        kind: text(document.querySelector('.report-head .kind')), title: text(document.querySelector('.report-head h1')),
        pairs,
        findings: [...document.querySelectorAll('#attention details.finding')].map((d) => ({
          level: d.dataset.level, title: text(d.querySelector('h3')), where: text(d.querySelector('.where')),
          recommendation: text(d.querySelector('.rec')).replace(/^Recommended: /, ''),
          quiet: !!quiet && !!(quiet.compareDocumentPosition(d) & Node.DOCUMENT_POSITION_FOLLOWING),
          rows: [...d.querySelectorAll('tbody tr')].map((tr) => cells(tr).slice(0, 3)) })),
        checks: [...document.querySelectorAll('#results details.check[id^=check-]')].map((d) => ({
          id: d.id, open: d.open, problem: d.dataset.problem === 'yes', category: d.closest('section.category').querySelector('h3').id.slice(4),
          tally: [...d.querySelectorAll('summary .tally > *')].map(text) })),
        not_configured: text(document.querySelector('#results section.category > p.na-list')),
        verdict: {
          total: text(document.querySelector('.kpi-main .hero')), sevcounts: [...document.querySelectorAll('.sevcounts li')].map(text),
          coverage: [...document.querySelectorAll('[aria-labelledby=v-cov] .legend li')].map(text),
          hosts: text(document.querySelector('[aria-labelledby=v-hosts] p')) },
        before_after: [...document.querySelectorAll('tr[id^=ba-]')].map((tr) => ({ id: tr.id, cells: cells(tr) })),
        groups: [...document.querySelectorAll('#summary details.viz-group')].map((d) => ({ id: d.dataset.group, open: d.open })),
        tiles: [...document.querySelectorAll('.tile')].map((t) => [...t.children].map(text)),
        figures: [...document.querySelectorAll('figure.viz')].map((f) => ({
          group: (f.closest('details.viz-group') || {}).dataset ? f.closest('details.viz-group').dataset.group : 'execution',
          title: text(f.querySelector('figcaption h3, figcaption h4')), hidden: f.hidden,
          cap: f.querySelector('[data-cap]').hidden ? null : text(f.querySelector('[data-cap]')),
          head: [...f.querySelectorAll('[data-table] thead th')].map(text),
          rows: [...f.querySelectorAll('[data-table] tbody tr')].map(cells) })),
      };
    }, id);
    fs.writeFileSync(path.join(outDir, id + '.json'), JSON.stringify(data, null, 1) + '\n');
  }
  }
  console.log(count + ' reports, ' + (errors.length ? errors.join('; ') : 'no script errors'));
  await b.close();
})();
