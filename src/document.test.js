import { describe, expect, it } from "vitest";
import { changeDocument, undoDocument, applyResult, applyJobResult } from "./document";
import { consumeEvents } from "./api";

describe("document versions", () => {
  const initial = { html: "<h1>Original</h1>", version: 0, history: [] };
  it("applies generated HTML and undo restores the exact previous document", () => {
    const next = applyResult(initial, {
      html: '<h1 style="color:blue">Original</h1>',
      base_version: 0,
    });
    expect(next.version).toBe(1);
    expect(undoDocument(next)).toEqual({ ...initial, version: 2 });
  });
  it("ignores old results after an edit", () => {
    const edited = changeDocument(initial, "<h1>Manual edit</h1>");
    expect(applyResult(edited, { html: "stale", base_version: 0 })).toBe(
      edited,
    );
  });
  it("applies a completed job only to the exact approved snapshot", () => {
    const job = { status: "succeeded", snapshot: { source: initial.html, version: 0 }, result_html: "<h1>Generated</h1>" };
    expect(applyJobResult(initial, job).html).toBe(job.result_html);
    expect(applyJobResult({ ...initial, html: "<h1>Changed</h1>" }, job).html).toBe("<h1>Changed</h1>");
    expect(applyJobResult({ ...initial, version: 1 }, job).html).toBe(initial.html);
    expect(applyJobResult(initial, { ...job, status: "failed" })).toBe(initial);
  });
  it("does not create an undo entry for unchanged content", () => {
    expect(changeDocument(initial, initial.html)).toBe(initial);
  });
});

it("decodes SSE split across arbitrary network chunks", async () => {
  const raw =
    'data: {"type":"status","text":"生成中"}\n\ndata: {"type":"done"}\n\n';
  const bytes = new TextEncoder().encode(raw);
  const stream = new ReadableStream({
    start(controller) {
      for (const byte of bytes) controller.enqueue(new Uint8Array([byte]));
      controller.close();
    },
  });
  const events = [];
  await consumeEvents(new Response(stream), (event) => events.push(event));
  expect(events).toEqual([
    { type: "status", text: "生成中" },
    { type: "done" },
  ]);
});
