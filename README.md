# Ueeshop AI 智能编辑 Demo

本地单用户演示：React + Vite、FastAPI、NousResearch Hermes Agent 与 CPA OpenAI 兼容接口。Hermes 负责理解对话、澄清及提出编辑操作；模型密钥只由后端和本机 Hermes 网关读取。

## Windows 启动

在项目根目录安装 Python 3.12+、Node.js 22.12+ 后运行：

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r backend/requirements.lock.txt
npm ci
npx playwright install chromium
```

首次配置时复制 `.env.example` 为 `.env`，填写 `CPA_API_KEY`、安装 Hermes，并设置 `HERMES_HOME` 为专供此 Demo 使用的 Hermes profile 目录。为 `HERMES_API_KEY` 生成一个本地随机值（例如 `python -c "import secrets; print(secrets.token_urlsafe(32))"`），该值只用于本机 FastAPI 与 Hermes 网关之间的认证。不要将模型密钥放进前端或聊天。CPA 地址与模型通过 `CPA_BASE_URL`、`CPA_MODEL` 配置；旧 DashScope/Qwen 变量仍作为兼容回退。

分别启动 Hermes 网关、FastAPI 和前端：

```powershell
# 自动配置专用 Hermes profile 并启动本机 API Server；参数协议代码变化时会重启 Gateway/MCP 子进程
.\.venv\Scripts\python -m backend.hermes_gateway

