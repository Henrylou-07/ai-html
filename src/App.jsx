import { useEffect, useRef, useState } from "react";
import {
  ArrowDownToLine,
  ArrowLeft,
  ArrowUp,
  Bold,
  Check,
  CheckCheck,
  ChevronDown,
  ChevronRight,
  CircleHelp,
  Code2,
  Eye,
  FileText,
  Italic,
  List,
  LoaderCircle,
  PanelRightClose,
  Plus,
  ShieldCheck,
  Sparkles,
  Undo2,
  X,
} from "lucide-react";
import { applyJobResult, changeDocument, undoDocument } from "./document";
import { createSession, sendEvents, getJob, confirmJob, retryJob, getProductInfo } from "./api";
import { createUUID } from "./uuid";
import { Preview, VisualEditor } from "./Editor";
import {
  analyzeRichTextHTML,
  collectRichTextSignature,
  compareRichTextContentSignatures,
  compareRichTextSignatures,
  createHTMLSourcePayload,
} from "./richText";
import { sampleHTML } from "./sample";

const STORAGE_KEY = "ueeshop-layout-document-v1";
function initialDocument() {
  return { html: sampleHTML, version: 0, history: [] };
}

function initialProductFields() {
  return {
    product_name: "Industrial Stainless Steel Centrifugal Pump",
    // The current sample detail does not identify a model or product code.
    product_code: "",
    short_description: "For transferring clean water and compatible low-viscosity liquids in commercial and industrial systems.",
    core_information: [
      "Pump type: Centrifugal pump",
      "Material: Stainless steel",
      "Seal type: Mechanical seal",
      "Pumped media: Clean water and compatible low-viscosity liquids",
      "Voltage: Configurable",
    ].join("\n"),
  };
}

function greeting(html) {
  const body = new DOMParser().parseFromString(html, "text/html").body;
  return body.textContent.trim() || body.querySelector("img")
    ? "我可以根据产品资料生成或扩写描述、重新排版，或局部修改现有内容。请直接告诉我你的需求。"
    : "当前详情为空。请提供产品资料和生成要求；如需体验示例，也可以明确说“使用示例产品资料”。资料不足时我会先向你询问。";
}

function richTextApplyCheck(job) {
  const analysis = analyzeRichTextHTML(job.result_html);
  if (!analysis.valid) return { valid: false, errors: analysis.errors, warnings: analysis.warnings };
  if ((job.operation?.task_type || job.task_type) === "relayout" && typeof job.snapshot?.source === "string") {
    const comparison = compareRichTextContentSignatures(
      collectRichTextSignature(job.snapshot.source),
      analysis.signature,
      { allowedImageInsertions: job.operation?.image_insertions || [] },
    );
    if (!comparison.valid) return { valid: false, errors: comparison.errors, warnings: analysis.warnings };
  }
  return analysis;
}

const productLabels = {
  name: "产品名称", category: "产品类别", model: "型号", material: "材质",
  flow_rate: "流量", maximum_head: "最大扬程", motor_power: "电机功率",
  operating_temperature: "工作温度", applications: "应用领域", contact: "联系方式",
  voltage: "电压", features: "产品特点",
};

function ClarificationCard({ clarification, onAnswer, onClose, disabled }) {
  const recommendedIndex = Math.max(0, clarification.options.findIndex((option) => option.recommended));
  const [selected, setSelected] = useState(recommendedIndex);
  const [custom, setCustom] = useState("");
  if (clarification.dismissed && !clarification.answered) return null;
  if (clarification.answered) {
    return <div className="clarification-record">
      <div><span>Q</span>{clarification.question}</div>
      <div><span>A</span>{clarification.answer}</div>
    </div>;
  }
  const otherSelected = selected === clarification.options.length;
  const answer = otherSelected ? custom.trim() : clarification.options[selected]?.label;
  return <section className="clarification-card" aria-label="需求澄清">
    <header>
      <strong>{clarification.question}</strong>
      <button type="button" aria-label="关闭澄清问题" onClick={onClose}><X size={18} /></button>
    </header>
    <div className="clarification-options">
      {clarification.options.map((option, index) => (
        <label className={selected === index ? "selected" : ""} key={`${clarification.id}-${index}`}>
          <input type="radio" name={`clarification-${clarification.id}`} checked={selected === index}
            onChange={() => setSelected(index)} disabled={disabled} />
          <span>{option.label}{option.recommended && <small>推荐</small>}</span>
        </label>
      ))}
      <label className={otherSelected ? "selected" : ""}>
        <input type="radio" name={`clarification-${clarification.id}`} checked={otherSelected}
          onChange={() => setSelected(clarification.options.length)} disabled={disabled} />
        <span>其他</span>
      </label>
      {otherSelected && <input className="clarification-custom" value={custom} autoFocus
        onChange={(event) => setCustom(event.target.value)} placeholder="请输入你的答案" disabled={disabled}
        onKeyDown={(event) => { if (event.key === "Enter" && !event.nativeEvent.isComposing && answer) { event.preventDefault(); onAnswer(answer); } }} />}
    </div>
    <footer><button type="button" disabled={disabled || !answer} onClick={() => onAnswer(answer)}>发送</button></footer>
  </section>;
}

