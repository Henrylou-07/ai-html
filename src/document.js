export function changeDocument(document, html) {
  if (html === document.html) return document;
  return {
    html,
    version: document.version + 1,
    history: [...document.history.slice(-49), document.html],
  };
}

export function undoDocument(document) {
  if (!document.history.length) return document;
  return {
    html: document.history.at(-1),
    version: document.version + 1,
    history: document.history.slice(0, -1),
  };
}

export function applyResult(document, event) {
  if (document.version !== event.base_version) return document;
  return changeDocument(document, event.html);
}

export function applyJobResult(document, job) {
  if (job.status !== "succeeded" || typeof job.result_html !== "string" ||
      !job.snapshot || document.version !== job.snapshot.version ||
      document.html !== job.snapshot.source) return document;
  return changeDocument(document, job.result_html);
}
