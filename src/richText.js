import DOMPurify from "dompurify";

const PURIFY_OPTIONS = {
  FORBID_TAGS: ["script", "style", "link", "iframe", "object", "embed", "form", "svg", "math", "base"],
  FORBID_ATTR: ["srcdoc", "http-equiv"],
};
const BLOCK_TAGS = new Set([
  "address", "article", "aside", "blockquote", "dd", "div", "dl", "dt", "fieldset",
  "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6",
  "header", "hr", "li", "main", "ol", "p", "pre", "section", "table", "tbody", "thead",
  "tfoot", "tr", "th", "td", "ul",
]);
const NON_VISIBLE_TAGS = new Set(["script", "style", "template", "noscript"]);
let purifier = null;

function getPurifier() {
  if (purifier) return purifier;
  if (typeof DOMPurify.sanitize === "function") purifier = DOMPurify;
  else if (typeof window !== "undefined") purifier = DOMPurify(window);
  if (typeof purifier?.sanitize !== "function") {
    throw new Error("DOMPurify requires a browser DOM for HTML sanitization.");
  }
  return purifier;
}

function cleanMarkup(markup, wholeDocument = false) {
  const instance = getPurifier();
  const sanitized = instance.sanitize(markup, {
    ...PURIFY_OPTIONS,
    ...(wholeDocument ? { WHOLE_DOCUMENT: true } : {}),
  });
  return {
    html: sanitized,
    removed: (instance.removed || []).map((item) => ({
      tag: item.element?.nodeName?.toLowerCase() || "",
      attribute: item.attribute?.name?.toLowerCase() || "",
      value: item.attribute?.value || "",
    })),
  };
}

function extractText(node) {
  const parts = [];
  const visit = (current) => {
    if (current.nodeType === 3) {
      parts.push(current.nodeValue || "");
      return;
    }
    if (current.nodeType !== 1) return;
    const tag = current.tagName.toLowerCase();
    if (NON_VISIBLE_TAGS.has(tag)) return;
    if (tag === "br" || tag === "hr") {
      parts.push("\n");
      return;
    }
    const isBlock = BLOCK_TAGS.has(tag);
    if (isBlock && parts.length) parts.push("\n");
    for (const child of current.childNodes) visit(child);
    if (isBlock) parts.push("\n");
  };
  visit(node);
  return parts.join("").replace(/[\t\f\v ]*\n[\t\f\v ]*/g, "\n").replace(/\n{2,}/g, "\n").trim();
}

function parseDocument(markup) {
  return new DOMParser().parseFromString(markup, "text/html");
}

export function collectRichTextSignature(markup) {
  const doc = parseDocument(markup);
  const text = extractText(doc.body).replace(/\s+/g, " ").trim();
  const images = [...doc.body.querySelectorAll("img")].map((image) => ({
    src: image.getAttribute("src") || "",
    alt: image.getAttribute("alt") || "",
  }));
  const links = [...doc.body.querySelectorAll("a")].map((link) => ({
    href: link.getAttribute("href") || "",
    text: extractText(link).replace(/\s+/g, " ").trim(),
    images: [...link.querySelectorAll("img")].map((image) => image.getAttribute("src") || ""),
  }));
  const tables = [...doc.body.querySelectorAll("table")].map((table) =>
    [...table.querySelectorAll("tr")]
      .filter((row) => row.closest("table") === table)
      .map((row) => [...row.children]
        .filter((cell) => cell.matches("th, td"))
        .map((cell) => extractText(cell).replace(/\s+/g, " ").trim())),
  );
  return { text, images, links, tables };
}

export function compareRichTextSignatures(before, after) {
  const errors = [];
  if (before.text !== after.text) errors.push("可见文字内容或顺序发生变化。");
  if (JSON.stringify(before.images) !== JSON.stringify(after.images)) {
    errors.push("图片数量、顺序、地址或替代文字发生变化。");
  }
  if (JSON.stringify(before.links) !== JSON.stringify(after.links)) {
    errors.push("链接地址或链接文字发生变化。");
  }
  if (JSON.stringify(before.tables) !== JSON.stringify(after.tables)) {
    errors.push("表格行列或单元格数据发生变化。");
  }
  return { valid: errors.length === 0, errors };
}

