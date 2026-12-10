import { test, expect } from "@playwright/test";
import { readFileSync } from "node:fs";

const sse = (events) => events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join("");
const httpsAssetsHTML = readFileSync(new URL("./fixtures/rich-text-https-assets.html", import.meta.url), "utf8");
const localUploadsHTML = readFileSync(new URL("./fixtures/rich-text-local-uploads.html", import.meta.url), "utf8");

async function loadDocument(page, html) {
  await page.addInitScript((value) => { window.__editorFixtureHTML = value; }, html);
}

async function applyDocumentFixture(page) {
  const html = await page.evaluate(() => window.__editorFixtureHTML);
  await page.getByRole("button", { name: "HTML 源码", exact: true }).click();
  await page.getByLabel("HTML 源码编辑器").fill(html);
  await page.getByRole("button", { name: "可视化编辑", exact: true }).click();
}

test("HTTPS rich-text fixture previews and persists the full document", async ({ page }) => {
  const fullDocument = `<!doctype html><html><body style="font-family:Arial,sans-serif;color:#25333e;background-color:#f5f7f8">${httpsAssetsHTML}</body></html>`;
  await loadDocument(page, fullDocument);
  await page.route("https://cdn.shopify.com/**", (route) => route.fulfill({
    status: 200, contentType: "image/png", body: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=", "base64"),
  }));
  await page.goto("/");
  await applyDocumentFixture(page);
  await page.getByRole("button", { name: "预览", exact: true }).click();
  const frame = page.frameLocator('iframe[title="产品详情预览"]');
  await expect(frame.locator("table")).toHaveCount(1);
  for (const width of [1920, 390]) {
    await page.setViewportSize({ width, height: 1000 });
    const rendered = await frame.locator("body").evaluate((body) => ({
      width: body.clientWidth,
      scrollWidth: body.scrollWidth,
      images: [...body.querySelectorAll("img")].map((image) => image.getAttribute("src")),
      flexContainers: body.querySelectorAll('[style*="display:flex"]').length,
    }));
    expect(rendered.scrollWidth).toBeLessThanOrEqual(rendered.width + 2);
    expect(rendered.images).toHaveLength(2);
    expect(rendered.flexContainers).toBeGreaterThan(0);
  }
  await page.getByRole("button", { name: "HTML 源码", exact: true }).click();
  await expect(page.getByLabel("HTML 源码编辑器")).toHaveValue(fullDocument.replace(/\r\n/g, "\n"));
  await page.reload();
  await page.getByRole("button", { name: "HTML 源码", exact: true }).click();
  await expect(page.getByLabel("HTML 源码编辑器")).toHaveValue(/Industrial Stainless Steel Centrifugal Pump/);
});

test("HTML source copy puts the rich-text fragment markup on the plain-text clipboard", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const html = '<!doctype html><html><body style="color:#123"><div style="display:flex"><h2>Source text</h2></div></body></html>';
  await loadDocument(page, html);
  await page.goto("/");
  await applyDocumentFixture(page);
  await page.getByRole("button", { name: "复制 HTML 源码", exact: true }).click();
  await expect(page.getByText(/已复制 HTML 源码/)).toBeVisible();
  const source = await page.evaluate(() => navigator.clipboard.readText());
  expect(source).toMatch(/^<div\s+style=/i);
  expect(source).toContain("color:#123");
  expect(source).toContain("display:flex");
  expect(source).toContain("<h2>Source text</h2>");
  expect(source).not.toMatch(/<(?:html|head|body)(?:\s|>)/i);
});

