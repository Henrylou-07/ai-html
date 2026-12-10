import { chromium } from '@playwright/test';
import fs from 'node:fs/promises';
import path from 'node:path';
const dir = path.resolve('reports/full-function-test/run-20261029-110847');
const base = 'http://127.0.0.1:18763/';
const files = (await fs.readdir(dir)).filter(n => n.endsWith('.html') && (/-after\.html$|-current\.html$/.test(n)) && !n.includes('before'));
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1920, height: 1200 }, deviceScaleFactor: 1 });
const all = [];
for (const file of files) {
  const html = await fs.readFile(path.join(dir, file), 'utf8');
  for (const width of [1920, 898, 390]) {
    await page.setViewportSize({ width, height: 1200 });
    await page.goto(base, { waitUntil: 'domcontentloaded' });
    await page.setContent(html, { waitUntil: 'load', timeout: 30000 });
    await page.waitForTimeout(250);
    const metrics = await page.evaluate(() => {
      const b = document.body;
      const e = document.documentElement;
      const h1 = b.querySelector('h1');
      const imgs = [...b.querySelectorAll('img')];
      return {
        viewportWidth: e.clientWidth,
        bodyWidth: b.clientWidth,
        bodyScrollWidth: b.scrollWidth,
        horizontalOverflow: b.scrollWidth > e.clientWidth + 2,
        textLength: b.innerText.length,
        imageCount: imgs.length,
        brokenImages: imgs.filter(i => !i.complete || i.naturalWidth === 0).map(i => i.getAttribute('src')),
        tableCount: b.querySelectorAll('table').length,
        links: [...b.querySelectorAll('a[href]')].map(a => a.href),
        h1Color: h1 ? getComputedStyle(h1).color : null,
        bodyColor: getComputedStyle(b).color
      };
    });
    const stem = file.replace(/\.html$/, '');
    const screenshot = `${stem}-full-${width}.png`;
    await page.screenshot({ path: path.join(dir, screenshot), fullPage: true, animations: 'disabled' });
    all.push({ file, width, screenshot, ...metrics });
  }
}
await fs.writeFile(path.join(dir, 'full-render-metrics.json'), JSON.stringify(all, null, 2));
await browser.close();
console.log(JSON.stringify({ files: files.length, renders: all.length, overflows: all.filter(x => x.horizontalOverflow).map(x => [x.file, x.width]), broken: all.filter(x => x.brokenImages.length).map(x => [x.file, x.width, x.brokenImages]) }));
