# Prompt 目录

运行时通过 `backend.prompting.load_prompt()` 加载角色 Prompt，并在前面拼接 `rules.md`。本文件仅说明调用关系，不作为模型提示词加载。

| 文件 | 调用时机 | 输出 |
| --- | --- | --- |
| `rules.md` | 每次加载角色 Prompt 时 | 共同能力边界 |
| `agent.md` | 主 Agent 对话、澄清和工具提案 | 对话或工具调用 |
| `description.md` | 空文档新建描述 | 文案及完整 HTML |
| `local.md` | 已有内容的指定范围扩写或复杂局部修改 | 目标节点的 JSON 片段 |
| `relayout` 组合 Prompt | 整页重新排版 | 完整 HTML |
| `design.md` | 由 `relayout` 组合加载，提供设计分析规则 | 设计过程指导，不单独输出 |
| `html.md` | 由 `relayout` 组合加载，提供 HTML 结构及安全要求 | 与 `design.md` 一起输出完整 HTML |

单独的新建描述当前由 `description.md` 一次生成带 inline style 的 HTML。整体重排把 `design.md` 的设计分析规则与 `html.md` 的执行规则合并为一次 HTML 生成调用；原文占位符、表格、图片、链接及渲染由现有程序校验。用户同时要求生成文案与整体排版时，仍先生成描述，再进入重排阶段。简单静态样式、明确的文案替换及表格列结构调整优先由程序执行，不走整页生成 Prompt。

用户明确指定参考品牌或视觉方向时，`design_references.py` 从 `awesome-design-md` 的设计资料提取一份短参考，作为 `style_reference` 加入本次重排输入；普通 B2B 重排不附带品牌参考，也不增加模型调用。参考仅用于设计决策，不能覆盖原文、图片、参数和富文本规则。

`service.py` 另有语义路由提示词，用于辅助判断任务类型；它不是本目录中的生成 Prompt。

前端传入 1920px PC 设计基准，并将 390px 手机宽度与编辑器实际宽度作为 `responsive_widths`。生成与重排使用桌面宽度规划，任务执行会在其他宽度复核内容是否溢出或被隐藏；富文本不支持媒体查询时，Prompt 要求使用可收缩、可换行的 inline 布局。
