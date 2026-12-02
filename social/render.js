// Render social cards to PNG with the pre-installed Playwright Chromium.
// Usage: node social/render.js jobs.json   (jobs: [{card:{...}, out:"path.png"}])
const { chromium } = require('playwright');
const fs = require('fs'), path = require('path');
(async () => {
  const jobs = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
  const tpl = fs.readFileSync(path.join(__dirname, 'templates', 'card.html'), 'utf8');
  const browser = await chromium.launch({ args: ['--allow-file-access-from-files'] });
  const ctx = await browser.newContext({ deviceScaleFactor: 1 });
  const page = await ctx.newPage();
  page.on('pageerror', e => console.error('card error:', e.message));
  for (const j of jobs) {
    const [w, h] = j.card.size;
    await page.setViewportSize({ width: w, height: h });
    const html = tpl.replace('INTER_FONT', j.font).replace('<script>', `<script>window.CARD=${JSON.stringify(j.card)};</script><script>`);
    const tmp = j.out.replace(/\.png$/, '.html');
    fs.writeFileSync(tmp, html);
    await page.goto('file://' + tmp);
    await page.waitForSelector('body[data-ready="1"]', { timeout: 30000 });
    await page.screenshot({ path: j.out, type: 'png' });
    fs.unlinkSync(tmp);
    console.log('rendered', path.basename(j.out));
  }
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