export function compareRichTextContentSignatures(before, after, { allowedImageInsertions = [] } = {}) {
  const errors = [];
  const tokens = (text) => (text.normalize("NFC").match(/\S+/gu) || []).sort();
  if (JSON.stringify(tokens(before.text)) !== JSON.stringify(tokens(after.text))) {
    errors.push("可见文字内容发生变化。");
  }

  const sameImage = (left, right) => left?.src === right?.src && (left?.alt || "") === (right?.alt || "");
  const matchedOriginalIndexes = new Set();
  let nextOriginal = 0;
  for (let index = 0; index < after.images.length && nextOriginal < before.images.length; index += 1) {
    if (sameImage(before.images[nextOriginal], after.images[index])) {
      matchedOriginalIndexes.add(index);
      nextOriginal += 1;
    }
  }
  const insertedImages = after.images.filter((_, index) => !matchedOriginalIndexes.has(index));
  const allowedImages = (allowedImageInsertions || []).map((image) => ({
    src: image?.src || "",
    alt: image?.alt || "",
  }));
  const imageInventory = (images) => images.map((image) => `${image?.src || ""}\u0000${image?.alt || ""}`).sort();
  if (nextOriginal !== before.images.length
      || JSON.stringify(imageInventory(insertedImages)) !== JSON.stringify(imageInventory(allowedImages))) {
    errors.push("图片数量、顺序、地址或替代文字发生变化。");
  }
  if (JSON.stringify(before.links) !== JSON.stringify(after.links)) {
    errors.push("链接地址或链接文字发生变化。");
  }
  if (JSON.stringify(before.tables) !== JSON.stringify(after.tables)) {
    errors.push("表格行列或单元格数据发生变化。");
  }
  return { valid: errors.length === 0, errors };
}

export function containsRichTextSignature(expected, actual) {
  const errors = [];
  if (expected.text && !actual.text.includes(expected.text)) {
    errors.push("粘贴后的可见文字不完整。");
  }
  const isOrderedSubsequence = (expectedItems, actualItems) => {
    let next = 0;
    for (const item of actualItems) {
      if (JSON.stringify(item) === JSON.stringify(expectedItems[next])) next += 1;
    }
    return next === expectedItems.length;
  };
  if (!isOrderedSubsequence(expected.images, actual.images)) errors.push("粘贴后的图片数量、顺序或地址不完整。");
  if (!isOrderedSubsequence(expected.links, actual.links)) errors.push("粘贴后的链接不完整。");
  if (!isOrderedSubsequence(expected.tables, actual.tables)) errors.push("粘贴后的表格行列或数据不完整。");
  return { valid: errors.length === 0, errors: [...new Set(errors)] };
}

function describeRemovedStyles(removed) {
  const warnings = [];
  for (const item of removed) {
    if (item.tag === "style" || item.tag === "link") {
      warnings.push(`已过滤 <${item.tag}> 样式来源。`);
    } else if (item.attribute === "style") {
      const properties = [...item.value.matchAll(/(?:^|;)\s*([a-zA-Z-]+)\s*:/g)]
        .map((match) => match[1]);
      warnings.push(`<${item.tag || "元素"}> 的内联样式${properties.length ? `（${[...new Set(properties)].join("、")}）` : ""}被安全过滤。`);
    }
  }
  return [...new Set(warnings)];
}

export function analyzeRichTextHTML(markup, { wholeDocument = true } = {}) {
  const cleaned = cleanMarkup(markup, wholeDocument);
  const comparison = compareRichTextSignatures(
    collectRichTextSignature(markup),
    collectRichTextSignature(cleaned.html),
  );
  return {
    html: cleaned.html,
    valid: comparison.valid,
    errors: comparison.errors,
    warnings: describeRemovedStyles(cleaned.removed),
    signature: collectRichTextSignature(cleaned.html),
  };
}

function imageSourceForClipboard(source, baseUrl, warnings) {
  if (!source) return source;
  if (/^\/uploads(?:\/|$)/i.test(source)) {
    warnings.push("本机上传图片 /uploads/... 无法保证在外部站点加载。");
    return source;
  }
  if (/^(?:[a-z][a-z\d+.-]*:|\/\/|#)/i.test(source)) return source;
  if (!baseUrl) {
    warnings.push("发现相对图片地址；未配置公开 HTTPS 基址，外部站点可能无法加载。");
    return source;
  }
  try {
    const base = new URL(baseUrl);
    if (base.protocol !== "https:") throw new Error("public base must use HTTPS");
    const normalizedBase = base.href.endsWith("/") ? base.href : `${base.href}/`;
    return new URL(source.replace(/^\/+/, ""), normalizedBase).href;
  } catch {
    warnings.push("公开图片基址无效；相对图片地址保持原样。");
    return source;
  }
}

export function createHTMLSourcePayload(markup, { publicAssetBaseUrl = "" } = {}) {
  const analysis = analyzeRichTextHTML(markup, { wholeDocument: true });
  const warnings = [...analysis.warnings];
  if (!analysis.valid) {
    return {
      valid: false,
      html: "",
      errors: analysis.errors,
      warnings,
    };
  }
  const doc = parseDocument(analysis.html);
  const wrapper = doc.createElement("div");
  if (doc.body.getAttribute("style")) wrapper.setAttribute("style", doc.body.getAttribute("style"));
  wrapper.innerHTML = doc.body.innerHTML;
  for (const image of wrapper.querySelectorAll("img")) {
    const source = image.getAttribute("src") || "";
    image.setAttribute("src", imageSourceForClipboard(source, publicAssetBaseUrl, warnings));
  }
  return {
    valid: true,
    html: wrapper.outerHTML,
    errors: [],
    warnings: [...new Set(warnings)],
  };
}
