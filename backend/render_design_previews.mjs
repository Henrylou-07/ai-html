import { chromium } from '@playwright/test';
import { readFile, mkdir } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
const root = fileURLToPath(new URL('..', import.meta.url));
const files = process.argv.slice(2);
const browser = await chromium.launch({headless:true});
try {
  for (const file of files) {
    const htmlPath = path.resolve(root, file);
    const html = await readFile(htmlPath, 'utf8');
    for (const width of [1920, 640, 390]) {
      const page = await browser.newPage({viewport:{width,height:1000}, deviceScaleFactor:1});
      await page.route('**/*', async route => {
        const url = new URL(route.request().url());
        if (url.hostname === 'layout.local' && /^\/[a-z0-9-]+\.svg$/i.test(url.pathname)) {
          try { await route.fulfill({contentType:'image/svg+xml',body:await readFile(path.join(root,'public',path.basename(url.pathname)))}); }
          catch { await route.abort(); }
        } else await route.abort();
      });
      await page.setContent(html.replace(/<head\b[^>]*>/i, '$&<base href="http://layout.local/">'), {waitUntil:'load'});
      const suffix = width === 640 ? '' : `-${width}`;
      const output = path.join(path.dirname(htmlPath), path.basename(htmlPath, '.html') + `-preview${suffix}.png`);
      await mkdir(path.dirname(output), {recursive:true});
      await page.screenshot({path:output, fullPage:true});
      console.log(path.relative(root, output));
      await page.close();
    }
  }
} finally { await browser.close(); }
