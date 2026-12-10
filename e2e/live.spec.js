import { test, expect } from '@playwright/test';

test('REAL Qwen: browser confirmation, generation, application and undo', async ({ page }) => {
  test.skip(process.env.QWEN_LIVE !== '1', 'Opt-in only: calls real Qwen and consumes quota.');
  test.setTimeout(240_000);
  // No request interception and no model/transport fixtures in this test.
  const health = await page.request.get('/api/health');
  expect((await health.json()).configured).toBe(true);
  await page.goto('/');
  await page.getByRole('button', { name: 'HTML 源码', exact: true }).click();
  const source = page.getByLabel('HTML 源码编辑器');
  const original = await source.inputValue();
  await page.getByRole('button', { name: 'AI 智能编辑', exact: true }).click();
  let confirmed = 0;
  page.on('request', request => { if (request.url().endsWith('/confirm')) confirmed++; });
  await page.getByLabel('输入智能编辑要求').fill('产品主标题改成蓝色，其他部分保持不变');
  await page.getByRole('button', { name: '发送消息' }).click();
  const button = page.getByRole('button', { name: '开始生成', exact: true });
  await expect(button).toBeVisible({ timeout: 60_000 });
  expect(confirmed).toBe(0);
  await expect(source).toHaveValue(original);
  await button.click();
  await expect(page.getByText('已应用到编辑器')).toBeVisible({ timeout: 180_000 });
  expect(confirmed).toBe(1);
  const generated = await source.inputValue();
  expect(generated).not.toBe(original);
  await page.getByRole('button', { name: '可视化编辑', exact: true }).click();
  const title = page.frameLocator('iframe[title="产品详情可视化编辑器"]').locator('#product-title');
  const color = await title.evaluate(element => getComputedStyle(element).color);
  const [red, green, blue] = color.match(/\d+/g).map(Number);
  expect(blue).toBeGreaterThan(red);
  expect(blue).toBeGreaterThan(green);
  await page.screenshot({ path: 'output/playwright/live-qwen.png', fullPage: true });
  await page.getByRole('button', { name: '撤销', exact: true }).click();
  await page.getByRole('button', { name: 'HTML 源码', exact: true }).click();
  await expect(page.getByLabel('HTML 源码编辑器')).toHaveValue(original);
});