test("pasting a rich-text clipboard fragment keeps its text, image, table and inline styling", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await loadDocument(page, "<!doctype html><html><body><p>Start</p></body></html>");
  await page.goto("/");
  await applyDocumentFixture(page);
  await page.evaluate(async () => {
    const html = '<div style="font-family:Arial,sans-serif;color:#123"><p style="color:#0a0">Pasted content</p><img src="https://cdn.example.com/item.png" alt="Item"><table><tr><td>Model</td><td>A-1</td></tr></table></div>';
    await navigator.clipboard.write([new ClipboardItem({
      "text/html": new Blob([html], { type: "text/html" }),
      "text/plain": new Blob(["Pasted content Model A-1"], { type: "text/plain" }),
    })]);
  });
  const frame = page.frameLocator('iframe[title="产品详情可视化编辑器"]');
  await frame.locator("body").evaluate((body) => {
    body.focus();
    const range = body.ownerDocument.createRange();
    range.selectNodeContents(body);
    range.collapse(false);
    const selection = body.ownerDocument.defaultView.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  });
  await page.keyboard.press("Control+V");
  await expect(frame.locator("body")).toContainText("Pasted content");
  await expect(frame.locator("img[alt='Item']")).toHaveCount(1);
  await expect(frame.locator("table td")).toHaveCount(2);
  expect(await frame.getByText("Pasted content").evaluate((node) => getComputedStyle(node).color)).toBe("rgb(0, 170, 0)");
  await page.getByRole("button", { name: "HTML 源码", exact: true }).click();
  const source = await page.getByLabel("HTML 源码编辑器").inputValue();
  expect(source).toContain("font-family:Arial");
  expect(source).toContain("rgb(0, 170, 0)");
  expect(source).toContain("https://cdn.example.com/item.png");
  expect(source).toContain("<table");
});

test("local rich-text fixture renders and refresh resets the demo document", async ({ page }) => {
  await loadDocument(page, localUploadsHTML);
  await page.route("**/uploads/**", (route) => route.fulfill({
    status: 200, contentType: "image/png", body: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=", "base64"),
  }));
  await page.goto("/");
  await applyDocumentFixture(page);
  const frame = page.frameLocator('iframe[title="产品详情可视化编辑器"]');
  await expect(frame.locator("h1").first()).toContainText("Industrial Stainless Steel Centrifugal Pump");
  await expect(frame.locator("table")).toHaveCount(1);

  for (const width of [1920, 390]) {
    await page.setViewportSize({ width, height: 1000 });
    const rendered = await frame.locator("body").evaluate((body) => ({
      width: body.clientWidth,
      scrollWidth: body.scrollWidth,
      headingColor: getComputedStyle(body.querySelector("h1")).color,
      sectionBackground: getComputedStyle(body.querySelector("section")).backgroundColor,
      images: [...body.querySelectorAll("img")].map((image) => image.getAttribute("src")),
      tableRows: body.querySelectorAll("table tr").length,
    }));
    expect(rendered.scrollWidth).toBeLessThanOrEqual(rendered.width + 1);
    expect(rendered.headingColor).toBe("rgb(255, 255, 255)");
    expect(rendered.sectionBackground).toBe("rgb(26, 46, 53)");
    expect(rendered.images).toHaveLength(2);
    expect(rendered.tableRows).toBeGreaterThan(0);
  }

  await page.getByRole("button", { name: "HTML 源码", exact: true }).click();
  await expect(page.getByLabel("HTML 源码编辑器")).toHaveValue(localUploadsHTML.replace(/\r\n/g, "\n"));
  await page.reload();
  await expect(page.frameLocator('iframe[title="产品详情可视化编辑器"]').locator("h1").first()).toContainText("Industrial Stainless Steel Centrifugal Pump");
});

test("generation is not applied when safe HTML processing would drop core media", async ({ page }) => {
  let source;
  let sessionCount = 0;
  await loadDocument(page, localUploadsHTML);
  await page.route("**/api/sessions", (route) => route.fulfill({ json: { session_id: `guard-session-${++sessionCount}` } }));
  await page.route("**/api/sessions/*/messages", (route) => {
    source = route.request().postDataJSON();
    return route.fulfill({ contentType: "text/event-stream", body: sse([
      { type: "confirmation", operation: { id: "guard-op", task_type: "relayout", summary: "重新排版" } }, { type: "done" },
    ]) });
  });
  await page.route("**/api/sessions/*/confirm", (route) => route.fulfill({ json: { job_id: "guard-job" } }));
  await page.route("**/api/sessions/*/jobs/guard-job", (route) => route.fulfill({ json: {
    id: "guard-job", operation: { task_type: "relayout" }, status: "succeeded", snapshot: { source: source.html, version: source.version },
    result_html: localUploadsHTML.replace(/<img[^>]+>/, ""),
  } }));
  await page.goto("/");
  await applyDocumentFixture(page);
  await page.getByRole("button", { name: "AI 智能编辑" }).click();
  await page.getByLabel("输入智能编辑要求").fill("重新排版");
  await page.getByRole("button", { name: "发送消息" }).click();
  await page.getByRole("button", { name: "开始生成" }).click();
  await expect(page.getByText(/生成结果未应用，原内容已保留.*图片/)).toBeVisible();
  await page.getByRole("button", { name: "HTML 源码", exact: true }).click();
  await expect(page.getByLabel("HTML 源码编辑器")).toHaveValue(localUploadsHTML.replace(/\r\n/g, "\n"));
});

