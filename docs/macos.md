# 在 Mac 上配置 Apple 提醒事项

**简体中文** · [English](macos.en.md) · [返回首页](../README.md) · [绑定 Notion](notion.md) · [首次同步](sync.md) · [排查与恢复](troubleshooting.md)

先在 [Notion](notion.md#记录第一条任务) 创建一条普通的活动任务，在 Mac 的“提醒事项”中准备一份自己能写入的清单。首次建议用专用清单，不含敏感内容。以下步骤适用于**新安装**。正在使用的桥接请先[备份并核对原登记库](troubleshooting.md#备份与换机)。

[准备环境](#准备环境) · [EventKit](#配置-eventkit) · [填写配置](#绑定原任务) · [快捷指令](#安装快捷指令) · [初始化](#初始化登记库)

完整同步需要 **EventKit 和一条通用快捷指令**。两者配合处理同一条 Apple 事项。

| 组件 | 负责什么 | 在报名任务中做什么 |
| --- | --- | --- |
| [EventKit 桥接应用](../tools/notion-apple-bridge/eventkit.swift) | 在指定账户和清单中创建、更新、读回事项。处理标题、备注、截止、提醒时间、优先级、完成状态和原生 URL | 保存周五截止和周四提醒，返回 Apple 事项 ID |
| [快捷指令](../tools/notion-apple-bridge/build_shortcuts.py) | 核对提醒事项界面可见的 URL，按需补写链接、标签和[图片](../skills/notion-apple-reminders/references/workflow.md#图片输入)，读取父子关系 | 确认同一事项的可见链接指向原报名页。即使没有标签和图片也会核对 |
| [Python 同步脚本](../skills/notion-apple-reminders/scripts/run.py) | 比较两端内容，依次调用上述组件，在 SQLite 中保存配对与回执 | 以后改期时沿用原 Apple 事项，避免重复创建 |

同步后还可以在 [Apple 日历中查看和完成有日期的提醒事项](sync.md#同步到-apple-日历)。

## 准备环境

请在实际运行同步的 Mac 上配置。Python 代码只依赖标准库，需有 `sqlite3`、`zoneinfo` 和 `fcntl`。单条同步使用本机命令行，保持 `NOTION_APPLE_GUI_TRANSPORT` 未设置。

从[项目根目录](install.md#1-打开项目)打开终端。若缺少 Swift 和 macOS SDK，使用 [Apple 命令行工具](https://developer.apple.com/documentation/xcode/installing-the-command-line-tools)安装程序，等它安装完成再继续。已装好工具链可跳过。

```sh
xcode-select --install
```

下面统一使用 Python 3.12。如果已安装 Homebrew，可用 [python@3.12](https://formulae.brew.sh/formula/python%403.12) 安装。已有 Python 3.12 可跳过安装。没有 Homebrew 时也可从 [Python 官网](https://www.python.org/downloads/macos/)选择提供 macOS 安装包的 3.12 版本。

```sh
brew install python@3.12
```

在终端确认解释器和工具可用。第一行应显示 `Python 3.12.x`。请让终端和日常助手都使用 `python3.12`。构建脚本使用系统的 `/usr/bin/swiftc` 和 `/usr/bin/codesign`，快捷指令由 `/usr/bin/shortcuts` 运行。

```sh
python3.12 --version
command -v python3.12
xcrun --find swiftc
xcrun --show-sdk-path
command -v codesign
command -v shortcuts
```

## 创建本地配置

以下命令在同一个终端会话中执行。换终端后先返回项目根目录，重新执行 `runtime=.local-runtime/notion-apple-bridge`。`cp -n` 保留已有文件。运行 `open "$runtime"` 可以在访达中打开目录，编辑时使用纯文本编辑器，保留 JSON 的英文双引号和文件后缀。

```sh
umask 077
runtime=.local-runtime/notion-apple-bridge
mkdir -p "$runtime"
cp -n examples/profile.example.json "$runtime/profile.json"
cp -n examples/eventkit-allowlist.example.json "$runtime/eventkit-allowlist.json"
cp -n examples/shortcuts.example.json "$runtime/shortcuts.json"
```

## 配置 EventKit

EventKit 由 macOS 提供。运行[构建脚本](../tools/notion-apple-bridge/build.py)，将 Swift 源码编译为 `$runtime/NotionAppleBridge.app` 并在本机临时签名。构建本身不会申请权限或修改提醒事项。

```sh
python3.12 -B tools/notion-apple-bridge/build.py
printf '%s\n' '{"provider":"eventkit","action":"status"}' |
  python3.12 -B tools/notion-apple-bridge/bridge.py native --input -
```

**授权。** `status` 只查询权限。当前桥接接受 `authorization` 为 `3` 的状态。若尚未授权，先由设备所有者确认是否授予[提醒事项完整访问权限](https://developer.apple.com/documentation/eventkit/accessing-the-event-store)。同意后执行以下命令并处理系统提示。已授权可跳过。

```sh
printf '%s\n' '{"provider":"eventkit","action":"authorize"}' |
  python3.12 -B tools/notion-apple-bridge/bridge.py native --input -
```

**选择清单。** 读取账户和清单，在 `lists` 中选取 `writable` 为 `true` 的专用清单。记录该项的 `account_id` 和 `id`，其中 `id` 就是下文的 `list_id`。

```sh
printf '%s\n' '{"provider":"eventkit","action":"inspect"}' |
  python3.12 -B tools/notion-apple-bridge/bridge.py native --input -
```

在终端查询成功后，还要确认**实际执行同步的助手**在同一台 Mac、同一用户环境下能读取目标清单。如果终端可用而助手报告权限不足，先让它只查询 `status` 并核对执行环境。不要反复重建应用或重置系统权限。

## 绑定原任务

系统授权后，桥接通过白名单限制可操作的账户、清单和页面。所有示例都使用虚构数据。沿用 [Notion 配置](notion.md#连接并绑定数据源)中的数据源 `…0001` 和报名任务 `…0002`，替换为自己的完整值。

### profile.json

在 `$runtime/profile.json` 中填写[登记配置](../examples/profile.example.json)。`account_id` 取自清单的 `account_id`，`list_id` 取同一条清单的 `id`。`source_ids` 中放带连字符的任务 UUID，`source_ds` 必须和 `.local-runtime/notion.json` 中的 `tasks.source_ds` 一致。

```json
{
  "provider": "eventkit",
  "managed_only": true,
  "source_ds": "00000000-0000-0000-0000-000000000001",
  "source_ids": ["00000000-0000-0000-0000-000000000002"],
  "project_id": null,
  "account_id": "EXAMPLE-ACCOUNT",
  "list_id": "EXAMPLE-LIST",
  "timezone": "system",
  "title_property": "Task name",
  "active_statuses": ["Not Started", "In Progress"],
  "done_status": "Done",
  "archived_status": "Archived",
  "completion_timestamp_policy": "preserve",
  "sync_mode": "notion_only"
}
```

没有项目的任务使用 `"project_id": null`。有关联项目时，填该项目**页面**的 UUID，并为每个项目使用独立登记库。桥接只允许任务关联零个或一个项目，且必须与当前配置一致。标题和状态名称要与实际字段匹配，保留 `Done` 和 `preserve`。

### 时区设置

保留 `"timezone": "system"` 即可。登记库保存 `system`，每次同步重新读取运行桥接的 Mac 的时区。要固定清单的日期计算和批量复查日期，可以在初始化前填 [IANA 时区名称](https://docs.python.org/3.12/library/zoneinfo.html)，例如 `Asia/Shanghai` 或 `America/New_York`。

- **全天任务**保留原日历日期。没有单独提醒安排时，按登记库时区在当天 09:00 提醒。
- **定时任务**保留带 UTC 偏移的截止时刻。换时区后，当地显示的钟点可能改变。按截止时间或提前若干分钟的提醒跟随这个时刻。
- **按天提前的提醒**使用[任务正文里的时区](notion.md#创建-new-task-模板)。`时区：system` 会重新计算当地钟点，`时区：Asia/Shanghai` 始终按上海时间计算。任务里写明的时区只控制该提醒，`指定时间` 使用其自带的 UTC 偏移。

例如，全天任务设为前一天 20:00 提醒。Mac 从上海切换到东京后，在原提醒到点前再次同步这条任务，`system` 会改为东京时间 20:00。固定上海时区的提醒仍定在上海时间 20:00，对应东京时间 21:00。只改系统设置不会触发后台同步。

**切换时区时的例外**

- 普通任务只重算尚未到点的提醒。已经过去的提醒不会补发，已识别的 Apple 稍后提醒会保留。周期任务沿用 Apple 已生成的当前期日期和提醒。
- 有限双向同步时，Apple 修改的定时截止若没有时区，或其时区名称与登记库本次解析出的时区不一致，桥接会暂停日期回写。先核对两端的日期、钟点和时区，再决定以哪个时间为准。
- 当地钟点在夏令时切换时不存在或出现两次，请[明确指定时间和 UTC 偏移](troubleshooting.md#常见问题)。计划后、派发前切换时区可能需要重新规划。

旧版登记库和既有任务里写明的 `Asia/Shanghai` 仍然有效。更新源码后需要[重新构建 EventKit 应用](#配置-eventkit)，已有登记库请先看[升级和备份说明](troubleshooting.md#备份与换机)。

### eventkit-allowlist.json

在 `$runtime/eventkit-allowlist.json` 中填写[白名单](../examples/eventkit-allowlist.example.json)。同一个清单 ID 要在 `list_ids` 和 `managed_sources` 的键中各出现一次。**值是 URL 数组**。从任务 UUID 去掉连字符、转成小写，拼到 `https://app.notion.com/p/` 后面。直接粘贴带页面标题或查询参数的分享链接会被拒绝。

```json
{
  "account_id": "EXAMPLE-ACCOUNT",
  "list_ids": ["EXAMPLE-LIST"],
  "managed_sources": {
    "EXAMPLE-LIST": [
      "https://app.notion.com/p/00000000000000000000000000000002"
    ]
  },
  "create_names": []
}
```

白名单和快捷指令配置由同一安装下的登记库共用。已有配置时保留原来获准的映射，每个清单至少要有一个允许的任务 URL。

## 安装快捷指令

[生成脚本](../tools/notion-apple-bridge/build_shortcuts.py)会创建一份不含任务数据的通用模板。运行下面的命令，记下**未签名模板**的 SHA-256。

```sh
python3.12 -B tools/notion-apple-bridge/build_shortcuts.py --output "$runtime/fields.shortcut"
shasum -a 256 "$runtime/fields.shortcut"
```

1. **检查与签名。** 核对模板动作。如果本机要求签名，先看 `shortcuts help sign`。按 [Apple 的签名说明](https://support.apple.com/zh-cn/guide/shortcuts-mac/apd455c82f02/mac)，签名会把副本发给 Apple 验证，“认识我的人”模式还会把联系信息写入文件。确认接受这些条件后，才使用下方签名示例。签名产物留在本机。

   ```sh
   shortcuts sign --mode people-who-know-me \
     --input "$runtime/fields.shortcut" --output "$runtime/fields-signed.shortcut"
   ```

2. **导入。** 用 Mac 的“快捷指令”App [导入文件](https://support.apple.com/zh-cn/guide/shortcuts-mac/apd02bffbaac/mac)。执行过签名就导入 `fields-signed.shortcut`，否则导入 `fields.shortcut`。首次运行时按实际请求确认权限。
3. **绑定。** 运行 `shortcuts list --show-identifiers`，找到刚导入的快捷指令。编辑 `$runtime/shortcuts.json`（[模板](../examples/shortcuts.example.json)），把实际 UUID 填入 `shortcut_id`，把 `shasum` 输出的 64 位十六进制摘要填入 `template_sha256`。桥接按 UUID 调用，名称相同不能替代。重新导入或修改动作后请重新核对，摘要无法证明已安装的动作没有变动。

`$runtime/shortcuts.json` 的填写示例如下。把示例 UUID 和全零摘要都替换掉。摘要只填 `shasum` 输出左侧的 64 个小写十六进制字符，不含空格或文件名。

```json
{
  "shortcut_id": "00000000-0000-0000-0000-000000000003",
  "template_sha256": "0000000000000000000000000000000000000000000000000000000000000000"
}
```

## 初始化登记库

初始化会把 `profile.json` 的内容写入 SQLite，后续编辑 JSON 不会更新既有登记库。先核对数据源、项目、页面、账户、清单和方向。示例使用单向 `notion_only`。需要[有限双向](sync.md#同步方向)时，先核对授权并在初始化前选择 `limited`。

仅对**新的登记库**运行一次。此命令会显示配置，请勿公开终端输出。

```sh
python3.12 -B tools/notion-apple-bridge/bridge.py --db "$runtime/demo.sqlite" init --input "$runtime/profile.json"
```

新库和已有库都可用下列命令只读查看本地状态。

```sh
python3.12 -B skills/notion-apple-reminders/scripts/run.py sync-status --db "$runtime/demo.sqlite"
```

新库通常显示 `LOCAL_IDLE` 并且 `tasks` 为空。首条页面已登记，尚未创建 Apple 事项。此时无需再运行 `enroll`。初始化和状态查询都不会验证快捷指令能否实际执行。现在回到助手进行[第一次同步](sync.md#第一次同步)。

## 批量同步

只处理指定页面时不需要批量配置。确需批量操作时，将 [daily-sync.example.json](../examples/daily-sync.example.json) 复制到 `.local-runtime/notion-apple-bridge/daily-sync.json`。在 `registries` 中逐个填写该目录中的登记库文件名，例如 `["demo.sqlite"]`。文件名只使用字母、数字、下划线、短横线和 `.sqlite` 后缀。不要加入测试库、绝对路径或符号链接。

默认 `new_since` 为 null，`daily-plan` 只纳入登记范围。若要增量发现新任务，先明确起点，填入含时区的 ISO 时间，并在该次已授权的请求中传 `include_new: true`。批量配置不创建任何调度。普通同步不含删除。回收站清理需要单独确认范围，见[维护说明](../tools/notion-apple-bridge/OPERATIONS.md)。

批量查询依赖连接器的 `query_data_sources` SQL 模式和支持 `json_extract` 的 SQLite。普通单条任务无需开启批量功能。
