import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useRef,
} from "react";
import {
  analyzeRichTextHTML,
  collectRichTextSignature,
  containsRichTextSignature,
} from "./richText";

export function safeDocument(html) {
  const clean = analyzeRichTextHTML(html, { wholeDocument: true }).html;
  const doc = new DOMParser().parseFromString(clean, "text/html");
  const policy = doc.createElement("meta");
  policy.httpEquiv = "Content-Security-Policy";
  policy.content =
    "default-src 'none'; img-src 'self' https: http: data:; style-src 'unsafe-inline'; font-src 'none'; form-action 'none'; base-uri 'none'";
  doc.head.prepend(policy);
  return "<!DOCTYPE html>" + doc.documentElement.outerHTML;
}

function disclosureOpenStates(html) {
  const doc = new DOMParser().parseFromString(html, "text/html");
  return [...doc.body.querySelectorAll("details")].map((details) => details.open);
}

function cursorModeAtPoint(doc, event) {
  let target = event.target;
  if (target?.nodeType === Node.TEXT_NODE) target = target.parentElement;
  if (target?.closest("summary, button, input, select, textarea, [role='button']")) {
    return "pointer";
  }

  const position = doc.caretPositionFromPoint?.(event.clientX, event.clientY);
  const range = position ? null : doc.caretRangeFromPoint?.(event.clientX, event.clientY);
  const textNode = position?.offsetNode || range?.startContainer;
  if (textNode?.nodeType !== Node.TEXT_NODE || !textNode.nodeValue?.trim()) {
    return "default";
  }

  const textRange = doc.createRange();
  textRange.selectNodeContents(textNode);
  const overText = [...textRange.getClientRects()].some((rect) =>
    event.clientX >= rect.left && event.clientX <= rect.right &&
    event.clientY >= rect.top && event.clientY <= rect.bottom,
  );
  return overText ? "text" : "default";
}

function installEditorCursorFeedback(doc) {
  const style = doc.createElement("style");
  style.dataset.editorRuntimeCursor = "true";
  style.textContent = `
    html[data-editor-cursor="default"] body,
    html[data-editor-cursor="default"] body * { cursor: default !important; }
    html[data-editor-cursor="text"] body,
    html[data-editor-cursor="text"] body * { cursor: text !important; }
    html[data-editor-cursor="pointer"] body,
    html[data-editor-cursor="pointer"] body * { cursor: pointer !important; }
  `;
  doc.head.appendChild(style);
  doc.documentElement.dataset.editorCursor = "default";
}

