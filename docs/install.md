# 安装与首次使用

**简体中文** · [English](install.en.md) · [返回首页](../README.md) · [Dots](dots.md) · [Notion](notion.md) · [Mac 提醒](macos.md)

先决定需要哪些功能。每一行只列这一步新增的准备工作。

| 目标 | 需要准备 | 完成标志 |
| --- | --- | --- |
| 对话规划、跟进和复盘 | 本项目和可读项目文件的 AI 助手 | 助手能读到管家指令，给出任务草案 |
| 在 Notion 记录和完成任务 | [Notion 连接器、Tasks 数据库和模板](notion.md) | 能打开助手返回的原任务链接 |
| 同步到 Apple 提醒事项 | 上述 Notion 接入，加一台能执行本地脚本的 Mac、Python 3.12、Swift、EventKit 和快捷指令 | [首次同步](sync.md)返回 `SYNCED` |
| 从 Dot 发起请求 | [连接实际执行设备](dots.md)，在该设备上准备所需功能 | Dot 能在指定项目里读取运行指令 |

Apple 桥接默认在每次同步时读取执行同步的 Mac 的[系统时区](macos.md#时区设置)。从手机发起请求时，也以这台 Mac 为准。

## 1. 打开项目

下载源码 ZIP 并解压，或使用已有的仓库副本。建议放在有写入权限、位置稳定的文件夹。解压后找到**同时包含** [AGENTS.md](../AGENTS.md)、`agent/`、`skills/`、`examples/` 和 `tools/` 的目录。后面的命令都从这里执行。入口脚本根据目录结构查找桥接源码，请保留整个项目。

在 Mac 上按 Command + 空格，输入“终端”并打开。输入 `cd `，在后面留一个空格，把项目文件夹拖进终端再回车。运行下列命令查看所在目录和文件。

```sh
pwd
ls
```

后面会用到隐藏目录 `.local-runtime/`。在访达中打开项目，按 Command + Shift + 句号可显示隐藏文件。在终端也可从项目根目录用 `open .local-runtime` 打开已经创建的目录。只编辑本地副本，保留 `examples/` 下的空白模板。

## 2. 选择一个入口

- **Codex 桌面端**　按 [Codex 快速开始](https://developers.openai.com/codex/quickstart/)安装并登录，打开上一步的项目文件夹，新建会话。
- **Codex CLI**　如果 Mac 已安装 Homebrew，可用下面的命令安装并在项目根目录启动，首次使用按提示登录。其他方式见 [Codex 安装说明](https://github.com/openai/codex#readme)。
- **其他助手**　让它先读本项目的 [AGENTS.md](../AGENTS.md) 和[运行指令](../agent/personal-task-steward/INSTRUCTIONS.md)。要录入任务还需能操作 Notion。要同步 Apple 还需能在执行设备上运行脚本并读取完整的连接器响应。

```sh
brew install --cask codex
codex
```

无需先注册自定义角色。支持角色配置的宿主可选用 [TOML 示例](../config/personal-task-steward.toml.example)，在私有副本中替换两处 `<仓库根目录>` 后按宿主说明加载。使用 Dot 时另见 [Dots 设置](dots.md)。

## 3. 先试一条草案

> 个人任务管家，帮我整理一条任务草案。下周五下午 6 点前交报名表，前一天晚上 8 点提醒。先别保存。

助手应区分周五的截止和周四的提醒，当前只给草案。若没有读到入口，明确让助手读取 `agent/personal-task-steward/INSTRUCTIONS.md`。想正式记录时，下一步是[接入 Notion](notion.md)。

### 让日常请求更短

如果在同一会话里经常使用固定的保存位置，可以先说一次自己的选择。下面是一种例子，两端都配置好后再使用。

> 这次对话里，我说“记一下”就记到 Notion。明确说“提醒我”时，把提醒安排保存到那条任务，再同步到 Apple 提醒事项。只做计划时不用保存。

此约定用于确定当次请求的目标。换会话后可重新说明，或直接在请求里说出保存位置。安装、连接设备和接受计划本身都不会自动建立任务或开启后台同步。
