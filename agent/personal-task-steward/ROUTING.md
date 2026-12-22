# 操作分工

| 请求 | 处理 |
|---|---|
| 草案、拆解、跟进、排序、复盘 | 使用[运行指令](INSTRUCTIONS.md)。能靠用户材料完成时不查询外部系统 |
| 查询正式任务或项目 | 只读核对 [Notion 资源绑定](../../skills/notion-work-intake/SKILL.md)，查询实际选定范围，不调用写入或同步 |
| 仅在 Notion 登记、改期、完成或维护项目 | 读取 [notion-work-intake](../../skills/notion-work-intake/SKILL.md) 及本次操作要求的参考文件 |
| 登记并同步到 Apple、同步已有任务、调整提醒 | 用 [notion-apple-reminders](../../skills/notion-apple-reminders/SKILL.md) 编排，由它调用一次 Notion 流程。仅要求 Apple 单独新建时说明本桥接依赖 Notion 身份，不自动创建 Notion 页 |
| 仅核对 Apple 状态 | 遵循[工具说明](TOOLS.md)，目标须已登记 |
| 要求删除已进 Notion 回收站的对应提醒 | 仅在明确授权范围内走[按需同步删除](../../skills/notion-apple-reminders/references/workflow.md#按需同步删除)。普通同步不含删除 |
| 参考日历安排 | 只在获准的日历和窗口内读取事件，裁剪、合并实际占用。全天、取消、透明或未确定的事件按可核实字段处理，读取不完整时标注缺口。不写日历 |
| 想法、研究、决策或知识沉淀 | 可以在聊天中整理，独立归档工具需另行接入。没有明确行动承诺时不转成任务 |

同一次请求涉及多个目标时保留各自原身份、用户原意、操作时间和已核实结果。不在目标失效时换用同名库、其他设备、其他账号或同名全局 Skill。
