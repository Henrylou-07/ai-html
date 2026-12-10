import { chromium } from 'playwright';
import { mkdir, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';

const base = 'http://127.0.0.1:18761/';
const output = fileURLToPath(new URL('./', import.meta.url));
await mkdir(output, { recursive: true });

const docs = {
  pump: `<!doctype html><html><head><meta charset="utf-8"><title>CP-750 centrifugal pump</title></head><body style="font-family:Arial,sans-serif;color:#263442;line-height:1.65;background:#f6f8fa"><main style="max-width:1120px;margin:0 auto;padding:36px 28px"><header><p>PROCESS EQUIPMENT / CP SERIES</p><h1>CP-750 Stainless Steel Centrifugal Pump</h1><p>Industrial centrifugal pump for fluid transfer applications.</p></header><section id="overview"><h2>Product Overview</h2><div style="display:flex;gap:32px;align-items:center"><div style="flex:1"><p>The CP-750 is listed with a 304 stainless steel material specification and a 750 W motor. The supplied product information identifies a high-efficiency motor, precision-balanced impeller and mechanical seal.</p><p>Model: CP-750. Voltage: 220 V / 50 Hz. Flow rate: 120 L/min. Maximum head: 28 m.</p></div><img src="/product-pump.svg" alt="CP-750 centrifugal pump product view" style="width:42%;height:auto"></div></section><section id="features"><h2>Key Features</h2><ul><li>High-efficiency motor</li><li>Precision-balanced impeller</li><li>Mechanical seal</li></ul></section><section id="specs"><h2>Technical Data</h2><table style="width:100%;border-collapse:collapse"><thead><tr><th>Parameter</th><th>Specification</th></tr></thead><tbody><tr><td>Model</td><td>CP-750</td></tr><tr><td>Rated power</td><td>750 W</td></tr><tr><td>Flow rate</td><td>120 L/min</td></tr><tr><td>Maximum head</td><td>28 m</td></tr><tr><td>Voltage</td><td>220 V / 50 Hz</td></tr><tr><td>Material</td><td>304 stainless steel</td></tr><tr><td>Mechanical features</td><td>Precision-balanced impeller; mechanical seal</td></tr></tbody></table></section><section id="procurement"><h2>Procurement Information</h2><p>Contact the product team for a quotation and further product information.</p><a href="https://www.ueeshop.com/">Contact our team</a></section></main></body></html>`,
  packaging: `<!doctype html><html><head><meta charset="utf-8"><title>Barrier Packaging Film</title></head><body style="font-family:Arial,sans-serif;color:#203040;background:#fff;line-height:1.7"><main style="max-width:1180px;margin:0 auto;padding:40px 32px"><header id="intro"><p>FLEXIBLE MATERIALS / SERIES BF-28</p><h1>BF-28 Multilayer Barrier Packaging Film</h1><p>Three-layer co-extruded film supplied in roll form for industrial packaging converters.</p><p>Available structure: PET / EVOH / PE. Printed version: up to 6 colors. The following details are provided for purchaser review.</p></header><section id="construction"><h2>Film Construction</h2><p>The material structure is listed as PET, EVOH and PE. Layer order and nominal thickness are specified in the technical schedule below. The film is supplied as rolls with a 500 mm nominal width and 800 m nominal length.</p><ol><li>Outer layer: PET, 12 μm</li><li>Barrier layer: EVOH, 5 μm</li><li>Seal layer: PE, 60 μm</li></ol></section><section id="printing"><h2>Printing and Supply</h2><p>Printed orders support up to 6 colors. Artwork files are reviewed before production. Core diameter, roll direction and winding details are confirmed against the purchaser's order before shipment.</p><p>For technical review, quote reference BF-28 and identify the required roll width, length and printed or unprinted version.</p></section><section id="technical"><h2>Technical Schedule</h2><table style="width:100%;border-collapse:collapse"><thead><tr><th>Specification</th><th>Value</th><th>Unit / Note</th></tr></thead><tbody><tr><td>Structure</td><td>PET / EVOH / PE</td><td>3 layers</td></tr><tr><td>PET thickness</td><td>12</td><td>μm</td></tr><tr><td>EVOH thickness</td><td>5</td><td>μm</td></tr><tr><td>PE thickness</td><td>60</td><td>μm</td></tr><tr><td>Nominal roll width</td><td>500</td><td>mm</td></tr><tr><td>Nominal roll length</td><td>800</td><td>m</td></tr><tr><td>Maximum print colors</td><td>6</td><td>colors</td></tr><tr><td>Supply format</td><td>Roll</td><td>Core details by order</td></tr></tbody></table></section><section id="ordering"><h2>Order Review</h2><p>Confirm structure, dimensions, print artwork and winding requirements in the order specification.</p><a href="https://example.com/bf28-specification">Download BF-28 specification sheet</a></section></main></body></html>`,
  sensor: `<!doctype html><html><head><meta charset="utf-8"><title>RTD Temperature Sensor</title></head><body style="font-family:Arial,sans-serif;color:#182a38;line-height:1.65;background:#f3f5f6"><main style="max-width:1080px;margin:0 auto;padding:32px"><header id="sensor-title"><p>INSTRUMENTATION / RTD SERIES</p><h1>RTD-PT100 Industrial Temperature Sensor</h1><p>Resistance temperature detector with Pt100 element, stainless steel probe and threaded process connection.</p></header><section id="product"><div style="display:flex;gap:28px;align-items:flex-start"><div style="flex:1"><h2>Product Description</h2><p>The RTD-PT100 is supplied with a Pt100 sensing element and a 316L stainless steel probe. The probe is 100 mm long and 6 mm in diameter. The product data identifies a 1/2 inch NPT process connection and a 2 m shielded cable.</p><p>Temperature range: -50 to 250 °C. Accuracy class: Class A. Lead configuration: 3-wire.</p></div><img src="/industrial-controller.svg" alt="RTD-PT100 temperature measurement instrument" style="width:320px;max-width:42%;height:auto"></div></section><section id="specifications"><h2>Specifications</h2><div style="overflow-x:auto"><table style="width:100%;min-width:680px;border-collapse:collapse"><thead><tr><th>Item</th><th>Specification</th></tr></thead><tbody><tr><td>Model</td><td>RTD-PT100</td></tr><tr><td>Sensing element</td><td>Pt100</td></tr><tr><td>Accuracy class</td><td>Class A</td></tr><tr><td>Probe material</td><td>316L stainless steel</td></tr><tr><td>Probe length</td><td>100 mm</td></tr><tr><td>Probe diameter</td><td>6 mm</td></tr><tr><td>Temperature range</td><td>-50 to 250 °C</td></tr><tr><td>Process connection</td><td>1/2 inch NPT</td></tr><tr><td>Cable</td><td>2 m shielded cable</td></tr><tr><td>Lead configuration</td><td>3-wire</td></tr></tbody></table></div></section><section id="installation"><h2>Installation Notes</h2><p>Check the probe length, process connection and cable termination against the installation drawing before ordering. The sensing element, accuracy class and temperature range are listed in the product specification.</p><p>For inquiries, provide model RTD-PT100 and identify the required cable and connection details.</p><a href="mailto:sales@example.com">sales@example.com</a></section></main></body></html>`,
};

const scenarios = [
  { id: 'pump-relayout', html: docs.pump, request: '请把这份工业泵详情整体重新排版，做成专业 B2B 工业设备目录风格。首屏突出型号和产品图，中段让产品信息与特征层次清楚，规格数据便于采购快速查阅。构图可以明显调整，但保留全部原文、图片、链接和表格数据，不新增产品信息。' },
  { id: 'packaging-relayout', html: docs.packaging, request: '请为这款多层包装膜整体重新设计页面，采用清晰的材料结构与采购技术资料表达。可以重新组织现有分区和规格表视觉层次，不要套重复卡片；保留每项原文、参数及对应关系、链接，不补充材料性能。' },
  { id: 'sensor-style-preserve-layout', html: docs.sensor, request: '保持当前 RTD-PT100 页面整体构图、模块顺序和图文位置，只优化颜色、字体层级、表格表头及信息重点，确保 390px 手机上宽表格可以横向查看。不得改写文案、参数、图片或链接。' },
  { id: 'pump-local-title-style', html: docs.pump, request: '把产品主标题文字颜色改成深蓝色，其他内容和样式保持不变。', task: 'local-style' },
  { id: 'packaging-expansion-plus-layout', html: docs.packaging, request: '请在“Order Review”现有采购说明中扩写两句，并将这一分区改成左侧说明、右侧采购要点的布局。可新增的事实仅有：Minimum order quantity: 500 kg；Estimated lead time: 25 working days。其他文案和规格数据原样保留，不添加付款、运输或认证承诺。' },
];

const browser = await chromium.launch({ headless: true });
const results = [];
async function getSource(page) {
  await page.getByRole('button', { name: 'HTML 源码', exact: true }).click();
  return page.getByLabel('HTML 源码编辑器').inputValue();
}
async function setSource(page, html) {
  await page.getByRole('button', { name: 'HTML 源码', exact: true }).click();
  await page.getByLabel('HTML 源码编辑器').fill(html);
  await page.getByRole('button', { name: '可视化编辑', exact: true }).click();
}
async function runScenario(scenario) {
  const page = await browser.newPage({ viewport: { width: 1920, height: 1100 } });
  const calls = { messages: 0, confirms: 0 };
  const started = Date.now();
  page.on('request', request => {
    if (request.url().includes('/messages') && request.method() === 'POST') calls.messages++;
    if (request.url().endsWith('/confirm') && request.method() === 'POST') calls.confirms++;
  });
  try {
    await page.goto(base);
    if (scenario.empty) {
      await setSource(page, '');
      await page.getByRole('button', { name: 'AI 智能编辑', exact: true }).click();
      await page.getByText('查看示例产品资料').click();
    } else {
      await setSource(page, scenario.html);
      await page.getByRole('button', { name: 'AI 智能编辑', exact: true }).click();
    }
    await page.getByLabel('输入智能编辑要求').fill(scenario.request);
    await page.getByRole('button', { name: '发送消息' }).click();
    const confirmButton = page.getByRole('button', { name: '开始生成', exact: true });
    await confirmButton.waitFor({ state: 'visible', timeout: 90_000 }).catch(() => {});
    const plan = await page.locator('body').innerText();
    if (!(await confirmButton.isVisible().catch(() => false))) {
      const response = { id: scenario.id, status: 'no_confirmation', elapsed_ms: Date.now() - started, calls, body: plan.slice(-2500) };
      results.push(response);
      await writeFile(`${output}\\${scenario.id}-page-before-confirm.png`, await page.screenshot({ fullPage: true }));
      return;
    }
    await writeFile(`${output}${scenario.id}-confirmation.txt`, (await page.locator('.confirmation-card').last().innerText().catch(() => '')) + '\n\n' + plan.slice(-2500));
    await confirmButton.click();
    await page.locator('.generation-card').last().getByText(/已应用到编辑器|生成成功|生成结果未应用|生成失败|HTML 校验失败/).waitFor({ state: 'visible', timeout: 300_000 }).catch(() => {});
    const pageText = await page.locator('body').innerText();
    const outputHtml = await getSource(page);
    await writeFile(`${output}${scenario.id}-source.html`, scenario.html || '');
    await writeFile(`${output}${scenario.id}-result.html`, outputHtml);
    await page.screenshot({ path: `${output}${scenario.id}-desktop.png`, fullPage: true });
    const validation = { desktop: null, mobile: null };
    for (const width of [1920, 390]) {
      await page.setViewportSize({ width, height: 1100 });
      await page.getByRole('button', { name: '预览', exact: true }).click();
      const frame = page.frameLocator('iframe[title="产品详情预览"]');
      await frame.locator('body').waitFor();
      const metrics = await frame.locator('body').evaluate(body => {
        const tables = [...body.querySelectorAll('table')].map(table => ({
          width: Math.round(table.getBoundingClientRect().width),
          parentWidth: Math.round(table.parentElement.getBoundingClientRect().width),
          scrollParent: getComputedStyle(table.parentElement).overflowX,
        }));
        return { viewport: innerWidth, bodyWidth: body.clientWidth, bodyScrollWidth: body.scrollWidth,
          textLength: body.innerText.length, images: [...body.querySelectorAll('img')].map(img => ({src:img.getAttribute('src'),complete:img.complete,naturalWidth:img.naturalWidth})), tables };
      });
      validation[width === 1920 ? 'desktop' : 'mobile'] = metrics;
      await page.screenshot({ path: `${output}${scenario.id}-${width}.png`, fullPage: true });
      await page.getByRole('button', { name: '可视化编辑', exact: true }).click();
    }
    results.push({ id: scenario.id, status: pageText.includes('已应用到编辑器') ? 'applied' : 'not_applied', elapsed_ms: Date.now() - started,
      calls, plan: plan.slice(-1200), end_state: pageText.slice(-1600), html_chars: outputHtml.length, sha256: createHash('sha256').update(outputHtml).digest('hex'), validation });
  } catch (error) {
    results.push({ id: scenario.id, status: 'error', elapsed_ms: Date.now() - started, calls, error: String(error) });
    await page.screenshot({ path: `${output}${scenario.id}-error.png`, fullPage: true }).catch(() => {});
  } finally {
    await page.close();
    await writeFile(`${output}results.json`, JSON.stringify(results, null, 2));
  }
}

scenarios.unshift({ id: 'pump-description-empty-editor', empty: true, request: '使用示例产品资料，为 Industrial Centrifugal Pump 写一篇完整详细、专业可信的英文 B2B 产品详情。覆盖已提供的型号、材质、流量、扬程、功率、电压和特点，让采购人员容易查阅；不增加资料未提供的性能、应用或认证。' });
for (const scenario of scenarios) {
  console.log(`START ${scenario.id}`);
  await runScenario(scenario);
  console.log(`DONE ${scenario.id}: ${results.at(-1)?.status} ${results.at(-1)?.elapsed_ms}ms`);
}
await browser.close();
