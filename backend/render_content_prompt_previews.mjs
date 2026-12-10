import { chromium } from '@playwright/test';
import { readFile, readdir } from 'node:fs/promises';
import { join } from 'node:path';

const folder = process.argv[2];
if (!folder) throw new Error('Pass the report folder');
const browser = await chromium.launch({headless: true});
try {
  const context = await browser.newContext({viewport: {width: 640, height: 900}, javaScriptEnabled: false});
  await context.route('**/*', route => route.abort());
  for (const name of (await readdir(folder)).filter(name => name.endsWith('.html'))) {
    const html = await readFile(join(folder, name), 'utf8');
    for (const width of [1920, 640, 390]) {
      const page = await context.newPage();
      await page.setViewportSize({width, height: 1000});
      await page.setContent(html, {waitUntil: 'load'});
      const suffix = width === 640 ? '' : `-${width}`;
      await page.screenshot({path: join(folder, name.replace(/\.html$/, `${suffix}.png`)), fullPage: true});
      await page.close();
    }
  }
} finally {
  await browser.close();
}
