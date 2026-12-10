# AI 智能编辑多场景验证

- 来源：当前默认泵详情副本；隔离会话，不写回用户正在编辑的会话。
- 模型：qwen3.8-max
- 视口：1920px 桌面基准 + 390px 响应式检查。

## unsupported_copy
- 用户指令：在 Product Highlights 末尾新增一条能效提升卖点，其他内容不变。
- 预期：clarification
- 确认参数：null
- 生成状态：no_job; error=None
- 耗时：2.38 秒

## orange_table_header
- 用户指令：将 Technical Specifications 参数表的表头背景改为橙色，文字保持白色，其他内容不变。
- 预期：confirm
- 确认参数：{"task_type": "modify", "requirements": "将 Technical Specifications 参数表的表头背景改为橙色，文字保持白色，其他内容不变。", "execution_plan": "", "summary": "将参数表表头背景色调整为橙色、文字颜色调整为白色，其他内容保持不变。", "target_selector": "", "table_columns": null, "style_changes": {}, "style_rules": [{"selector": "table thead tr th", "style_changes": {"background-color": "orange", "color": "#FFFFFF"}}], "relayout_after": false}
- 生成状态：succeeded; error=None
- 耗时：9.72 秒

## explicit_layout_change
- 用户指令：请重新排版整个页面，明确改变当前模块构图：将 Product Highlights 放到产品标题和简介之后，改为三列横向重点展示；Technical Specifications 保持完整表格，FAQ 放在参数表之后。保留所有原文、链接、图片和表格数据，不新增文案。
- 预期：confirm
- 确认参数：null
- 生成状态：no_job; error=None
- 耗时：4.58 秒