// Native contentEditable preserves arbitrary inline styles/table attributes from Qwen.
// The iframe has no script permission; only the parent attaches editing listeners.
export const VisualEditor = forwardRef(function VisualEditor(
  { html, onChange, onUndo, onIntegrityError },
  forwardedRef,
) {
  const frame = useRef(null);
  const latest = useRef({ html, onChange, onUndo, onIntegrityError });
  const emitted = useRef(null);
  const initial = useRef(safeDocument(html));
  const persistedDisclosureStates = useRef(disclosureOpenStates(html));
  latest.current = { html, onChange, onUndo, onIntegrityError };

  const capture = useCallback(() => {
    const doc = frame.current?.contentDocument;
    if (!doc?.body) return;
    const source = new DOMParser().parseFromString(
      latest.current.html,
      "text/html",
    );
    source.body.innerHTML = doc.body.innerHTML;
    [...source.body.querySelectorAll("details")].forEach((details, index) => {
      const persistedOpen = persistedDisclosureStates.current[index];
      if (typeof persistedOpen === "boolean") details.open = persistedOpen;
    });
    const next = "<!DOCTYPE html>\n" + source.documentElement.outerHTML;
    emitted.current = next;
    latest.current.onChange(next);
  }, []);

  const configure = useCallback(() => {
    const doc = frame.current?.contentDocument;
    if (!doc?.body) return;
    doc.body.contentEditable = "true";
    doc.body.setAttribute("aria-label", "产品详情可视化编辑器");
    doc.body.style.outline = "none";
    installEditorCursorFeedback(doc);
    doc.addEventListener("input", capture);
    let cursorFrame = 0;
    let pendingCursorPoint = null;
    doc.addEventListener("pointermove", (event) => {
      if (event.pointerType === "touch") return;
      pendingCursorPoint = { target: event.target, clientX: event.clientX, clientY: event.clientY };
      if (cursorFrame) return;
      cursorFrame = doc.defaultView.requestAnimationFrame(() => {
        cursorFrame = 0;
        const cursor = cursorModeAtPoint(doc, pendingCursorPoint);
        if (doc.documentElement.dataset.editorCursor !== cursor) {
          doc.documentElement.dataset.editorCursor = cursor;
        }
      });
    }, { passive: true });
    doc.addEventListener("keydown", (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") {
        event.preventDefault();
        latest.current.onUndo();
      }
    });
    doc.addEventListener("click", (event) => {
      if (event.target.closest("a")) event.preventDefault();
      const summary = event.target.closest("summary");
      const details = summary?.closest("details");
      if (summary && details && summary.parentElement === details) {
        const wasOpen = details.open;
        // Native disclosure controls are inconsistent in some contentEditable
        // hosts. Keep the toggle available for reading without saving its
        // transient open/closed state as a document edit.
        window.setTimeout(() => {
          if (!details.isConnected) return;
          if (details.open === wasOpen) details.open = !wasOpen;
        }, 0);
      }
    });
    doc.addEventListener("paste", (event) => {
      event.preventDefault();
      const pasted = event.clipboardData.getData("text/html");
      if (pasted) {
        const analysis = analyzeRichTextHTML(pasted, { wholeDocument: false });
        if (!analysis.valid) {
          latest.current.onIntegrityError?.(
            `粘贴已取消，安全处理会导致内容丢失：${analysis.errors.join(" ")}`,
          );
          return;
        }
        doc.execCommand(
          "insertHTML",
          false,
          analysis.html,
        );
        const inserted = containsRichTextSignature(
          analysis.signature,
          collectRichTextSignature(doc.body.innerHTML),
        );
        if (!inserted.valid) {
          doc.execCommand("undo");
          capture();
          latest.current.onIntegrityError?.(
            `粘贴已撤销，编辑器未能完整保留内容：${inserted.errors.join(" ")}`,
          );
          return;
        }
        if (analysis.warnings.length) {
          latest.current.onIntegrityError?.(
            `粘贴已完成，但部分样式被安全过滤：${analysis.warnings.join(" ")}`,
          );
        }
      } else
        doc.execCommand(
          "insertText",
          false,
          event.clipboardData.getData("text/plain"),
        );
      capture();
    });
  }, [capture]);

  useEffect(() => {
    if (html === emitted.current) return;
    persistedDisclosureStates.current = disclosureOpenStates(html);
    const doc = frame.current?.contentDocument;
    if (!doc?.body || doc.readyState !== "complete") return;
    const clean = new DOMParser().parseFromString(
      safeDocument(html),
      "text/html",
    );
    doc.body.innerHTML = clean.body.innerHTML;
    doc.body.style.cssText = clean.body.style.cssText;
    doc.body.style.outline = "none";
    emitted.current = html;
  }, [html]);

  useImperativeHandle(
    forwardedRef,
    () => ({
      command(command, value) {
        const doc = frame.current?.contentDocument;
        if (!doc) return;
        doc.body.focus();
        doc.execCommand(command, false, value);
        capture();
      },
    }),
    [capture],
  );

  return (
    <iframe
      ref={frame}
      title="产品详情可视化编辑器"
      className="document-frame"
      sandbox="allow-same-origin"
      srcDoc={initial.current}
      onLoad={configure}
    />
  );
});

export function Preview({ html }) {
  return (
    <iframe
      title="产品详情预览"
      className="document-frame"
      sandbox=""
      srcDoc={safeDocument(html)}
    />
  );
}