test("relayout applies when it changes text order but preserves every visible text item", async ({ page }) => {
  const original = "<!doctype html><html><body><p>Minimum Order Quantity: 10 Units</p><p>Estimated Lead Time: 15 Days</p></body></html>";
  const result = "<!doctype html><html><body><div style=\"display:flex;gap:24px\"><p>Minimum Order Quantity:</p><p>Estimated Lead Time:</p><strong>10 Units 15 Days</strong></div></body></html>";
  let source;
  await loadDocument(page, original);
  await page.route("**/api/sessions", (route) => route.fulfill({ json: { session_id: "order-session" } }));
  await page.route("**/api/sessions/*/messages", (route) => {
    source = route.request().postDataJSON();
    return route.fulfill({ contentType: "text/event-stream", body: sse([
      { type: "confirmation", operation: { id: "order-op", task_type: "relayout", summary: "重新排版" } }, { type: "done" },
    ]) });
  });
  await page.route("**/api/sessions/*/confirm", (route) => route.fulfill({ json: { job_id: "order-job" } }));
  await page.route("**/api/sessions/*/jobs/order-job", (route) => route.fulfill({ json: {
    id: "order-job", operation: { task_type: "relayout" }, status: "succeeded",
    snapshot: { source: source.html, version: source.version }, result_html: result,
  } }));
  await page.goto("/");
  await applyDocumentFixture(page);
  await page.getByRole("button", { name: "AI 智能编辑" }).click();
  await page.getByLabel("输入智能编辑要求").fill("重新排版");
  await page.getByRole("button", { name: "发送消息" }).click();
  await page.getByRole("button", { name: "开始生成" }).click();
  await expect(page.getByText("AI 修改已应用，可随时撤销")).toBeVisible();
  await page.getByRole("button", { name: "HTML 源码", exact: true }).click();
  await expect(page.getByLabel("HTML 源码编辑器")).toHaveValue(result);
});

test("HTML source copy refuses to silently drop unsafe media", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await loadDocument(page, '<!doctype html><html><body><h1>Product</h1><img src="javascript:alert(1)" alt="Product photo"></body></html>');
  await page.goto("/");
  await applyDocumentFixture(page);
  await page.evaluate(() => navigator.clipboard.writeText("clipboard sentinel"));

  await page.getByRole("button", { name: "复制 HTML 源码", exact: true }).click();

  await expect(page.getByText(/复制已取消.*丢失.*图片/)).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe("clipboard sentinel");
});

test("opening the assistant is passive; edits and undo survive refresh", async ({ page }) => {
  await page.goto("/");
  const requests = [];
  page.on("request", (request) => { if (/\/messages|\/confirm/.test(request.url())) requests.push(request.url()); });
  await page.getByRole("button", { name: "AI 智能编辑", exact: true }).click();
  await expect(page.getByRole("heading", { name: "AI 智能编辑助手" })).toBeVisible();
  await expect(page.getByText(/生成或扩写描述/)).toBeVisible();
  expect(requests).toEqual([]);
  await page.getByRole("button", { name: "HTML 源码", exact: true }).click();
  const source = page.getByLabel("HTML 源码编辑器");
  const original = await source.inputValue();
  await source.fill(original.replace("Industrial Stainless Steel Centrifugal Pump", "Custom Pump"));
  await page.getByRole("button", { name: "撤销", exact: true }).click();
  await expect(source).toHaveValue(original);
  await page.reload();
  await page.getByRole("button", { name: "HTML 源码", exact: true }).click();
  await expect(page.getByLabel("HTML 源码编辑器")).toHaveValue(original);
});

