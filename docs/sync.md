# 同步 Notion 与 Apple 提醒事项

**简体中文** · [English](sync.en.md) · [返回首页](../README.md) · [接入 Notion](notion.md) · [安装桥接](macos.md) · [故障恢复](troubleshooting.md)

## 第一次同步

完成[登记库初始化](macos.md#初始化登记库)后，第一条任务已经有 Notion 页面和本地登记。首次使用时把原任务链接附在下面的请求里。如果自己使用的清单或登记库有多个，写明要用哪个。

> 给这条报名任务加个 Apple 提醒，截止前一天晚上 8 点提醒我。把提醒安排存回这条任务。

助手在原页填写[提醒规则](notion.md#创建-new-task-模板)，再将这一页同步到已配置的清单。这次保存用户要求的提醒规则，和允许 Apple 端自行改动 Notion 字段是两件事。默认示例仅从 Notion 向 Apple 同步。

**怎样判断成功**　以首页的报名任务为例，确认助手报告两端结果，且同步状态为 `SYNCED`。在 Apple 提醒事项中打开原清单，应只有一条对应事项，截止为下周五 18:00，提醒为下周四 20:00，链接指向原 Notion 页面。要确认手机通知，还需在手机上单独查看实际送达。

如果显示 `BLOCKED` 或只有一端成功，保留任务链接和操作记录，按[故障恢复](troubleshooting.md)继续原操作。不要重新登记一条同名任务。

## 同步到 Apple 日历

同步带截止日期的任务后，打开 Mac 的“日历”，在左侧日历列表勾选“计划的提醒事项”。如果侧栏隐藏，选取“显示”→“显示日历列表”。全天任务显示在顶部，有时间的任务按截止时刻显示。例如报名任务在周五 18:00 显示，周四 20:00 提前通知。

日历与提醒事项显示同一条记录，可在任一应用中编辑或完成。桥接不会额外创建日历事件或占用时间段。要把允许的改动写回 Notion，需启用[有限双向同步](#同步方向)并再次请求同步。建议使用升级版 iCloud 提醒事项，其他账户的支持可能不同。详见 [Apple 使用说明](https://support.apple.com/zh-cn/guide/reminders/remn2ff3b312/mac)。

## 换时区后

如果 Mac 调整了系统时区，可直接说“把这条报名任务再同步到 Apple 提醒事项”。[时区设置](macos.md#时区设置)决定按当地钟点计算的规则如何变化。同步仅处理本次选定的任务，不自动重排所有清单。已完成的普通事项保留历史，已派发但结果未知的操作先按原请求核对。

## 后续操作

- **新增任务**　例如“在 Notion 记一下，下周三下午 5 点前交月报，当天下午 2 点用 Apple 提醒我”。助手在原数据库创建任务后，用 `enroll` 追加本次获准的页面和白名单。无需重建数据库或重新执行 `init`。
- **改期**　例如“把报名截止改到下周六下午 6 点，保留提前一天的提醒，更新 Apple 提醒事项”。主事项沿用原配对，按相对规则重新计算。只在 Notion 改动后，需要再请求同步，桥接不会自行轮询。
- **查看状态**　`sync-status` 读取本地记录。[observe](../agent/personal-task-steward/TOOLS.md) 可只读核对已配对的 Apple 核心字段。两者都不能替代完整同步。
- **批量或删除**　[批量同步](macos.md#批量同步)需要明确范围。普通同步不删除 Apple 事项，删除已进入 Notion 回收站的副本见[维护说明](../tools/notion-apple-bridge/OPERATIONS.md#删除范围)。

## 读懂同步结果

| 状态 | 代表什么 | 下一步 |
| --- | --- | --- |
| `READY` | `inspect` 确认本地登记库没有未决操作 | 核对生效配置和配对数量 |
| `LOCAL_IDLE` | `sync-status` 确认本地没有未决操作，尚未读取两端 | 首次使用可继续上面的请求。不能据此判断已同步 |
| `PENDING` | 本地还有未核对的操作 | 找到原页面和操作 ID，沿用原请求 |
| `ENROLLED` | 页面已登记并核对白名单 | 重新取页再执行同步 |
| `PLANNED` | 已记录下一步计划 | 助手重新取页，继续同一个 `sync` |
| `READBACK_REQUIRED` | 已派发操作，效果待确认 | 助手重新取页并核对原操作，不重发写入 |
| `NOTION_WRITE_REQUIRED` | 有待执行的 Notion 回写请求 | 只在已获准的双向范围内调用连接器一次，再重新取页核对 |
| `SYNCED` | 本次字段、可见 URL 和媒体已核对，再次比较无待写差异 | 本次完成 |
| `SKIPPED` | 已完成或归档的未配对任务跳过了普通接入 | 如要导入历史，另行指定任务 |
| `NOT_SAVED` | 适配器确认没有保存 | 先处理拒绝原因，再决定是否继续 |
| `BLOCKED` | 资料不完整、冲突或执行受阻 | 保留已成功部分，按具体原因排查 |

遇到 `APPLE_UI_REQUIRED`、`NATIVE_OBSERVATION_REQUIRED` 或任务层级差异时，按[原生功能说明](../skills/notion-apple-reminders/references/native-features.md)处理。部分操作需要当前助手获准访问 Mac 桌面与辅助功能信息。

## 同步方向

- **单向同步**使用 `notion_only`。未填写 `sync_mode` 的旧库也按单向处理。即使漏传 `--no-notion-writeback`，桥接也不会生成或发出 Apple 到 Notion 的回写请求，包括普通任务完成。保留该开关还能限制本次调用，即使所选登记库允许双向同步。`--require-creation-receipt` 要求取得新建 Apple 事项的原始回执再配对。
- **有限双向同步**还要提供最新的完整数据源 `schema`。只有配置为 `limited` 且已明确授权时才移除 `--no-notion-writeback`。收到 `NOTION_WRITE_REQUIRED` 后，助手通过连接器执行一次指定的回写，再重新读取核对。可回写标题、单点日期、优先级、已有标签和普通一次性任务的完成状态。两端修改冲突时保留双方。

方向以 `inspect` 读出的登记库配置为准。单向模式遇到需要回写的变化会暂停并保留两端数据。升级前已发出的请求仍可核对结果，未发出的旧回写计划不会绕过当前设置。用户直接要求助手在 Notion 中登记或修改任务，仍按 [Notion 录入流程](notion.md#连接器能力对照)处理。

## 脚本如何配合

```mermaid
flowchart TD
    N["Notion Tasks"] <-->|"读取或获准写入"| A["助手与 Notion 连接器"]
    A -->|"完整页面"| B["run.py sync"]
    B -.->|"获准的回写请求"| A
    B <-->|"配对与回执"| L[("本机 SQLite")]
    B <--> E["EventKit 桥接应用"]
    B <--> S["通用快捷指令"]
    E <-->|"核心字段与原生 URL"| R["同一条 Apple 提醒事项"]
    S <-->|"可见 URL、标签与图片"| R
```

1. **读 Notion。** 助手按[录入流程](../skills/notion-work-intake/SKILL.md)保存任务或提醒规则，再用连接器完整读取原页。桥接按 Codex 的 Notion 连接器格式读取 `id`、`text`、`page_last_edited_at`，并从正文解析数据源、属性和内容。单独的链接无法直接传给[解析代码](../tools/notion-apple-bridge/bridge.py)。
2. **找原配对。** [同步入口](../tools/notion-apple-bridge/sync_entry.py)核对登记范围和未完成的操作。已配对任务复用原 ID。后续新增任务经授权后用 [enroll](../tools/notion-apple-bridge/OPERATIONS.md#单条新任务登记) 追加页面和精确 URL，有图片时先用 `cache-assets` 登记原件。
3. **比较并保存。** [工作流](../tools/notion-apple-bridge/workflow.py)先读取现状。EventKit 为新任务创建提醒事项并返回回执，已配对任务只更新有变化的字段。快捷指令按标题、备注、完成状态和适用的截止时间筛选，核对唯一匹配、清单和原链接。先处理可见 URL，再按需处理标签和图片。匹配有歧义时停止。
4. **读回确认。** 每次 `sync` 最多推进一个阶段。返回 `PLANNED` 或 `READBACK_REQUIRED` 时，助手重新读取 Notion 原页，再继续同一操作。只有收到 `SYNCED`，才表示本次核心字段、可见 URL 和媒体已核对，且再次比较没有待写差异。手机显示和通知送达需要在设备上另行确认。

### 命令行输入

日常使用只需要前面的对话请求。下方是助手在项目根目录调用的单向同步命令，**可能写入 Apple**。`--input -` 会等待标准输入直至读到文件结束。单独把命令粘贴到终端不会自行获取 Notion 页面。

```sh
python3.12 -B skills/notion-apple-reminders/scripts/run.py sync \
  --db .local-runtime/notion-apple-bridge/demo.sqlite --input - \
  --no-notion-writeback --require-creation-receipt
```

调用方通过标准输入传一个 JSON 对象。具体结构见[运行契约](../skills/notion-apple-reminders/references/workflow.md#固定入口)。

| 命令 | JSON 中要提供的字段 |
| --- | --- |
| `sync` 单向 | `page` 为本轮完整的 Notion 连接器页面对象 |
| `sync` 有限双向 | `page` 以及本轮完整的数据源 `schema` |
| `enroll` 新任务 | `page` 和 `new_task: true`，只对本次请求新增的任务执行 |

每次继续都要真正重新读取原页。不要用链接、手拼对象、上一次缓存的 JSON 或未授权的其他任务代替。

## 在本地查看提醒候选

在项目根目录运行以下命令，读取仓库内的[虚构任务](../examples/propose.json)。此命令无需登记库，不会写入 Notion 或 Apple。

```sh
python3.12 -B skills/notion-apple-reminders/scripts/run.py propose --input examples/propose.json
```

候选默认使用 `system`。如需固定时区，可以在输入 JSON 中和 `source` 同级添加 `"timezone": "Asia/Shanghai"`。返回的 `CANDIDATE` 仅表示生成了候选规则。这一步不会启用提醒，也不属于日常录入的必经步骤。
