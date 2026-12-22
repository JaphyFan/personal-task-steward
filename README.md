# 个人任务管家 · Personal Task Steward

**简体中文** · [English](README.en.md)

用自然语言记任务、安排今天的工作、跟进和复盘。可以只在对话里做计划，也可以把任务存进 Notion，在 Mac 上同步到 Apple 提醒事项。

## 支持的功能

| 功能 | 可以做什么 | 需要准备 |
| --- | --- | --- |
| 日常规划 | 拆解任务、按空闲时间安排今天、插入临时事项并调整顺序 | 对话中提供任务和可用时间 |
| 跟进与复盘 | 找出等待事项、建议跟进时间、汇总进展和阻塞原因 | 对话材料或已连接的任务库 |
| Notion 任务与项目 | 登记、查找、修改、完成和重新打开任务，按需关联项目 | [Tasks 数据库和模板](docs/notion.md)，项目库可选 |
| Apple 提醒事项 | 按截止时间或提前提醒，改期后重新计算，按项目分清单，同步链接、标签和图片 | [Mac 桥接和快捷指令](docs/macos.md) |
| Apple 日历 | 同步有日期的提醒事项，在日历中查看、编辑和完成同一条任务，不重复创建日历事件 | [开启计划的提醒事项](docs/sync.md#同步到-apple-日历) |
| 批量同步与有限回写 | 同步指定范围，按授权把标题、单点日期、优先级、标签或普通任务完成状态写回 Notion | [批量配置](docs/macos.md#批量同步)和[回写设置](docs/sync.md#同步方向)按需开启 |
| Dots 入口 | 从 Dot 调用指定设备上的同一套管家和任务库 | [连接设备并复制指令](docs/dots.md) |

## 快速开始

[解压项目并用助手打开](docs/install.md)，再按需[接入 Notion](docs/notion.md)。先记一条任务。

> 帮我在 Notion 记一下，下周五下午 6 点前交活动报名表，收到回执就算完成。

保存后，管家会返回任务链接。用它[配置 Mac](docs/macos.md)，再给同一条任务加提醒。

> 前一天晚上 8 点用 Apple 提醒事项提醒我。

这条任务周四晚上提醒，周五下午截止。两端配置好后，也可以一句话说完。

> 帮我在 Notion 记一下，下周三下午 5 点前交月报，当天下午 2 点用 Apple 提醒我。

只做计划无需 Notion 账号或 Mac。写入前如果目标不明确，管家会先询问。同步按请求执行，默认不开启后台任务。Apple 提醒默认跟随同步时的 Mac 系统时区。

## 使用指南

| 想做什么 | 从哪里开始 |
| --- | --- |
| 下载、安装、选择助手 | [安装与首次使用](docs/install.md) · [对话示例](examples/conversations.md) |
| 让 Dot 调用管家 | [连接设备并复制指令](docs/dots.md) |
| 建立任务库 | [Notion 字段、模板与连接器](docs/notion.md) |
| 配置 Apple 提醒事项 | [EventKit、快捷指令与登记库](docs/macos.md) |
| 第一次同步、改期或按需回写 | [同步流程和状态说明](docs/sync.md) |
| 处理失败、备份或换机 | [故障排查与恢复](docs/troubleshooting.md) |

[管家运行指令](agent/personal-task-steward/INSTRUCTIONS.md) · [Notion 录入](skills/notion-work-intake/SKILL.md) · [提醒编排](skills/notion-apple-reminders/SKILL.md) · [桥接源码](tools/notion-apple-bridge/README.md) · [MIT 许可证](LICENSE)