test("empty editor still sends a description request to the agent", async ({ page }) => {
  await page.route("**/api/product-info", route => route.fulfill({ json: { name: "工业泵", model: "SSCP-150" } }));
  await page.route("**/api/sessions", route => route.fulfill({ json: { session_id: "empty-session" } }));
  let input;
  await page.route("**/api/sessions/*/messages", route => {
    input = route.request().postDataJSON();
    return route.fulfill({ contentType: "text/event-stream", body: sse([
      { type: "confirmation", operation: { id: "empty-op", task_type: "description", summary: "将根据产品资料生成描述", text_edits: [] } }, { type: "done" },
    ]) });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "HTML 源码", exact: true }).click();
  await page.getByLabel("HTML 源码编辑器").fill("");
  await page.getByRole("button", { name: "AI 智能编辑", exact: true }).click();
  await expect(page.getByText(/当前详情为空/)).toBeVisible();
  await page.getByText("查看示例产品资料").click();
  await expect(page.getByText("SSCP-150")).toBeVisible();
  await page.getByLabel("输入智能编辑要求").fill("根据产品信息生成描述");
  await page.getByRole("button", { name: "发送消息" }).click();
  await expect(page.getByRole("button", { name: "开始生成", exact: true })).toBeVisible();
  expect(input.html).toBe("");
});

test("completed job applies; refresh resets the demo document and clears chat", async ({ page }) => {
  let source, result, confirms = 0, messages = 0, sessionCount = 0;
  await page.route("**/api/sessions", route => route.fulfill({ json: { session_id: `history-session-${++sessionCount}` } }));
  await page.route("**/api/sessions/*/messages", route => {
    messages++;
    source = route.request().postDataJSON();
    result = source.html.replace("color:#222;font-size:30px", "color:blue;font-size:30px");
    return route.fulfill({ contentType: "text/event-stream", body: sse([
      { type: "confirmation", operation: { id: "op-one", task_type: "modify", summary: "将标题改为蓝色", target_selector: "h1", text_edits: [] } }, { type: "done" },
    ]) });
  });
  await page.route("**/api/sessions/*/confirm", route => { confirms++; return route.fulfill({ json: { job_id: "job-one" } }); });
  await page.route("**/api/sessions/*/jobs/job-one", route => route.fulfill({ json: { id: "job-one", status: "succeeded", snapshot: { source: source.html, version: source.version }, result_html: result } }));
  await page.goto("/");
  await page.getByRole("button", { name: "AI 智能编辑", exact: true }).click();
  await page.getByLabel("输入智能编辑要求").fill("标题改蓝");
  await page.getByRole("button", { name: "发送消息" }).click();
  await expect(page.getByRole("button", { name: "开始生成" })).toBeVisible();
  await expect(page.getByText("将标题改为蓝色", { exact: true })).toBeVisible();
  await expect(page.getByText("#product-title", { exact: true })).toHaveCount(0);
  expect(confirms).toBe(0);
  await page.getByRole("button", { name: "开始生成" }).click();
  await expect(page.getByText("已应用到编辑器")).toBeVisible();
  await page.getByRole("button", { name: "HTML 源码", exact: true }).click();
  await expect(page.getByLabel("HTML 源码编辑器")).toHaveValue(result.replace(/\r\n/g, "\n"));
  await page.reload();
  await page.getByRole("button", { name: "AI 智能编辑", exact: true }).click();
  await expect(page.getByText("标题改蓝", { exact: true })).toHaveCount(0);
  await expect(page.getByText(/我可以根据产品资料生成或扩写描述/)).toBeVisible();
  await page.getByRole("button", { name: "HTML 源码", exact: true }).click();
  await expect(page.getByLabel("HTML 源码编辑器")).toHaveValue(/Industrial Stainless Steel Centrifugal Pump/);
  expect(confirms).toBe(1);
  expect(messages).toBe(1);
  expect(sessionCount).toBe(2);
});

