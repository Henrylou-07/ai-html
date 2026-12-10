import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from '@playwright/test';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const out = path.join(root, 'reports', 'live-hermes-20261209');
const assets = path.join(out, 'assets');
const uploads = path.join(root, '.runtime', 'uploads');
await fs.mkdir(assets, { recursive: true });
await fs.mkdir(uploads, { recursive: true });

const initialPath = 'C:/Users/3/Desktop/排版测试素材/HTML初始示例.txt';
let source = await fs.readFile(initialPath, 'utf8');
await fs.writeFile(path.join(assets, 'source-html-original.html'), source, 'utf8');
source = source
  .replace('Product Highlights', '产品亮点')
  .replace('Product Overview', '产品介绍')
  .replace('Key Features &amp; Benefits', '产品优势')
  .replace('Technical Specifications', '技术参数')
  .replace('Typical Applications', '应用场景')
  .replace('Frequently Asked Questions', '常见问题')
  .replace('OEM &amp; Customization Services', '定制服务')
  .replace('Quality Control &amp; Packaging', '质量与包装');
source = source.replace(
  '<h2 style="margin:30px 0 12px;color:#222;font-size:22px;">\n产品优势\n</h2>',
  '<h2 style="margin:30px 0 12px;color:#222;font-size:22px;">\n产品优势\n</h2>'
);
source = source.replace(
  '<ul style="margin:10px 0 20px;padding-left:22px;color:#444;">',
  '<div class="pump-photo"><img src="/uploads/industrial-pump.png" alt="Industrial stainless steel centrifugal pump" style="display:block;max-width:520px;width:100%;height:auto;border-radius:4px;"></div>\n<ul style="margin:10px 0 20px;padding-left:22px;color:#444;">'
);
source = source.replace(
  '<h2 style="margin:30px 0 12px;padding-bottom:8px;border-bottom:1px solid #ddd;color:#222;font-size:22px;">\n应用场景\n</h2>',
  '<h2 style="margin:30px 0 12px;padding-bottom:8px;border-bottom:1px solid #ddd;color:#222;font-size:22px;">\n应用场景\n</h2>\n<img src="/uploads/pump-installation.png" alt="Centrifugal pump installation in a water treatment facility" style="display:block;max-width:620px;width:100%;height:auto;margin:12px 0;border-radius:4px;">'
);
source = source.replace(
  '<a href="mailto:sales@example.com"',
  '<p><a href="https://example.com/industrial-pump-catalog.pdf">下载规格书</a></p>\n<a href="mailto:sales@example.com"'
).replace('>\nContact Sales\n</a>', '>\n联系我们\n</a>');

await fs.writeFile(path.join(assets, 'base-pump.html'), source, 'utf8');
await fs.copyFile(path.join(assets, 'industrial-pump.png'), path.join(uploads, 'industrial-pump.png'));
await fs.copyFile(path.join(assets, 'pump-installation.png'), path.join(uploads, 'pump-installation.png'));

const seoHtml = `<!doctype html><meta charset="utf-8"><title>SEO Settings</title><style>body{font:16px Arial;background:#f4f6f8;padding:42px;color:#243047}.card{width:760px;margin:auto;background:white;border:1px solid #d8dee8;border-radius:12px;padding:30px}h1{font-size:24px}.row{display:flex;justify-content:space-between;align-items:center;border-top:1px solid #e5e8ee;padding:18px 0}.switch{width:52px;height:28px;border-radius:20px;background:#22ad6b;position:relative}.switch:after{content:'';position:absolute;width:22px;height:22px;border-radius:100%;background:white;right:3px;top:3px}.muted{color:#67758a}</style><div class="card"><h1>SEO Settings</h1><div class="row"><div><b>Search engine indexing</b><div class="muted">Allow search engines to index this page</div></div><div class="switch"></div></div><div class="row"><div><b>Canonical URL</b><div class="muted">Set the preferred page URL</div></div><span>https://example.com/pump</span></div></div>`;
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1000, height: 600 }, deviceScaleFactor: 1 });
await page.setContent(seoHtml);
await page.screenshot({ path: path.join(assets, 'seo-settings.png'), fullPage: true });
await page.setContent(`<!doctype html><meta charset="utf-8"><style>body{font:16px Arial;padding:40px;color:#243047}h2{margin:0 0 18px}table{width:680px;border-collapse:collapse}th,td{padding:14px;border:1px solid #d5dbe5;text-align:left}th{background:#edf2f8}</style><h2>技术参数</h2><table><tr><th>参数</th><th>数值</th></tr><tr><td>材质</td><td>304 不锈钢</td></tr><tr><td>适用介质</td><td>清水</td></tr><tr><td>电源</td><td>可配置</td></tr></table>`);
await page.screenshot({ path: path.join(assets, 'tech-specs.png'), fullPage: true });

const refs = [
  ['reference-layout-2.png', `<div style="display:flex;gap:22px;padding:28px;background:#f5f7fb"><div style="flex:1;background:white;border-radius:16px;padding:24px"><div style="height:180px;background:#dbeafe;border-radius:12px"></div><h2>Product overview</h2><p>Technical summary and application details.</p></div><div style="flex:1;background:#0f172a;color:white;border-radius:16px;padding:24px"><h2>Specifications</h2><p>Material · Connection · Operation</p><button>Request a quote</button></div></div>`],
  ['reference-layout-3.png', `<div style="padding:30px;background:#111827;color:white"><h1>Industrial Pump</h1><div style="display:grid;grid-template-columns:repeat(3,1fr);gap:18px"><section style="background:#1f2937;padding:20px;border-top:4px solid #f97316"><h2>Reliable flow</h2><p>Designed for continuous water transfer.</p></section><section style="background:#1f2937;padding:20px;border-top:4px solid #38bdf8"><h2>Flexible setup</h2><p>Configurations can follow project needs.</p></section><section style="background:#1f2937;padding:20px;border-top:4px solid #a3e635"><h2>Applications</h2><p>Water systems and industrial circulation.</p></section></div></div>`],
];
for (const [name, body] of refs) {
  await page.setContent(`<!doctype html><meta charset="utf-8"><style>body{margin:0;font:16px Arial;line-height:1.5}h1,h2{margin:0 0 12px}p{color:#667085}</style>${body}`);
  await page.screenshot({ path: path.join(assets, name), fullPage: true });
}
await browser.close();
console.log(`Prepared baseline HTML and ${3 + refs.length} screenshots/assets at ${out}`);
