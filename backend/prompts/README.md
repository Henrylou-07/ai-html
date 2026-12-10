# Prompt 目录

目录中有 4 份运行时角色 Prompt、2 份执行阶段共用片段；`README.md` 是说明文档，不会发送给模型。`relayout` 是 `html.md` 的运行时别名，不是额外文件。`design.md` 作为视觉指导片段，由内容生成和整页重排 Prompt 共同加载。

| 文件 | 实际职责 | 加载方式 |
| --- | --- | --- |
| `agent.md` | 对话决策、澄清、操作提案与范围判断；不生成 HTML | 单独加载 |
| `description.md` | 空白 HTML 的内容生成和初始排版 | `rules.md + design.md + description.md` |
| `html.md` | 整页重排 | `rules.md + design.md + html.md`；`relayout` 为别名 |
| `local.md` | 已有 HTML 的文案或局部修改 | `rules.md + local.md` |
| `rules.md` | 执行阶段共用的内容、素材、安全与 HTML 规则 | `description`、`html/relayout`、`local` 加载；不加载到 Agent 对话 Prompt |
| `design.md` | 页面视觉设计指导 | `description` 与 `html/relayout` 加载 |

所有 HTML 生成路径都使用 HTML 输出。整页路径返回完整 HTML；局部路径返回单个 HTML 结果容器，程序按目标顺序把节点合入当前文档，因此结果只影响确认范围。内部没有 JSON 片段协议。

空白页面使用 `description` 一次完成内容和排版；已有页面的生成、扩写、改写和局部编辑都通过 `local` 输出目标片段；整页重新排版使用 `html/relayout`。组合任务由 Agent 根据依赖顺序调用执行工具，后续阶段读取前一阶段的最新 HTML。简单样式、明确原文替换和支持的表格列调整继续使用程序路径。

提示词不预设页面类型。Agent 和生成器结合当前 HTML、用户需求、当前商品字段（如有）、对话和参考素材，动态理解页面用途。