export default function App() {
  const [document, setDocument] = useState(initialDocument);
  const docRef = useRef(document);
  const [mode, setMode] = useState("edit");
  const [assistantOpen, setAssistantOpen] = useState(false);
  const [messages, setMessages] = useState([]);
  const [jobs, setJobs] = useState([]);
  const [autoApplied, setAutoApplied] = useState([]);
  const [productInfo, setProductInfo] = useState(null);
  const [productFields, setProductFields] = useState(initialProductFields);
  const [sessionLoading, setSessionLoading] = useState(true);
  const [input, setInput] = useState("");
  const [imageAttachments, setImageAttachments] = useState([]);
  const imageInputRef = useRef(null);
  const [operation, setOperation] = useState(null);
  const [activeClarificationId, setActiveClarificationId] = useState(null);
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [phase, setPhase] = useState("");
  const [status, setStatus] = useState("");
  const [health, setHealth] = useState(null);
  const [notice, setNotice] = useState("");
  const sessionRef = useRef(null);
  const sessionInitRef = useRef(null);
  const autoJobsRef = useRef(new Set());
  const mountedRef = useRef(true);
  const abortRef = useRef(null);
  const editorRef = useRef(null);
  const bottomRef = useRef(null);
  const runningJobIds = jobs.filter((job) => job.status === "running").map((job) => job.id).join(",");

  useEffect(() => {
    mountedRef.current = true;
    let cancelled = false;
    try {
      localStorage.removeItem(STORAGE_KEY);
      localStorage.removeItem("ueeshop-smart-editor-session-v1");
    } catch { /* storage unavailable */ }
    fetch("/api/health")
      .then((r) => (r.ok ? r.json() : Promise.reject()))
      .then(setHealth)
      .catch(() => setHealth({ offline: true }));
    getProductInfo().then(setProductInfo).catch(() => {});
    // Each page load starts from the sample document and a clean conversation.
    // Old chat/jobs stay on the server but are not restored into this demo state.
    sessionInitRef.current ||= createSession();
    sessionInitRef.current.then((sessionId) => {
      if (cancelled) return;
      sessionRef.current = sessionId;
      setMessages([]);
      setJobs([]);
      setOperation(null);
    }).catch(() => {
      if (!cancelled) sessionInitRef.current = null;
    }).finally(() => {
      if (!cancelled) setSessionLoading(false);
    });
    return () => { cancelled = true; mountedRef.current = false; abortRef.current?.abort(); };
  }, []);
  useEffect(() => {
    const active = jobs.filter((job) => job.status === "running");
    if (!active.length || !sessionRef.current) return;
    let cancelled = false;
    let consecutivePollFailures = 0;
    async function poll() {
      for (const item of active) {
        try {
          const job = await getJob(sessionRef.current, item.id);
          consecutivePollFailures = 0;
          if (cancelled || !mountedRef.current) return;
          setJobs((current) => current.map((entry) => entry.id === job.id ? job : entry));
          if (job.status !== "running" && autoJobsRef.current.delete(job.id) && job.status === "succeeded") {
            const integrity = richTextApplyCheck(job);
            if (!integrity.valid) {
              setNotice(`生成结果未应用，原内容已保留：${integrity.errors.join(" ")}`);
              return;
            }
            const next = applyJobResult(docRef.current, job);
            if (next !== docRef.current) {
              updateDocument(next);
              setNotice(integrity.warnings.length
                ? `AI 修改已应用；部分样式被安全过滤：${integrity.warnings.join(" ")}`
                : "AI 修改已应用，可随时撤销");
              setAutoApplied((current) => [...current, job.id]);
            }
          }
        } catch {
          consecutivePollFailures += 1;
          if (consecutivePollFailures >= 3 && !cancelled && mountedRef.current) {
            setJobs((current) => current.map((entry) => entry.id === item.id
              ? { ...entry, status_text: '暂时无法获取任务状态，正在重试连接…' }
              : entry));
          }
        }
      }
    }
    poll();
    const timer = window.setInterval(poll, 2000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [runningJobIds]);
  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, [messages, operation, status, assistantOpen]);

  function updateDocument(next) {
    if (next === docRef.current) return;
    docRef.current = next;
    setDocument(next);
    setOperation((current) => current?.retry_of ? current : null);
    setNotice("");
  }
  function edit(html) {
    updateDocument(changeDocument(docRef.current, html));
  }
  function undo() {
    updateDocument(undoDocument(docRef.current));
  }
  function addMessage(role, text, extra = {}) {
    setMessages((current) => [...current, { role, text, ...extra }]);
  }

  function openAssistant() {
    setAssistantOpen(true);
    setMessages((current) => current.length ? current : [{ role: "assistant", text: greeting(docRef.current.html) }]);
  }

  async function ensureSession() {
    if (!sessionRef.current) {
      sessionRef.current = await createSession();
    }
    return sessionRef.current;
  }

  async function run(action, payload) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setStatus("正在理解您的要求…");
    setPhase("recognizing");
    abortRef.current = new AbortController();
    const replyId = createUUID();
    function updateReply(text, streaming = false, append = false, extra = {}) {
      setMessages((current) => {
        const exists = current.some((m) => m.id === replyId);
        if (!exists) return [...current, { id: replyId, role: "assistant", text, streaming, ...extra }];
        return current.map((m) => m.id === replyId
          ? { ...m, text: append ? m.text + text : text, streaming, ...extra } : m);
      });
    }
    try {
      await ensureSession();
      await sendEvents(
        sessionRef.current,
        action,
        payload,
        (event) => {
          if (event.type === "status") {
            setPhase(event.phase);
            setStatus(event.text);
          }
          if (event.type === "message_delta") updateReply(event.text, true, true);
          if (event.type === "message") updateReply(event.text);
          if (event.type === "clarification") {
            setMessages((current) => [...current, { id: replyId, role: "assistant", text: "", clarification: event.clarification }]);
            setActiveClarificationId(event.clarification.id);
            setPhase("clarifying");
          }
          if (event.type === "confirmation") {
            updateReply(event.operation.summary);
            setOperation(event.operation);
            setPhase("confirming");
          }
          if (event.type === "error") {
            updateReply(event.text, false, false, { error: true });
            setPhase("error");
            if (event.text.includes("会话已失效")) sessionRef.current = null;
          }
        },
        abortRef.current.signal,
      );
    } catch (error) {
      if (error.name !== "AbortError") {
        updateReply(error.message || "连接失败，请检查后端服务。", false, false, { error: true });
        setPhase("error");
      }
    } finally {
      setMessages((current) => current.map((m) => m.id === replyId ? { ...m, streaming: false } : m));
      setBusy(false);
      busyRef.current = false;
      setStatus("");
    }
  }

  function send(text = input) {
    const request = text.trim();
    const attachments = imageAttachments;
    if ((!request && !attachments.length) || busyRef.current || sessionLoading) return;
    const messageText = request || "请看一下我上传的图片。";
    setInput("");
    setImageAttachments([]);
    setOperation(null);
    if (activeClarificationId) {
      answerClarification(activeClarificationId, messageText, attachments);
      return;
    }
    addMessage("user", messageText, { attachments: attachments.map(({ id, name, dataUrl }) => ({ id, name, dataUrl })) });
    const editorWidth = Math.max(240, Math.min(2400, Math.round(
      window.document.querySelector('.editor-canvas iframe')?.clientWidth ||
      window.document.querySelector('.editor-canvas textarea')?.clientWidth || 640
    )));
    run("messages", {
      message: messageText,
      images: attachments.map(({ name, dataUrl }) => ({ name, data_url: dataUrl })),
      viewport_width: 1920,
      responsive_widths: [...new Set([390, editorWidth])],
      html: docRef.current.html,
      version: docRef.current.version,
      product_fields: productFields,
    });
  }

  function answerClarification(clarificationId, answer, attachments = []) {
    if (busyRef.current || !answer?.trim()) return;
    setMessages((current) => current.map((item) => item.clarification?.id === clarificationId
      ? { ...item, clarification: { ...item.clarification, answered: true, answer } } : item));
    setActiveClarificationId(null);
    const editorWidth = Math.max(240, Math.min(2400, Math.round(
      window.document.querySelector('.editor-canvas iframe')?.clientWidth ||
      window.document.querySelector('.editor-canvas textarea')?.clientWidth || 640
    )));
    run("messages", {
      message: answer,
      clarification_id: clarificationId,
      images: attachments.map(({ name, dataUrl }) => ({ name, data_url: dataUrl })),
      viewport_width: 1920,
      responsive_widths: [...new Set([390, editorWidth])],
      html: docRef.current.html,
      version: docRef.current.version,
      product_fields: productFields,
    });
  }

  async function selectImages(event) {
    const files = [...(event.target.files || [])];
    event.target.value = "";
    if (!files.length) return;
    const accepted = [];
    for (const file of files) {
      if (!/^image\/(png|jpeg|webp)$/i.test(file.type)) {
        setNotice("请选择 PNG、JPG 或 WebP 图片。");
        continue;
      }
      if (file.size > 5 * 1024 * 1024) {
        setNotice("单张图片不能超过 5 MB。");
        continue;
      }
      try {
        const dataUrl = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result);
          reader.onerror = () => reject(new Error("图片读取失败，请重新选择。"));
          reader.readAsDataURL(file);
        });
        accepted.push({ id: createUUID(), name: file.name, dataUrl });
      } catch (error) {
        setNotice(error.message);
      }
    }
    if (accepted.length) {
      setNotice("");
      setImageAttachments((current) => [...current, ...accepted].slice(0, 3));
    }
  }

  async function confirm() {
    if (!operation || busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setStatus("正在提交确认…");
    try {
      const result = await confirmJob(await ensureSession(), {
        operation_id: operation.id, html: docRef.current.html, version: docRef.current.version,
      });
      const id = result.job_id;
      autoJobsRef.current.add(id);
      setOperation(null);
      addMessage("user", "开始生成");
      addMessage("assistant", "", { job_id: id });
      setJobs((current) => [...current.filter((job) => job.id !== id), { id, status: "running" }]);
    } catch (error) {
      if (error.status === 409) {
        setOperation(null);
        setPhase("");
        addMessage(
          "assistant",
          "这份确认方案已失效，本次没有执行。请基于当前页面重新描述需求。",
          { error: true },
        );
      } else {
        addMessage("assistant", error.message || "提交失败，请重试。", { error: true });
      }
    } finally {
      busyRef.current = false;
      setBusy(false);
      setStatus("");
    }
  }

  async function retry(job) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    try {
      const result = await retryJob(await ensureSession(), job.id);
      setOperation(result.operation);
      addMessage("assistant", result.operation.summary || "将使用上次确认的任务和原始内容重新生成。");
    } catch (error) {
      addMessage("assistant", error.message || "无法重试，请稍后再试。", { error: true });
    } finally { busyRef.current = false; setBusy(false); }
  }

  function applyHistory(job) {
    if (!job.result_html || !window.confirm("应用此版本将覆盖当前编辑内容，仍可通过撤销恢复。确定应用吗？")) return;
    const integrity = richTextApplyCheck(job);
    if (!integrity.valid) {
      setNotice(`历史版本未应用，原内容已保留：${integrity.errors.join(" ")}`);
      return;
    }
    updateDocument(changeDocument(docRef.current, job.result_html));
    setNotice(integrity.warnings.length
      ? `历史版本已应用；部分样式被安全过滤：${integrity.warnings.join(" ")}`
      : "已应用历史版本，可随时撤销");
  }

  function jobCard(job) {
    if (!job) return null;
    return <div className="generation-card" key={job.id}>
      {job.status === "running" && <><LoaderCircle size={14} className="spin" /> {job.status_text || "正在生成，请稍候…"}</>}
      {job.status === "succeeded" && <><span><Check size={14} /> {autoApplied.includes(job.id) ? "已应用到编辑器" : "生成成功"}</span><button type="button" onClick={() => applyHistory(job)}>应用此版本</button></>}
      {job.status === "failed" && <><span className="generation-error">{job.error || "生成失败，原内容已保留。"}</span><button type="button" disabled={busy} onClick={() => retry(job)}>重新生成</button></>}
    </div>;
  }

  function exportHTML() {
    const url = URL.createObjectURL(
      new Blob([document.html], { type: "text/html;charset=utf-8" }),
    );
    const link = window.document.createElement("a");
    link.href = url;
    link.download = "product-detail.html";
    link.click();
    URL.revokeObjectURL(url);
  }

  async function copyHTMLSource() {
    const payload = createHTMLSourcePayload(document.html);
    if (!payload.valid) {
      setNotice(`复制已取消，安全处理会导致内容丢失：${payload.errors.join(" ")}`);
      return;
    }
    if (!navigator.clipboard?.writeText) {
      setNotice("当前浏览器不支持复制 HTML 源码，请使用“导出 HTML”。");
      return;
    }
    try {
      await navigator.clipboard.writeText(payload.html);
      setNotice(payload.warnings.length
        ? `已复制 HTML 源码。${payload.warnings.join(" ")}`
        : "已复制 HTML 源码，可粘贴到 HTML 源码编辑框。");
    } catch {
      setNotice("复制 HTML 源码失败，请使用“导出 HTML”。");
    }
  }

  const charCount = new DOMParser()
    .parseFromString(document.html, "text/html")
    .body.textContent.replace(/\s/g, "").length;

  return (
    <div className="app-shell">
      <header className="topbar">
        <a className="brand" href="/" aria-label="Ueeshop 首页">
          <span className="brand-mark">
            u<span>•</span>
          </span>
          <span>
            ueeshop<span className="brand-dot">.</span>
          </span>
        </a>
        <div className="top-divider" />
        <span className="workspace-name">独立站管理后台</span>
        <span className="demo-badge">
          AI LAB <span>DEMO</span>
        </span>
        <div className="topbar-end">
          <CircleHelp size={18} />
          <span className="avatar">U</span>
        </div>
      </header>

      <div className="workspace">
        <div className="breadcrumb">
          <span>商品管理</span>
          <ChevronRight size={12} />
          <span>编辑商品</span>
          <ChevronRight size={12} />
          <strong>产品详情</strong>
        </div>
        <div className="page-heading">
          <div>
            <div className="title-line">
              <button
                className="back-icon"
                title="返回产品详情"
                onClick={() => setMode("edit")}
              >
                <ArrowLeft size={18} />
              </button>
              <h1>产品详情</h1>
              <span className="draft-badge">草稿</span>
            </div>
            <p>让每一份产品详情，都有更好的表达。</p>
          </div>
          <div className="heading-actions">
            <span className="save-state">
              <span className="dot orange" />
              刷新页面将重置 Demo
            </span>
            <button className="button secondary" onClick={exportHTML}>
              <ArrowDownToLine size={15} />
              导出 HTML
            </button>
            <button className="button copy-html-source" onClick={copyHTMLSource}>
              <Code2 size={15} />
              复制 HTML 源码
            </button>
            <button
              className="button dark"
              onClick={() => {
                setMode("preview");
                setNotice("正在预览当前版本");
              }}
            >
              <Eye size={16} />
              预览详情
            </button>
          </div>
        </div>

        <div className={`workbench ${assistantOpen ? "with-assistant" : ""}`}>
          <section className="editor-panel">
            <div className="panel-top">
              <div className="section-title">
                <FileText size={16} />
                <h2>商品信息</h2>
                <span className="tiny-label">PRODUCT INFORMATION</span>
              </div>
            </div>
            <section className="product-basic-info" aria-labelledby="product-basic-info-title">
              <h3 id="product-basic-info-title">基本信息</h3>
              <div className="product-field">
                <div className="product-field-heading">
                  <label htmlFor="product-name">产品名称</label>
                  <span>{productFields.product_name.length} / 255</span>
                </div>
                <input id="product-name" maxLength={255} value={productFields.product_name}
                  onChange={(event) => setProductFields((current) => ({ ...current, product_name: event.target.value }))} />
              </div>
              <div className="product-field">
                <div className="product-field-heading">
                  <label htmlFor="product-code">编号</label>
                  <span>{productFields.product_code.length} / 255</span>
                </div>
                <input id="product-code" maxLength={255} value={productFields.product_code}
                  onChange={(event) => setProductFields((current) => ({ ...current, product_code: event.target.value }))} />
              </div>
              <div className="product-field">
                <div className="product-field-heading">
                  <label htmlFor="product-short-description">简短介绍</label>
                  <span>{productFields.short_description.length} / 500</span>
                </div>
                <textarea id="product-short-description" maxLength={500} rows={4} value={productFields.short_description}
                  onChange={(event) => setProductFields((current) => ({ ...current, short_description: event.target.value }))} />
              </div>
              <div className="product-field product-core-field">
                <div className="product-field-heading">
                  <label htmlFor="product-core-information">产品核心信息</label>
                  <span>{productFields.core_information.length} / 12000</span>
                </div>
                <textarea id="product-core-information" maxLength={12000} rows={7} value={productFields.core_information}
                  placeholder="可分点填写产品卖点、应用场景、适用行业、采购提示等核心内容"
                  onChange={(event) => setProductFields((current) => ({ ...current, core_information: event.target.value }))} />
              </div>
            </section>
            <div className="richtext-section-heading">
              <div className="richtext-heading-copy">
                <h3>产品详情富文本</h3>
              </div>
              <button
                aria-label="AI 智能编辑"
                className={`ai-button ${assistantOpen ? "active" : ""}`}
                onClick={openAssistant}
              >
                <Sparkles size={15} />
                AI 智能编辑
                <span className="new-label" aria-hidden="true">NEW</span>
              </button>
            </div>
            <div className="editor-toolbar">
              <div className="view-tabs">
                {[
                  { id: "edit", icon: FileText, label: "可视化编辑" },
                  { id: "source", icon: Code2, label: "HTML 源码" },
                  { id: "preview", icon: Eye, label: "预览" },
                ].map(({ id, icon: Icon, label }) => (
                  <button
                    key={id}
                    className={mode === id ? "selected" : ""}
                    onClick={() => setMode(id)}
                  >
                    <Icon size={14} />
                    {label}
                  </button>
                ))}
              </div>
              <button
                className="undo-button"
                disabled={!document.history.length}
                onClick={undo}
              >
                <Undo2 size={15} />
                撤销
              </button>
            </div>
            {mode === "edit" && (
              <div className="format-toolbar">
                <button
                  className="font-select"
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => editorRef.current?.command("formatBlock", "p")}
                >
                  正文
                  <ChevronDown size={12} />
                </button>
                <span className="toolbar-separator" />
                <button
                  title="粗体"
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => editorRef.current?.command("bold")}
                >
                  <Bold size={15} />
                </button>
                <button
                  title="斜体"
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => editorRef.current?.command("italic")}
                >
                  <Italic size={15} />
                </button>
                <button
                  title="标题"
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() =>
                    editorRef.current?.command("formatBlock", "h2")
                  }
                >
                  H₂
                </button>
                <span className="toolbar-separator" />
                <button
                  title="项目列表"
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() =>
                    editorRef.current?.command("insertUnorderedList")
                  }
                >
                  <List size={17} />
                </button>
                <span className="format-hint">点击内容即可编辑</span>
              </div>
            )}
            <div
              className={`editor-canvas ${mode === "source" ? "source-mode" : ""}`}
            >
              {mode === "edit" && (
                <VisualEditor
                  ref={editorRef}
                  html={document.html}
                  onChange={edit}
                  onUndo={undo}
                  onIntegrityError={setNotice}
                />
              )}
              {mode === "preview" && <Preview html={document.html} />}
              {mode === "source" && (
                <>
                  <div className="source-label">
                    <span className="dot orange" />
                    HTML · INLINE STYLES
                  </div>
                  <textarea
                    aria-label="HTML 源码编辑器"
                    spellCheck="false"
                    value={document.html}
                    onChange={(e) => edit(e.target.value)}
                    onKeyDown={(e) => {
                      if (
                        (e.ctrlKey || e.metaKey) &&
                        e.key.toLowerCase() === "z"
                      ) {
                        e.preventDefault();
                        undo();
                      }
                    }}
                  />
                </>
              )}
            </div>
            <div className="editor-footer">
              <span>
                {notice ? (
                  <>
                    <CheckCheck size={13} />
                    {notice}
                  </>
                ) : (
                  <>
                    <ShieldCheck size={13} />
                    原始内容由你掌控
                  </>
                )}
              </span>
              <span>
                {charCount.toLocaleString()} 字符
                <span className="footer-divider">|</span>版本{" "}
                {document.version + 1}
              </span>
            </div>
          </section>

          {assistantOpen && (
            <aside className="assistant-panel">
              <div className="assistant-header">
                <div className="assistant-icon">
                  <Sparkles size={19} />
                </div>
                <div>
                  <h2>AI 智能编辑助手</h2>
                  <div className="model-line">
                    <span
                      className={`dot ${health?.configured ? "green" : "orange"}`}
                    />
                    {health?.offline
                      ? "后端未连接"
                      : health?.configured
                        ? `${health.model} · 已连接`
                        : "Qwen · 等待配置"}
                  </div>
                </div>
                <button
                  className="icon-button"
                  title="收起助手"
                  onClick={() => setAssistantOpen(false)}
                >
                  <PanelRightClose size={17} />
                </button>
              </div>
              <div className="assistant-subtitle">
                <ShieldCheck size={13} />
                先确认，再执行。每一次修改都可撤销。
              </div>
              {productInfo && <details className="product-info">
                <summary>查看示例产品资料</summary>
                {typeof productInfo === "string" ? <p>{productInfo}</p> : <dl>
                  {Object.entries(productInfo).map(([key, value]) => <div key={key}>
                    <dt>{productLabels[key] || key}</dt><dd>{Array.isArray(value) ? value.join("、") : String(value)}</dd>
                  </div>)}
                </dl>}
              </details>}
              <div className="chat-body">
                <div className="chat-date">今天 · 产品详情工作台</div>
                {messages.map((message, index) => message.clarification?.dismissed && !message.clarification?.answered ? null : (
                  <div className={`chat-message ${message.role}`} key={index}>
                    {message.role === "assistant" && (
                      <div className="message-avatar">
                        <Sparkles size={13} />
                      </div>
                    )}
                    <div
                      className={`message-content ${message.error ? "error" : ""} ${message.success ? "success" : ""}`}
                    >
                      {message.success && (
                        <span className="success-heading">
                          <Check size={13} />
                          已应用到编辑器
                        </span>
                      )}
                      {message.role === "assistant" && <div className="message-author">✦ Ueeshop (Super Agent)</div>}
                      {message.attachments?.length > 0 && (
                        <div className="message-attachments">
                          {message.attachments.map((image) => <img key={image.id} src={image.dataUrl} alt={image.name} title={image.name} />)}
                        </div>
                      )}
                      {message.clarification ? (
                        <ClarificationCard
                          clarification={message.clarification}
                          disabled={busy}
                          onAnswer={(answer) => answerClarification(message.clarification.id, answer)}
                          onClose={() => setMessages((current) => current.map((item) => item.clarification?.id === message.clarification.id
                            ? { ...item, clarification: { ...item.clarification, dismissed: true } } : item))}
                        />
                      ) : <p>{message.text}{message.streaming && <span className="stream-cursor" aria-label="正在回复" />}</p>}
                      {message.job_id && jobCard(jobs.find((job) => job.id === message.job_id))}
                      {message.trace && (
                        <details>
                          <summary>查看工具执行记录</summary>
                          <code>{message.trace.join("\n")}</code>
                        </details>
                      )}
                    </div>
                  </div>
                ))}
                {jobs.filter((job) => !messages.some((message) => message.job_id === job.id)).map(jobCard)}
                {operation && (
                  <div className="confirmation-card">
                    <div className="confirmation-label">
                      <span className="dot orange" />
                      等待你的确认
                    </div>

                    {(operation.text_edits || []).length > 0 && (
                      <div className="text-edits">
                        {operation.text_edits.map((edit, i) => (
                          <p key={i}>
                            <del>{edit.old}</del> → <strong>{edit.new}</strong>
                          </p>
                        ))}
                      </div>
                    )}
                    <button
                      className="button dark"
                      disabled={busy}
                      onClick={confirm}
                    >
                      <Sparkles size={14} />
                      开始生成
                    </button>
                    <small>确认后将生成新版本，你仍可一键撤销</small>
                  </div>
                )}
                {busy && (
                  <div className="working-state">
                    <LoaderCircle size={15} className="spin" />
                    <span>{status}</span>
                  </div>
                )}
                <div ref={bottomRef} />
              </div>
              <div className="composer-area">
                {health && !health.configured && (
                  <div className="config-note">
                    {health.offline
                      ? "请启动 FastAPI 后端后刷新页面。"
                      : "在项目 .env 填写 Qwen Key 并重启后端，即可开始真实 AI 对话。"}
                  </div>
                )}
                <form
                  className="composer"
                  onSubmit={(e) => {
                    e.preventDefault();
                    send();
                  }}
                >
                  {imageAttachments.length > 0 && (
                    <div className="composer-attachments" aria-label="待发送图片">
                      {imageAttachments.map((image) => (
                        <div className="composer-attachment" key={image.id}>
                          <img src={image.dataUrl} alt={image.name} title={image.name} />
                          <button type="button" aria-label={`移除图片 ${image.name}`} onClick={() => setImageAttachments((items) => items.filter((item) => item.id !== image.id))}>
                            <X size={12} />
                          </button>
                        </div>
                      ))}
                    </div>
                  )}
                  <textarea
                    aria-label="输入智能编辑要求"
                    value={input}
                    disabled={busy || sessionLoading}
                    onChange={(e) => setInput(e.target.value)}
                    placeholder={activeClarificationId ? "补充澄清问题的答案…" : "描述你想生成、优化或修改的内容…"}
                    rows={2}
                    onKeyDown={(e) => {
                      if (
                        e.key === "Enter" &&
                        !e.shiftKey &&
                        !e.nativeEvent.isComposing
                      ) {
                        e.preventDefault();
                        send();
                      }
                    }}
                  />
                  <input
                    ref={imageInputRef}
                    className="image-file-input"
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    multiple
                    onChange={selectImages}
                    aria-label="选择本地图片"
                  />
                  <div className="composer-bottom">
                    <span>
                      {sessionLoading
                        ? "正在恢复聊天记录…"
                        : busy
                        ? "AI 正在处理中"
                        : operation
                          ? "确认操作，或输入新要求"
                          : activeClarificationId ? "补充答案 · Enter 发送" : "Enter 发送 · Shift + Enter 换行"}
                    </span>
                    <div className="composer-actions">
                      <button
                        type="button"
                        className="upload-image-button"
                        title="上传图片"
                        aria-label="上传本地图片"
                        disabled={busy || sessionLoading || imageAttachments.length >= 3}
                        onClick={() => imageInputRef.current?.click()}
                      >
                        <Plus size={25} strokeWidth={1.8} />
                      </button>
                      <button
                        type="submit"
                        aria-label="发送消息"
                        disabled={busy || sessionLoading || (!input.trim() && !imageAttachments.length)}
                      >
                        {busy ? <LoaderCircle size={19} className="spin" /> : <ArrowUp size={23} strokeWidth={2.5} />}
                      </button>
                    </div>
                  </div>
                </form>
                <div className="assistant-footnote">
                  <Sparkles size={10} />由 Qwen 驱动 · AI 生成内容请检查后使用
                </div>
              </div>
            </aside>
          )}
        </div>
        <div className="workspace-footer">
          <span>UEESHOP AI STUDIO</span>
          <span>专注内容，让 AI 处理排版。</span>
        </div>
      </div>
    </div>
  );
}
