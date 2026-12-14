const { chromium } = require('playwright');
const fs = require('fs');
const proto = process.argv[2];
const axeSrc = fs.readFileSync(require.resolve('axe-core/axe.min.js'), 'utf8');
const pages = ['/login', '/login?error=invalid', '/reports', '/reports?state=empty', '/reports?state=error', '/reports?q=zzz',
  ...process.argv.slice(3).map(i => '/reports/' + i), '/reports/20261001T053012-3c0ffee00001', '/reports/20261020T053009-badc0ffee000'];
(async () => {
  const b = await chromium.launch({ executablePath: process.env.CHROMIUM || undefined });
  const summary = {};
  for (const theme of ['light', 'dark']) for (const width of [1440, 390, 320]) {
    const ctx = await b.newContext({ viewport: { width, height: 900 } });
    const p = await ctx.newPage();
    const errs = [];
    p.on('pageerror', e => errs.push(e.message));
    await p.goto(`file://${proto}/app.html?theme=${theme}#/login`);
    await p.evaluate(() => sessionStorage.setItem('sakura.session', JSON.stringify({ name: 'tester', method: 'local' })));
    for (const entry of [...pages, ...(process.env.SCALE || '').split(',').filter(Boolean).map(i => 'S|/reports/' + i)]) {
      const scale = entry.startsWith('S|'), path = scale ? entry.slice(2) : entry;
      await p.goto(`file://${proto}/app.html?theme=${theme}&fixtures=${scale ? 'scale' : 'default'}#${path}`);
      await p.waitForTimeout(250);
      // open every details so hidden content (closed checks, closed chart groups, folded rows) is scanned too
      await p.evaluate(() => { document.querySelectorAll('details').forEach(d => d.open = true); document.querySelectorAll('[data-quiet]').forEach(b => b.click()); });
      await p.waitForTimeout(300);
      const overflow = await p.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      await p.addScriptTag({ content: axeSrc });
      const res = await p.evaluate(async () => (await axe.run(document, { runOnly: ['wcag2a', 'wcag2aa', 'wcag21aa', 'best-practice'] })).violations.map(v => ({ id: v.id, impact: v.impact, n: v.nodes.length, sample: v.nodes[0].target.join(' '), msg: (v.nodes[0].failureSummary||'').split('\n')[1] })));
      for (const v of res) { const k = v.id; summary[k] = summary[k] || { impact: v.impact, hits: [] }; summary[k].hits.push(`${theme}/${width} ${path.slice(0,40)} n=${v.n} ${v.sample} :: ${v.msg}`); }
      if (overflow > 0) console.log('OVERFLOW', theme, width, path, overflow);
    }
    if (errs.length) console.log('ERRORS', theme, width, errs);
    await ctx.close();
  }
  for (const [k, v] of Object.entries(summary)) { console.log(`\n## ${k} (${v.impact}) x${v.hits.length}`); v.hits.slice(0, 4).forEach(h => console.log('  ' + h)); }
  await b.close();
})();
