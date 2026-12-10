import { chromium } from '@playwright/test';
import { readFile, mkdir } from 'node:fs/promises';
const browser = await chromium.launch({headless:true});
const out='reports/live-hermes-postfix-20261209/screenshots';
await mkdir(out,{recursive:true});
for (const name of ['tc24a','tc24b']) {
 let html=await readFile(`reports/live-hermes-postfix-20261209/cases/${name}-candidate.html`,'utf8');
 html=html.replace(/<head([^>]*)>/i,'<head$1><base href="http://127.0.0.1:18762/">');
 for (const width of [1440,390]) {
  const page=await browser.newPage({viewport:{width,height:1000},deviceScaleFactor:1});
  await page.setContent(html,{waitUntil:'load',timeout:20000});
  await page.screenshot({path:`${out}/${name}-${width}.png`,fullPage:true});
  await page.close();
 }
}
await browser.close();
