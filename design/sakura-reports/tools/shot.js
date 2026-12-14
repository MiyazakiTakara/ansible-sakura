// usage: node shot.js <protoDir> <outDir> name|hashPath|theme|width|full [...]
const { chromium } = require('playwright');
const [proto, out, ...specs] = process.argv.slice(2);
(async () => {
  const b = await chromium.launch({ executablePath: process.env.CHROMIUM || undefined });
  for (const spec of specs) {
    const [name, path, theme, width, full, action] = spec.split('|');
    const ctx = await b.newContext({ viewport: { width: +width, height: +width < 600 ? 844 : 900 }, deviceScaleFactor: 1 });
    const p = await ctx.newPage();
    await p.goto(`${proto.startsWith('http') ? proto : 'file://' + proto}/app.html?theme=${theme}#/login`);
    if (!path.startsWith('/login')) await p.evaluate(() => sessionStorage.setItem('sakura.session', JSON.stringify({ name: 'a.kowalska', method: 'sso' })));
    await p.goto(`${proto.startsWith('http') ? proto : 'file://' + proto}/app.html?theme=${theme}#${path}`);
    await p.waitForTimeout(400);
    if (action) { await p.evaluate(action); await p.waitForTimeout(300); }
    await p.screenshot({ path: `${out}/${name}.png`, fullPage: full === 'full' });
    await ctx.close();
  }
  await b.close();
})();
