import { readFile, writeFile } from 'node:fs/promises';
import { chromium } from '@playwright/test';
const dir='reports/live-mobile-clipping-20261102';
const html=await readFile(`${dir}/result.html`,'utf8');
const browser=await chromium.launch({headless:true});
const outputs=[];
try {
  for (const width of [1920,1021,390]) {
    const page=await browser.newPage({viewport:{width,height:1000},deviceScaleFactor:1});
    await page.setContent(html.replace(/<head\b[^>]*>/i, '$&<base href="http://127.0.0.1:18761/">'),{waitUntil:'load',timeout:30000});
    await page.evaluate(()=>Promise.all([...document.images].map(img=>img.decode().catch(()=>{}))));
    const metrics=await page.evaluate(()=>({viewport:innerWidth,documentWidth:document.documentElement.scrollWidth,bodyWidth:document.body.scrollWidth,tableCount:document.querySelectorAll('table').length,tables:[...document.querySelectorAll('table')].map(t=>({width:Math.round(t.getBoundingClientRect().width),scrollWidth:t.scrollWidth,parentOverflowX:getComputedStyle(t.parentElement).overflowX})),images:[...document.images].map(i=>({src:i.getAttribute('src'),loaded:i.complete&&i.naturalWidth>0,width:Math.round(i.getBoundingClientRect().width)}))}));
    await page.screenshot({path:`${dir}/render-${width}px.png`,fullPage:true});
    outputs.push(metrics);
    await page.close();
  }
} finally { await browser.close(); }
await writeFile(`${dir}/render-metrics.json`,JSON.stringify(outputs,null,2),'utf8');
console.log(JSON.stringify(outputs));
