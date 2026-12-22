# 从零搭建 Notion 任务库

**简体中文** · [English](notion.en.md) · [返回首页](../README.md) · [安装项目](install.md) · [Mac 提醒](macos.md)

在 Notion 创建 `Tasks` 数据库，设置字段和 `New task` 模板，再将数据库绑定到管家。已有任务库可以直接从[核对字段](#配置任务字段)开始。只用 Notion 可以跳过 Mac 配置。

[建库](#创建-tasks-数据库) · [配置字段](#配置任务字段) · [制作模板](#创建-new-task-模板) · [连接助手](#连接-notion) · [绑定数据源](#连接并绑定数据源) · [记录第一条任务](#记录第一条任务)

## 创建 Tasks 数据库

1. 在自己的 Notion 工作区新建一个页面，输入 `/database`，选择表格形式的**新数据库**，命名为 `Tasks`。如果出现选择数据源的提示，选择新建数据源。每一行对应一条能打开的任务页面。
2. 点击第一列的列名，将已有的标题列重命名为 `Task name`，保留标题类型。点击表格最右侧的 `+`，按下表逐项添加属性。
3. 将数据库打开为完整页面，后面会用到这个页面的链接。若使用已有任务库，请打开原始数据库，避免误选只显示部分任务的链接视图。

可参阅 Notion 官方的[建库步骤](https://www.notion.com/zh-cn/help/create-a-database)和[属性设置](https://www.notion.com/zh-cn/help/database-properties)。

## 配置任务字段

**建议先配好这四列。** 新建时照抄第一列的英文名称，保留大小写和空格。这样可以沿用[任务录入规则](../skills/notion-work-intake/references/task-contract.md)和 [Apple 桥接配置](../examples/profile.example.json)。最后一列展示报名任务创建后的值，不用预填。

| 属性名 | Notion 类型 | 设置与用途 | 报名任务示例 |
| --- | --- | --- | --- |
| `Task name` | 标题（Title） | 使用首列，每项任务一个标题 | 提交活动报名表 |
| `Status` | 状态（Status） | 按下方分组设置选项，模板初始值为 `Not Started` | `Not Started` |
| `Due` | 日期（Date） | 只存截止日期。有明确时刻才包含时间，没给截止就留空 | 下周五 18:00 |
| `Completed At` | 日期（Date） | 使用可编辑的日期属性。管家在 Notion 直接完成任务时写入完成时刻，重新打开时清空 | 初始为空 |

点击 `Status` 列名，选择“编辑属性”，在三个状态组中重命名或新增下列选项。需要匹配的是**选项名称**，分组名可以跟随 Notion 的界面语言。

| 状态组 | 选项 | 管家如何使用 |
| --- | --- | --- |
| 待办 | `Not Started` | 新任务的默认状态 |
| 进行中 | `In Progress` | 已开始、仍需跟进的任务 |
| 已完成 | `Done`、`Archived` | 两个独立选项。`Done` 表示完成，`Archived` 用于业务归档，页面仍保留在库内 |

Apple 桥接按上述状态值识别任务，完成回写使用 `Done`。从 Apple 回写普通任务完成时只更新 `Status`，保留原 `Completed At`。如果希望复盘时有准确的完成时刻，可直接让管家在 Notion 中完成任务。

**按需添加以下属性。** 首次记录报名任务可以跳过这一步。

| 属性名 | Notion 类型 | 配置方法 |
| --- | --- | --- |
| `Priority` | 选择（Select） | 建立 `High`、`Medium`、`Low` 三个选项。没有指定优先级时可留空 |
| `Tags` | 多选（Multi-select） | 先建立常用选项，例如 `报名`、`材料`。同步到 Apple 时用不含空格和 `#` 的标签。回写只接受已有选项 |
| `Project` | 关联关系（Relation） | 指向 `Projects` 数据库。建议限制为一个页面，方便桥接选择唯一的项目清单 |
| `Outcome` | 文本（Text） | 保存已发生的实际结果，例如“已收到报名回执”。任务完成前的判断条件写在正文“完成标准”中 |

需要按项目管理时，另建 `Projects` 数据库。把标题列命名为 `Project name`，添加 `Status`（状态），按需加 `Dates`（日期）和 `People`（人员）。回到 `Tasks` 创建 [Project 关联](https://www.notion.com/zh-cn/help/relations-and-rollups)。要让管家创建项目，还需按[项目模板说明](../skills/notion-work-intake/references/project-contract.md)建立 `Basic Project Template`。项目关系从任务这一侧填写。

## 创建 New task 模板

1. 在 `Tasks` 数据库右上角点击“新建”（`New`）旁的下拉箭头，选择“新建模板”（`+ New template`）。将模板命名为 `New task`，注意大小写。可参考 [Notion 数据库模板](https://www.notion.com/zh-cn/help/database-templates)。
2. 在模板属性区把 `Status` 设为 `Not Started`。`Due`、`Completed At`、`Project` 等留空，避免每条任务都带上同一个日期或项目。
3. 在属性区下方编辑页面正文。照下面的结构创建**二级标题**，每个标题只出现一次。可以输入 `/` 后选择“二级标题”（Heading 2），或在粘贴后将对应行改为标题块。标题下先留空，整段不要放进代码块。

```markdown
## 完成标准

## 备注

## 提醒安排

## 任务资料
```

| 正文标题 | 何时需要 | 填什么 |
| --- | --- | --- |
| 完成标准 | 基础模板保留 | 判断任务完成的条件，例如“收到报名回执” |
| 备注 | 基础模板保留 | 任务背景、链接、步骤、执行时段等。比如“周四下午整理材料”放在这里，`Due` 仍为周五 |
| 提醒安排 | 要由管家设置 Apple 提醒时保留 | 仅在具体任务上填写类型、时区和提醒规则，下面有完整示例 |
| 任务资料 | 需要地址或图片时保留 | 地址单独写成 `地址：活动中心一楼`，图片使用 Notion 图片块 |

只用 Notion 时保留前两个标题即可。关闭模板编辑页，回到“新建”下拉菜单，确认能看到 `New task`。管家创建任务时会指定这个模板，无需设为全库默认或开启重复创建。

**示例任务的提醒安排。** [快速开始](../README.md#快速开始)中的第二条请求会让管家在原任务页填写下面的内容。请把具体规则留在任务页，避免所有新任务都继承报名提醒。

```text
## 提醒安排
类型：自定义
时区：system
提醒1：提前 1 天 20:00
```

`时区：system` 表示每次同步按 Mac 当前时区计算。用户明确指定时区时，保留具体名称，例如 `时区：Asia/Shanghai`。详见[时区设置](macos.md#时区设置)。

任务页中已有该标题时，只填示例中的后三行，不再添加标题。使用中文全角冒号，每个字段独占一行。清掉这节里多余的空白块和示例文字，规则结束后紧接下一标题。这条[相对提醒规则](../skills/notion-apple-reminders/references/workflow.md#提醒安排与候选工具)会随截止日期重新计算。

**模板可以留空，送入 Apple 同步的页面不能带空的“提醒安排”标题。** 空标题会被[解析器](../tools/notion-apple-bridge/reminder_plan.py)拒绝。已有页面如果完全没有这一节，普通任务按截止时间提醒，只有截止日期时默认当天 09:00。

### 已有任务从 Notion 转到 Apple

如果开始时只建了“完成标准”和“备注”，先在 `New task` 模板中加入“提醒安排”，再打开要同步的**原任务页**单独核对。模板变更不会补到已创建的页面。缺少标题时在原页补一个二级标题，在同一次编辑中写好实际规则，或明确让助手在已有标题下填写规则后再同步。原先有同名标题就沿用它。添加图片或地址时同样先准备“任务资料”。保留原链接、正文和截止日期，避免重建任务。

## 连接器能力对照

按要使用的功能检查连接器。只在对话里做计划，无需连接 Notion。

| 用途 | 连接器需要提供什么 | 缺少时的影响 |
| --- | --- | --- |
| 查询与复盘 | 读取任务库、分页查询并打开原页 | 只能汇总已提供或已读到的任务 |
| 登记或修改任务 | 读取字段和模板，按模板创建页面，更新属性与正文，再读回 | 只能整理草案。关联项目还需能访问目标项目库 |
| 同步单条 Apple 提醒 | 每轮重新取得[完整页面](#接入-apple-前再确认两件事)，包括 `id`、`page_last_edited_at` 和带数据源、属性及正文的 `text` | 只有分享链接、普通 REST 响应或截断的 Markdown 时无法同步 |
| 有限双向回写 | 取得当前[数据源结构](../tools/notion-apple-bridge/reconciliation.py)，提供匹配的 `collection://<UUID>` 和 `schema`，并能更新页面属性 | 保持单向，不能由 Apple 修改 Notion |
| [批量同步](macos.md#批量同步) | 支持 `query_data_sources` 的 SQL 模式，返回完整的 `results`、`data_source_ids` 和 `has_more` | 可按页面逐条同步。批量发现新任务还需能查询 `createdTime` |
| 同步图片 | 能读取任务资料中的图片引用，并能提供对应的本地原件 | 缺失原件时该任务会暂停同步，见[图片输入](../skills/notion-apple-reminders/references/workflow.md#图片输入) |

## 连接 Notion

让实际执行任务的助手能访问这个工作区。如果已有可用的 Notion 连接器，在助手里选中它并核对所用账号即可。只有需要自行配置 Codex CLI 时才做下列步骤。

1. 按[安装说明](install.md#2-选择一个入口)准备 Codex CLI。在用户目录的 `~/.codex/config.toml` 中加入下方配置，保留其他内容。已有 `[mcp_servers.notion]` 时核对地址，不重复添加同名配置段。
2. 在终端运行登录命令，在打开的授权页面选择对应账号和工作区，完成后重新打开项目会话。可对照 [Notion 官方 Codex 接入指南](https://developers.notion.com/guides/mcp/get-started-with-mcp)。

```toml
[mcp_servers.notion]
url = "https://mcp.notion.com/mcp"
```

```sh
codex mcp login notion
```

确认连接器能读取数据库、识别模板、按模板创建页面并更新正文。使用项目关系时还需能读取目标项目。凭据由连接器管理，无需公开数据库或把令牌写进仓库。只查询时使用读取权限即可。

## 连接并绑定数据源

先取两个值，分别用来定位数据库和核对其中的任务数据源。

| 配置项 | 获取方式 |
| --- | --- |
| `tasks.database_url` | 打开 `Tasks` 原始数据库页面，从“分享”中复制页面链接。不要使用某条任务的链接 |
| `tasks.source_ds` | 通过连接器读取该数据库，找到对应任务数据源的 UUID。如果显示为 `collection://<UUID>`，只填写后面的 UUID，保留连字符。不要填数据库 ID、视图 ID 或任务页面 ID |

也可以在 Notion 桌面端或网页版的设置中开启[开发者模式](https://www.notion.com/help/turn-on-developer-mode-to-use-developer-tools-in-notion)，右键数据库，从开发者菜单复制数据源 ID。一个数据库可以包含[多个数据源](https://developers.notion.com/reference/database)，请核对选中的数据源是否包含上面的任务字段。

在项目根目录复制[空白配置](../examples/notion.example.json)。命令不会覆盖已有文件。

```sh
umask 077
mkdir -p .local-runtime
cp -n examples/notion.example.json .local-runtime/notion.json
```

编辑 `.local-runtime/notion.json`。下面是一组**虚构值**，供后面的 Mac 示例沿用。链接使用保留的示例域名，实际请替换为自己从 Notion 复制的原始链接和对应数据源 UUID。没有项目库时保留两个空字符串。

```json
{
  "tasks": {
    "database_url": "https://example.invalid/Tasks",
    "source_ds": "00000000-0000-0000-0000-000000000001"
  },
  "projects": {
    "database_url": "",
    "source_ds": ""
  }
}
```

需要关联项目时，按相同方法填写 `projects.database_url` 和 `projects.source_ds`。Mac 桥接另外读取 `profile.json`，其中的 `source_ds` 要和这里的 `tasks.source_ds` 一致。

## 记录第一条任务

先发一条只读请求，确认助手找对了库。

```text
个人任务管家，请只读核对本项目配置的 Notion Tasks。
检查 Task name、Status、Due、Completed At 的类型和状态选项，
以及 New task 模板中的“完成标准”和“备注”。告诉我缺什么，不创建或修改记录。
```

如果连接器无法预览模板正文，先在 Notion 中打开模板核对标题。如果找不到模板或无法应用它，先检查模板名称、所在数据库和连接器权限。准备好后，发送[快速开始](../README.md#快速开始)的第一条请求。打开返回的原页面，核对标题、状态、截止时间和完成标准。需要同步 Apple 时，保留这条任务的页面 UUID 和链接。

如果页面已创建但模板内容还没出现，等待后重新读取同一页面，避免重复创建。更多细节见[任务字段与生命周期](../skills/notion-work-intake/references/task-contract.md)和[连接器操作](../skills/notion-work-intake/references/tool-workflow.md)。

### 接入 Apple 前再确认两件事

- **取得原任务 ID。** 打开刚创建的任务页，通过连接器取该页面的 `id`，也可在 Notion 开发者模式中复制页面 ID。示例任务 UUID 是 `00000000-0000-0000-0000-000000000002`，区别于上面以 `1` 结尾的库内数据源 UUID。若从链接提取，取页面路径末尾的 32 位十六进制 ID，忽略查询参数和片段，和连接器返回的页面 ID 核对。按 `8-4-4-4-12` 分组，加上连字符并使用小写。
- **检查连接器返回格式。** 能记录 Notion 任务不一定能接入 Apple。让助手重新读取原页面，按[页面解析代码](../tools/notion-apple-bridge/bridge.py)核对 `id`、`page_last_edited_at` 和未截断的 `text`。后者须包含对应的 `<parent-data-source>`、`<properties>` 和完整的 `<content>` 或受支持的空页标记。普通 REST 响应、纯 Markdown 和单个链接都无法直接交给同步脚本。格式不兼容时保留原任务，先使用 Notion 功能。

接下来可用这条处于 `Not Started` 或 `In Progress` 的任务[配置 Mac 桥接](macos.md)。