.\.venv\Scripts\python -m uvicorn backend.main:app --host 127.0.0.1 --port 18762
npm run dev
```

修改编辑参数定义或 MCP 工具后，需要让 Hermes Gateway 与 FastAPI 使用同一份代码。Gateway 进程会监控参数协议和 MCP 文件并在变化后自动重载；部署此重载逻辑时，先重启一次 Gateway。提案回显会附带参数协议版本，版本不一致时会明确提示，不会作为 Agent 格式错误盲目重试。

访问 http://127.0.0.1:18761/；后端文档为 http://127.0.0.1:18762/docs。不使用 8000 端口。

## 使用与数据保存

点击「AI 智能编辑」打开助手，查看示例产品资料，并输入生成描述、扩写指定段落、重新排版、局部修改或普通问题。明确的生成任务会显示摘要和「开始生成」；混合文案与排版要求只需确认一次。空文档可根据示例资料生成描述，修改或重排已有内容需要先添加内容。

生成排版默认以 1920px 作为 PC 设计基准，并在 390px 手机宽度和编辑器当前实际宽度进行溢出、断行、隐藏内容及图片比例校验。富文本只使用 inline style，因此响应式布局通过流式宽度与可换行布局实现，不使用 CSS 媒体查询。

聊天输入框左侧的「+」可上传最多 3 张 PNG、JPG 或 WebP 图片（每张不超过 5 MB）。发送后图片会保存到 `.runtime/uploads/` 并通过 `/uploads/...` 提供访问地址。可以直接说明“用这张图替换产品主图”；助手会确认替换目标，确认后只更新对应图片的 `src`，保留 `alt` 和其他内容。若目标图片不明确会先询问；也可以提供可访问的图片 URL。上传图片同时由 `QWEN_VISION_MODEL`（默认 `qwen3-vl-plus`）提取可见信息作为本轮参考；视觉识别不可用时仍可按地址替换，图片中未核实的型号和参数不会当作事实。可在 `.env` 覆盖视觉模型名称。

确认后任务在后端运行，断开页面不会取消。当前页面仍打开且文档与提交快照一致时，成功结果自动应用；否则结果保存在聊天中，可点击「应用此版本」并确认覆盖。失败可点击「重新生成」，再次确认后使用上次原始输入快照。历史应用不调用模型，可使用撤销恢复。

会话、消息、任务和完整结果保存在 `.runtime/smart-edit.sqlite`，Agent checkpoint 保存在 `.runtime/checkpoints.sqlite`；本目录已加入 `.gitignore`。浏览器不持久化当前编辑内容；每次刷新都会恢复到示例产品 HTML 和初始版本，并新建空白助手会话，不恢复上次聊天、待确认卡片或任务列表。旧会话记录保留在后端数据库中，但不会显示在新 Demo 状态。刷新页面不会取消已提交的后端任务；其结果仍记录在原会话中，不会自动应用到刷新后的新页面。服务被终止时运行中的任务会在下次启动后标记为失败，可重试；没有后台队列集群、登录或真实扣费。请勿直接删除 `.runtime`，否则对应聊天和结果无法恢复。

## Agent、生成与校验

主 Agent 使用 Hermes Agent API Server，模型由 `CPA_MODEL` 配置（当前为 `deepseek-v4-flash`）。本项目的 `smart_edit` MCP 工具集包含既有的 `propose_edit` 确认提案工具，以及三个执行工具：`generate`、`modify`、`reformat`。提案阶段只有 `propose_edit` 能创建确认卡片；执行工具需要确认后由后端创建的有效任务授权，不能在确认前改 HTML。确认后 Hermes 可按已确认范围选择一个或多个执行工具；组合调用顺序由 Agent 根据任务决定，后续工具自动使用前一步成功返回的最新 HTML。FastAPI 仍负责授权、快照、版本检查、共享生成器、程序化样式/表格操作、最终 HTML 校验、失败保护和重试。提案参数不一致时会在确认前反馈给 Agent 校正；执行阶段所有工具共享一次校验修复预算，失败时保留原内容。LangChain 不再承担主 Agent 的意图判断；现有 `ChatOpenAI` 调用仍用于生成器、事实核对和图片识别。旧 LangGraph checkpoint 保留供兼容，新的 Hermes 对话上下文与待确认参数由 Demo 会话记录管理。

Hermes 配置需满足以下约束：

- Hermes 的模型指向同一 OpenAI 兼容接口，模型名与 `CPA_MODEL` 一致；CPA 密钥仅从后端/Hermes 网关进程环境读取，不放进前端或仓库。
- Hermes API Server 仅绑定 `127.0.0.1`，启用 Bearer Key；项目 `.env` 中的 `HERMES_API_URL` 指向它，`HERMES_API_KEY` 与 Hermes 的 `API_SERVER_KEY` 相同。
- `platform_toolsets.api_server` 只启用 `smart_edit`；`mcp_servers.smart_edit` 只启动 `backend.hermes_proposal_mcp`。该 MCP 服务只暴露提案工具和三种编辑工具；编辑调用通过本机密钥认证，并要求存在确认后注册的任务上下文。不要启用 Hermes 的 shell、文件、浏览器或其他工具集。

项目 `.env.example` 中的 `AGENT_RUNTIME=hermes`、`HERMES_API_URL` 和 `HERMES_API_KEY` 控制 Agent 接入。首次启动 `backend.hermes_gateway` 时，会把专用 `HERMES_HOME` 中的 Hermes 配置设为同一 CPA 模型，并仅启用 `smart_edit` MCP 工具集。用户消息阶段由 Hermes 判断意图并提出待确认方案；确认后异步启动一次编辑 Agent 任务，Agent 使用 `generate`、`modify`、`reformat` 中已授权的工具。生成工具继续复用 `description.md`/`local.md` 和现有模型生成器，排版工具复用 `design.md + html.md` 生成规范，简单样式、表格和精确替换继续走程序路径。Agent 不通过独立路由模型调用选择意图。

- `backend/prompts/agent.md`：意图识别和编辑提案参数；Hermes 运行时映射到 `mcp__smart_edit__propose_edit`。
- `backend/prompts/description.md`：依据产品资料创作文案、组织信息及生成 HTML 的任务要求。
- `backend/prompts/local.md`：局部修改和扩写的片段输出规则。
- `backend/prompts/design.md`：新建描述和整页重排共用的视觉设计指导，强调单页协调与内容驱动的多样性。
- `backend/prompts/html.md`：整页重排的 HTML 落地、原文素材保护及响应式要求。
- `backend/prompts/README.md`：Prompt 分工与加载组合说明，仅供开发者阅读，不作为模型指令加载。
- `backend/design_references.py`：仅对明确的参考风格提供精简设计线索；不固定产品详情模板。
- `backend/content_lock.py`：恢复原文占位符、原句及媒体属性；新增内容仍由校验器拒绝。
- `backend/prompts/rules.md`：共用的静态富文本能力边界。
- `backend/validation.py`：安全、图片、链接、表格、原文及指定范围校验；`backend/storage.py` 管理持久任务。

可用 `.venv\\Scripts\\python.exe scripts\\call_cpa.py` 发送一条最小聊天请求，检查当前 `.env` 中的 CPA 配置；也可用 `--message "..."` 自定义请求内容。

描述范围外的 HTML 从原文保留。整篇重排保持原文逐字不变，同时允许调整完整模块顺序、图文关系及版式；程序保护原文占位符、表格行列关系、图片和链接。布局检测拦截溢出、异常断词、隐藏/裁切及图片变形。新建描述会核对事实并在失败时修复；模型核对仍可能漏判，发布前应根据产品资料人工核对。

## 接口

- `GET /api/health`、`GET /api/product-info`：配置状态和示例产品资料。
- `POST /api/sessions`、`GET /api/sessions/{id}`：创建或恢复会话、聊天及任务。
- `POST /api/sessions/{id}/messages`：发送当前 HTML、版本与需求，流式返回对话或确认卡片。
- `POST /api/sessions/{id}/confirm`：单次消费确认并返回 `job_id`；`GET /api/sessions/{id}/jobs/{job_id}` 查询状态和结果。
- `POST /api/sessions/{id}/jobs/{job_id}/retry`：为失败任务创建基于原快照的新确认，不执行生成。

## 测试

```powershell
.\.venv\Scripts\python -m pytest backend/tests -q
npm test
npm run build
npm run test:e2e
.\.venv\Scripts\python -m backend.live_smart_check
```

最后一条需先启动后端并配置 Key，真实调用 CPA 当前配置的模型，产物保存在 `reports/live-smart-edit/`。默认浏览器测试使用明确标记的测试替身，真实模型浏览器验收是单独的 opt-in 测试。历史和本轮结果见 `reports/TEST_RESULTS.md`。

局部修改及耗时的真实 API 测试：`.\.venv\Scripts\python -m backend.live_local_edit_check`；结果保存在 `reports/live-local-edit/`。
