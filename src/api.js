export async function consumeEvents(response, onEvent) {
  if (!response.ok)
    throw new Error(
      `服务请求失败（HTTP ${response.status}），请检查后端是否启动。`,
    );
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finished = false;
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      let boundary;
      while ((boundary = buffer.indexOf("\n\n")) >= 0) {
        const packet = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        for (const line of packet.split("\n")) {
          if (line.startsWith("data: ")) {
            const event = JSON.parse(line.slice(6));
            if (event.type === "done" || event.type === "error")
              finished = true;
            onEvent(event);
          }
        }
      }
      if (done) break;
    }
    if (!finished) throw new Error("连接意外中断，原内容已保留，请重试。");
  } finally {
    reader.releaseLock();
  }
}

export async function createSession() {
  const response = await fetch("/api/sessions", { method: "POST" });
  if (!response.ok) throw new Error("无法创建会话，请检查后端是否启动。");
  return (await response.json()).session_id;
}

async function jsonRequest(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) {
    let message = `服务请求失败（HTTP ${response.status}）。`;
    try { message = (await response.json()).detail || message; } catch { /* use status */ }
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }
  return response.json();
}

const postJson = (payload) => ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
export const getSession = (id) => jsonRequest(`/api/sessions/${id}`);
export const getJob = (session, id) => jsonRequest(`/api/sessions/${session}/jobs/${id}`);
export const confirmJob = (session, payload) => jsonRequest(`/api/sessions/${session}/confirm`, postJson(payload));
export const retryJob = (session, id) => jsonRequest(`/api/sessions/${session}/jobs/${id}/retry`, postJson({}));
export const getProductInfo = () => jsonRequest("/api/product-info");

export async function sendEvents(session, action, payload, onEvent, signal) {
  const response = await fetch(`/api/sessions/${session}/${action}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal,
  });
  await consumeEvents(response, onEvent);
}
