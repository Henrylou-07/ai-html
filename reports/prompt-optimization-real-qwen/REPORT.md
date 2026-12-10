# Prompt 与生成逻辑优化验证报告

日期：2026-10-27（本地时间）
模型：阿里云百炼 Qwen Plus（真实 API；`.env` 中的 Key 未进入报告）

## 改动摘要

- `backend/prompts/description.md`：描述结构按产品事实与用户要求自适应；不固定标题顺序或条目数量；把参数视为封闭事实，不用推断补成兼容性、应用或性能收益。
- `backend/prompts/design.md`：新增 `layout_change_required` 布尔值；明确区分布局重设计与纯视觉风格调整，并要求布局变化对应到可核验的关系、内容顺序或比例。
- `backend/prompts/html.md`：按该布尔值落地设计；删去不会被调用的局部修改规则，避免与 `local.md` 的真实调用路径冲突。
- `backend/prompts/local.md`：扩写与局部修改保持目标范围；明确精确替换由程序执行；补充参数不得推导出产品能力的规则。
- `backend/generator.py`：精确 `old → new`（含与单目标样式值并用）走确定性替换、样式应用和原校验，不请求 Qwen；重排方案解析与构图校验使用 `layout_change_required`；构图校验失败时重新规划一次。
- `backend/html_normalization.py`：按设计方案适配已生成的主视觉列顺序和可收缩宽度；上下布局遇到 `width:100% + height:auto + max-height` 冲突时改为等比宽度约束，避免图片变形。
- `backend/fact_check.py`：逐条审核生成的事实主张，特别检查从电压、编码器分辨率、IP 等参数推导出的兼容性、应用或安装结论。

## 自动化验证

- 后端：`147 passed`。
- 前端：`5 passed`。
- Vite production build：通过。
- 新增回归覆盖：精确文案替换不调用模型；文本+样式合并走程序；纯视觉任务可保留构图；布局任务需实测构图变化；单次重试重新规划；横向主视觉顺序/列宽适配；图片比例保护；事实核验提示逐条检查。

## 真实 Qwen 验证

- 产品描述使用 `qwen-plus`，测试工业离心泵和伺服控制器，并对同一泵产品分别指定“采购参数摘要”和“两段中文+参数表”。输出结构随要求变化：泵摘要输出标题/一段说明/参数表；另一需求输出两段中文/参数表。HTML 结构校验均通过。
- 伺服控制器首次原始回答曾编造 PLC/协议兼容、回零、安装环境等信息；强化后的核验识别到这些 unsupported claims。随后通过实际 `DemoService.execute` 的生成、事实核验、一次修复路径重跑，生成被应用，事实校验通过，最终输出仅陈述提供的规格。记录见 `service-description-20261027-152905/result.json` 和 `result.html`。
- 真实 Qwen 生成的伺服控制器重排候选最初因 420 + 220 + 24px 超过 592px 可用宽度而换行，且图文方向与计划相反。经程序按计划适配后，Chromium 实测 `hero_relation=right`、构图变化为真、无横向溢出/异常断词/裁切/隐藏，HTML 内容校验通过。记录见 `real-layout-fitted.json`。
- 真实 Qwen 生成的离心泵重排候选设置 `max-height`，导致实测图片变形。程序将高度限制换算为等比 `max-width` 后，Chromium 实测无变形且构图变化为真；HTML、图片、链接与参数校验通过。记录见 `real-pump-layout-fitted.json`。

实时样例和完整 HTML 位于 `reports/prompt-optimization-real-qwen/`；原始 Qwen 回答保留在报告目录中，可对照查看。布局验证使用项目的 Playwright/Chromium 实测脚本，而非只检查 HTML 字符串。

## 尚存问题

- 视觉结构及事实生成具有模型随机性；服务保留事实核验与一次自动修复，仍可能对极少数输入失败并安全保留原文。
- Qwen 的单次请求仍可能超过一分钟，尤其是“设计方案 + 整页 HTML + 校验修复”路径。
- 描述多样性按内容与用户要求变化，不做随机轮换；这次验证覆盖三种真实请求，未构成大规模统计基准。