test("visual editor supports typing and undo; mobile layout fits", async ({ page }) => {
  await page.goto("/");
  const title = page.frameLocator('iframe[title="产品详情可视化编辑器"]').locator("h1").first();
  await title.click();
  await page.keyboard.press("Home");
  await page.keyboard.type("TEST ");
  await expect(title).toContainText("TEST");
  await page.getByRole("button", { name: "撤销", exact: true }).click();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("button", { name: "AI 智能编辑", exact: true }).click();
  await expect(page.getByRole("heading", { name: "AI 智能编辑助手" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("retry keeps the failed snapshot and does not overwrite later edits", async ({ page }) => {
  let originalRequest, confirmCount = 0, messageCount = 0;
  await page.route("**/api/sessions", route => route.fulfill({ json: { session_id: "retry-session" } }));
  await page.route("**/api/sessions/*/messages", route => {
    messageCount++;
    originalRequest = route.request().postDataJSON();
    return route.fulfill({ contentType: "text/event-stream", body: sse([
      { type: "confirmation", operation: { id: "op-first", task_type: "modify", target_selector: "h1", text_edits: [], summary: "标题改蓝" } }, { type: "done" },
    ]) });
  });
  await page.route("**/api/sessions/*/confirm", route => route.fulfill({ json: { job_id: ++confirmCount === 1 ? "failed-job" : "retried-job" } }));
  await page.route("**/api/sessions/*/jobs/failed-job", route => route.fulfill({ json: { id: "failed-job", status: "failed", snapshot: { source: originalRequest.html, version: originalRequest.version }, error: "故障注入：生成失败" } }));
  await page.route("**/api/sessions/*/jobs/failed-job/retry", route => route.fulfill({ json: { operation: { id: "retry-op", retry_of: "failed-job", task_type: "modify", text_edits: [], summary: "沿用原任务重新生成" } } }));
  await page.route("**/api/sessions/*/jobs/retried-job", route => route.fulfill({ json: { id: "retried-job", status: "succeeded", snapshot: { source: originalRequest.html, version: originalRequest.version }, result_html: "<html><body><h1>生成结果</h1></body></html>" } }));
  await page.goto("/");
  await page.getByRole("button", { name: "AI 智能编辑", exact: true }).click();
  await page.getByLabel("输入智能编辑要求").fill("标题改蓝");
  await page.getByRole("button", { name: "发送消息" }).click();
  await page.getByRole("button", { name: "开始生成" }).click();
  await expect(page.getByText("故障注入：生成失败")).toBeVisible();
  await page.getByRole("button", { name: "HTML 源码", exact: true }).click();
  const editor = page.getByLabel("HTML 源码编辑器");
  await editor.fill("<p>用户后续修改</p>");
  await page.getByRole("button", { name: "重新生成" }).click();
  await expect(page.getByText("沿用原任务重新生成")).toBeVisible();
  await editor.fill("<p>确认卡显示后继续编辑</p>");
  await expect(page.getByRole("button", { name: "开始生成" })).toBeVisible();
  await page.getByRole("button", { name: "开始生成" }).click();
  await expect(page.getByText("生成成功", { exact: true })).toBeVisible();
  await expect(editor).toHaveValue("<p>确认卡显示后继续编辑</p>");
  expect(messageCount).toBe(1);
  expect(confirmCount).toBe(2);
});

test("refresh starts a new empty chat instead of restoring old jobs", async ({ page }) => {
  let input, sessionCount = 0, polledSessions = [];
  await page.route("**/api/sessions", route => route.fulfill({ json: { session_id: `reload-session-${++sessionCount}` } }));
  await page.route("**/api/sessions/*/messages", route => {
    input = route.request().postDataJSON();
    return route.fulfill({ contentType: "text/event-stream", body: sse([{ type: "confirmation", operation: { id: "reload-op", task_type: "modify", text_edits: [], summary: "标题改蓝" } }, { type: "done" }]) });
  });
  await page.route("**/api/sessions/*/confirm", route => route.fulfill({ json: { job_id: "reload-job" } }));
  await page.route("**/api/sessions/*/jobs/reload-job", route => { polledSessions.push(route.request().url()); return route.fulfill({ json: {
    id: "reload-job", status: "succeeded", snapshot: { source: input.html, version: input.version },
    result_html: "<html><body><h1>历史结果</h1></body></html>",
  } }); });
  await page.goto("/");
  await page.getByRole("button", { name: "AI 智能编辑", exact: true }).click();
  await page.getByLabel("输入智能编辑要求").fill("标题改蓝");
  await page.getByRole("button", { name: "发送消息" }).click();
  await page.getByRole("button", { name: "开始生成" }).click();
  await expect(page.getByText("正在生成，请稍候…")).toBeVisible();
  await page.reload();
  await page.getByRole("button", { name: "AI 智能编辑", exact: true }).click();
  await expect(page.getByText("标题改蓝", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "应用此版本" })).toHaveCount(0);
  await page.getByRole("button", { name: "HTML 源码", exact: true }).click();
  await expect(page.getByLabel("HTML 源码编辑器")).toHaveValue(/Industrial Stainless Steel Centrifugal Pump/);
  expect(sessionCount).toBe(2);
  expect(polledSessions.every(url => url.includes("reload-session-1"))).toBe(true);
});

test("streamed assistant reply appears incrementally", async ({ page }) => {
  await page.route("**/api/sessions", route => route.fulfill({ json: { session_id: "stream-fixture" } }));
  await page.addInitScript(() => {
    const originalFetch = window.fetch;
    window.fetch = (...args) => {
      if (String(args[0]).endsWith("/messages")) {
        const encoder = new TextEncoder();
        const stream = new ReadableStream({ start(controller) {
          const emit = event => controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`));
          emit({ type: "message_delta", text: "您希望重新排版" });
          window.finishStreamFixture = () => { emit({ type: "message_delta", text: "，还是修改指定部分？" }); emit({ type: "message", text: "您希望重新排版，还是修改指定部分？" }); emit({ type: "done" }); controller.close(); };
        }});
        return Promise.resolve(new Response(stream, { headers: { "Content-Type": "text/event-stream" } }));
      }
      return originalFetch(...args);
    };
  });
  await page.goto("/");
  await page.getByRole("button", { name: "AI 智能编辑", exact: true }).click();
  await page.getByLabel("输入智能编辑要求").fill("优化一下");
  await page.getByRole("button", { name: "发送消息" }).click();
  await expect(page.getByText("您希望重新排版", { exact: true })).toBeVisible();
  await expect(page.getByLabel("正在回复")).toBeVisible();
  await page.evaluate(() => window.finishStreamFixture());
  await expect(page.getByText("您希望重新排版，还是修改指定部分？", { exact: true })).toHaveCount(1);
});

test("expanding a FAQ item is view-only and keeps the pending confirmation valid", async ({ page }) => {
  const html = '<!doctype html><html><body><section><h2>Frequently Asked Questions</h2><details><summary>Question one?</summary><p>Answer one.</p></details><details><summary>Question two?</summary><p>Answer two.</p></details></section></body></html>';
  let requestPayload, confirmationPayload;
  await loadDocument(page, html);
  await page.route("**/api/sessions", route => route.fulfill({ json: { session_id: "faq-toggle-session" } }));
  await page.route("**/api/sessions/*/messages", route => {
    requestPayload = route.request().postDataJSON();
    return route.fulfill({ contentType: "text/event-stream", body: sse([
      { type: "confirmation", operation: { id: "faq-toggle-op", task_type: "modify", summary: "优化 FAQ 折叠样式" } }, { type: "done" },
    ]) });
  });
  await page.route("**/api/sessions/*/confirm", route => {
    confirmationPayload = route.request().postDataJSON();
    return route.fulfill({ json: { job_id: "faq-toggle-job" } });
  });
  await page.route("**/api/sessions/*/jobs/faq-toggle-job", route => route.fulfill({ json: {
    id: "faq-toggle-job", status: "running", snapshot: { source: requestPayload.html, version: requestPayload.version },
  } }));

  await page.goto("/");
  await applyDocumentFixture(page);
  await page.getByRole("button", { name: "AI 智能编辑" }).click();
  await page.getByLabel("输入智能编辑要求").fill("优化 FAQ 样式");
  await page.getByRole("button", { name: "发送消息" }).click();
  const confirmButton = page.getByRole("button", { name: "开始生成", exact: true });
  await expect(confirmButton).toBeVisible();

  const editor = page.frameLocator('iframe[title="产品详情可视化编辑器"]');
  await editor.locator("summary").first().click();
  await expect(editor.locator("details").first()).toHaveAttribute("open", "");
  await expect(confirmButton).toBeVisible();
  await confirmButton.click();

  await expect.poll(() => confirmationPayload).not.toBeUndefined();
  expect(confirmationPayload.html).toBe(requestPayload.html);
  expect(confirmationPayload.version).toBe(requestPayload.version);
  expect(confirmationPayload.html).not.toMatch(/<details\s+open(?:\s|>)/i);
});

test("a stale confirmation is cleared and can be replaced with a fresh confirmed task", async ({ page }) => {
  let requestPayload, messageCount = 0, confirmCount = 0;
  await page.route("**/api/sessions", route => route.fulfill({ json: { session_id: "stale-confirm-session" } }));
  await page.route("**/api/sessions/*/messages", route => {
    messageCount++;
    requestPayload = route.request().postDataJSON();
    return route.fulfill({ contentType: "text/event-stream", body: sse([
      { type: "confirmation", operation: { id: `fresh-op-${messageCount}`, task_type: "modify", summary: "优化 FAQ 样式" } }, { type: "done" },
    ]) });
  });
  await page.route("**/api/sessions/*/confirm", route => {
    confirmCount++;
    if (confirmCount === 1) return route.fulfill({
      status: 409,
      contentType: "application/json",
      body: JSON.stringify({ detail: "内容已变更，此次确认已失效，请基于最新内容重新提出需求。" }),
    });
    return route.fulfill({ json: { job_id: "fresh-confirm-job" } });
  });
  await page.route("**/api/sessions/*/jobs/fresh-confirm-job", route => route.fulfill({ json: {
    id: "fresh-confirm-job", status: "running", snapshot: { source: requestPayload.html, version: requestPayload.version },
  } }));

  await page.goto("/");
  await page.getByRole("button", { name: "AI 智能编辑" }).click();
  await page.getByLabel("输入智能编辑要求").fill("优化 FAQ 样式");
  await page.getByRole("button", { name: "发送消息" }).click();
  await page.getByRole("button", { name: "开始生成", exact: true }).click();
  await expect(page.getByText(/这份确认方案已失效，本次没有执行/)).toBeVisible();
  await expect(page.getByRole("button", { name: "开始生成", exact: true })).toHaveCount(0);

  await page.getByLabel("输入智能编辑要求").fill("基于当前页面重新优化 FAQ");
  await page.getByRole("button", { name: "发送消息" }).click();
  await expect(page.getByRole("button", { name: "开始生成", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "开始生成", exact: true }).click();
  await expect.poll(() => confirmCount).toBe(2);
  await expect(page.getByText("正在生成，请稍候…")).toBeVisible();
  expect(messageCount).toBe(2);
});

test("visual editor cursor distinguishes text from blank space and interactive controls", async ({ page }) => {
  const html = '<!doctype html><html><body><section style="padding:24px;background:#faf5e9;border:1px solid #dce5ed"><h2>Product information</h2><p id="cursor-copy">Readable product description</p><div id="cursor-gap" style="height:44px;background:#f4ead9"></div><details><summary id="cursor-summary">Frequently asked question</summary><p>Answer text</p></details></section></body></html>';
  await loadDocument(page, html);
  await page.goto("/");
  await applyDocumentFixture(page);

  const iframe = page.locator('iframe[title="产品详情可视化编辑器"]');
  const editor = page.frameLocator('iframe[title="产品详情可视化编辑器"]');
  const frameBox = await iframe.boundingBox();
  async function hoverAt(selector, textBounds = false) {
    const point = await editor.locator(selector).evaluate((element, shouldUseText) => {
      const range = document.createRange();
      if (shouldUseText) range.selectNodeContents(element);
      else range.selectNode(element);
      const rect = range.getBoundingClientRect();
      return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
    }, textBounds);
    await page.mouse.move(frameBox.x + point.x, frameBox.y + point.y);
  }

  await hoverAt("#cursor-copy", true);
  await expect(editor.locator("html")).toHaveAttribute("data-editor-cursor", "text");
  await expect(editor.locator("#cursor-copy")).toHaveCSS("cursor", "text");

  await hoverAt("#cursor-gap");
  await expect(editor.locator("html")).toHaveAttribute("data-editor-cursor", "default");
  await expect(editor.locator("#cursor-gap")).toHaveCSS("cursor", "default");

  await hoverAt("#cursor-summary", true);
  await expect(editor.locator("html")).toHaveAttribute("data-editor-cursor", "pointer");
  await expect(editor.locator("#cursor-summary")).toHaveCSS("cursor", "pointer");

  await page.getByRole("button", { name: "HTML 源码", exact: true }).click();
  const source = await page.getByLabel("HTML 源码编辑器").inputValue();
  expect(source).not.toContain("data-editor-cursor");
  expect(source).not.toContain("data-editor-runtime-cursor");
});
