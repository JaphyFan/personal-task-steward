# Notion 与 Apple 提醒事项桥接源码

[配置本机](../../docs/macos.md) · [同步流程](../../skills/notion-apple-reminders/references/workflow.md) · [维护与恢复](OPERATIONS.md)

| 源码 | 职责 |
|---|---|
| [run.py](../../skills/notion-apple-reminders/scripts/run.py)、[workflow.py](workflow.py)、[sync_entry.py](sync_entry.py) | 解析请求，为已登记的任务选择计划、派发、核验或续办步骤 |
| [bridge.py](bridge.py)、[reconciliation.py](reconciliation.py) | SQLite 配对、操作回执和字段组比较。双端冲突保留双方 |
| [observation.py](observation.py)、[eventkit.swift](eventkit.swift)、[build.py](build.py) | 独立读回、原生字段、本地应用构建 |
| [build_shortcuts.py](build_shortcuts.py)、[shortcuts_io.py](shortcuts_io.py)、[media.py](media.py) | 生成通用快捷指令，核对 URL、Tags 和图片 |
| [bridge_timezone.py](bridge_timezone.py) | 每次同步解析[系统时区或固定时区](../../docs/macos.md#时区设置)，检查当地时间歧义 |
| [reminder_plan.py](reminder_plan.py)、[reminder_roles.py](reminder_roles.py)、[task_graph.py](task_graph.py)、[series.py](series.py) | 提醒时间、主事项和准备项、一层父子关系、周期实例 |
| [daily_sync.py](daily_sync.py)、[trash_deletion.py](trash_deletion.py) | 按明确配置准备批次。另行授权后核对回收站证据和原副本 |

桥接不保存 Notion 令牌。读写 Notion 由助手调用专用连接器完成。特殊场景见[原生功能](../../skills/notion-apple-reminders/references/native-features.md)及[架构](../../skills/notion-apple-reminders/references/architecture.md)。旧版 [JXA 适配器](reminders.js) 只保留按明确目标读取，日常使用 EventKit。

收到 `PLANNED` 或 `READBACK_REQUIRED` 表示仍有后续步骤。`SYNCED` 对应该次任务的字段和媒体核验完成且复跑零操作。`BLOCKED` 时先看缺失的证据和原操作，不能直接重放。手机实收、跨设备状态和完整业务效果分别确认。

本目录保留 `test_*.py` 离线用例，外部操作以模拟边界和隔离登记库为主。用例本身不能证明读者的账号或设备已连通。
