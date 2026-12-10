# AI 智能编辑失败项修复复测

## 结论

原报告中已定位的程序校验、路由和组合布局问题已修复。后端全量测试最终为 **266 passed**。组合扩写与左右布局的真实 Qwen 输出经当前修复逻辑处理后，在 1920px 与 390px 渲染并通过内容、布局检查。

有一项边界：最新一次真实 Agent 复测在 240 秒内没有收到确认卡（`no_confirmation`），因此这次请求未进入生成阶段；不能将它报告为端到端通过。前一次真实 Agent 结果与新增程序修复合并验证后通过。线上 Ueeshop 编辑器仍未接入测试。

## 修复内容

- `backend/validation.py`：局部样式校验对 HTML charset 大小写规范化；明确布局变化时，保护原句内容和数量，同时允许完整句子随布局移动；普通任务仍按原有顺序保护。
- `backend/content_lock.py`：移除模型新增文案时，清理由此产生的空标题/段落壳，保留原 HTML 已有空结构。
- `backend/service.py`：扩写与布局组合任务的事实来源、任务路由和重排内容校验保持正确；修复整页保留构图样式请求的路由距离判断。
- `backend/generator.py`：明确左右并列请求需要目标模块两侧都有实际内容；忽略其他模块的双栏结构和 CTA 链接对目标栏的误满足。
- `backend/html_normalization.py`：当模型已建立左右布局，但把实际文案留在一侧、另一侧为空或仅有 CTA 时，将已有独立文案块移入空栏；若模型漏建栏，则按原列样式补出同级栏。不创作文案、不改变文字内容。
- `backend/prompts/html.md`、`backend/prompts/local.md`：明确左右栏需要承载各自内容，并限制 B2B 采购提醒不能编造资料未支持的流程收益。
- 测试覆盖以上边界、目标模块选择、非布局任务不触发自动调整、文字/表格/媒体保护。

## 验证

- 完整后端测试：`266 passed`。
- 关键局部回归：HTML 字符集规范化、标题/表头局部样式、段落目标定位、组合扩写上下文、空结构清理。
- 修复后的组合案例：真实候选来自 `fixed-combo-rerun12`；程序布局修复后的文件为 `06-copy-expansion-and-layout-autofixed.html`，内容与布局校验均通过。
- 浏览器渲染检查：1920px 和 390px 的 `scrollWidth` 分别为 1920 和 390；询价模块两栏均有内容。手机端按响应式规则堆叠，没有页面级横向溢出。
- 最新 Agent 复测记录：`fixed-combo-rerun13/results.json`，状态为 `no_confirmation`、240 秒超时；原因是没有收到确认卡，未发生 HTML 生成或覆盖。

## 查看产物

- [1920px 修复后渲染](./fixed-combo-rerun12/06-copy-expansion-and-layout-autofixed-1920.png)
- [390px 修复后渲染](./fixed-combo-rerun12/06-copy-expansion-and-layout-autofixed-390.png)
- [修复后 HTML](./fixed-combo-rerun12/06-copy-expansion-and-layout-autofixed.html)
- [最后一次 Agent 复测记录](./fixed-combo-rerun13/results.json)

## 尚未覆盖

- 真实 Qwen 在新增布局校验失败后的自动修复是否每次都能自行产出正确双栏：有一次模型请求未进入确认阶段，未获得该次结果。程序后处理已在真实候选上验证。
- 线上 Ueeshop 富文本粘贴、过滤和保存往返。
- 空表单资料场景；后端固定注入示例商品资料，不能通过现有 API 构造可信空表单。
