import { chromium } from 'playwright';
import { readFile, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
const dir = fileURLToPath(new URL('./', import.meta.url));
const cases = ['pump-relayout', 'packaging-relayout', 'packaging-expansion-plus-layout'];
const browser = await chromium.launch({ headless: true });
const report=[];
for (const name of cases) {
  const page=await browser.newPage({viewport:{width:1920,height:1100}});
  await page.goto('http://127.0.0.1:18761/');
  const html=await readFile(`${dir}${name}-generated.html`,'utf8');
  await page.getByRole('button',{name:'HTML 源码',exact:true}).click();
  await page.getByLabel('HTML 源码编辑器').fill(html);
  await page.getByRole('button',{name:'预览',exact:true}).click();
  const frame=page.frameLocator('iframe[title="产品详情预览"]');
  await frame.locator('body').waitFor();
  const widths=[];
  for(const width of [1920,390]){
    await page.setViewportSize({width,height:1100});
    const metrics=await frame.locator('body').evaluate(body=>({viewport:innerWidth,bodyWidth:body.clientWidth,scrollWidth:body.scrollWidth,
      images:[...body.querySelectorAll('img')].map(img=>({src:img.getAttribute('src'),complete:img.complete,naturalWidth:img.naturalWidth})),
      tables:[...body.querySelectorAll('table')].map(t=>({width:Math.round(t.getBoundingClientRect().width),parentWidth:Math.round(t.parentElement.getBoundingClientRect().width),parentOverflow:getComputedStyle(t.parentElement).overflowX}))}));
    widths.push(metrics);
    await page.screenshot({path:`${dir}${name}-generated-${width}.png`,fullPage:true});
  }
  report.push({name,widths});
  await page.close();
}
await writeFile(`${dir}rendered-metrics.json`,JSON.stringify(report,null,2));
console.log(JSON.stringify(report,null,2));
await browser.close();
