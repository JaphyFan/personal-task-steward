# Build a Notion task database from scratch

[简体中文](notion.md) · **English** · [Home](../README.en.md)

Create a `Tasks` database, configure its fields and page template, then connect the assistant. If you already have a database, start by [checking its properties](#task-properties). You can use Notion without a Mac.

## Create the Tasks database

1. In a new Notion page, type `/database` and choose a new table database. Name it `Tasks`. If prompted, create a new data source. Each row opens as a task page.
2. Rename the first column `Task name` and keep its Title type. Use the `+` at the right of the table to add the other properties.
3. Open the original database as a full page. You’ll need its link later. A linked view may show only a subset of your tasks.

See Notion’s guides to [databases](https://www.notion.com/help/create-a-database) and [properties](https://www.notion.com/help/database-properties).

## Task properties

Start with these four columns. Match the names and capitalization in the [task workflow](../skills/notion-work-intake/SKILL.md) and [bridge profile](../examples/profile.example.json). The last column illustrates one task. Leave example values out of the template.

| Property | Type | Purpose | Example |
| --- | --- | --- | --- |
| `Task name` | Title | One title per task | Submit the event registration form |
| `Status` | Status | Default to `Not Started` | `Not Started` |
| `Due` | Date | Deadline only. Include a time only when specified. Leave blank without a deadline | Next Friday at 6 PM |
| `Completed At` | Date | Use an editable date. The assistant records direct completion in Notion here and clears it when reopening | Initially blank |

Open **Status → Edit property** and configure these options. The group labels may be localized. The option names must match exactly.

| Group | Options |
| --- | --- |
| To-do | `Not Started` |
| In progress | `In Progress` |
| Complete | `Done` and `Archived` as separate options |

When completion comes from Apple, the bridge only changes `Status` to `Done` and preserves `Completed At`. For a precise completion timestamp in reviews, ask the assistant to complete the task directly in Notion.

### Optional properties

| Property | Type | Setup |
| --- | --- | --- |
| `Priority` | Select | Add `High`, `Medium`, and `Low`. Leave blank when unspecified |
| `Tags` | Multi-select | Create the options you use. Apple tags cannot include spaces or `#`. Writeback accepts existing options only |
| `Project` | Relation | Link to `Projects` and limit the relation to one page for unambiguous list selection |
| `Outcome` | Text | Record actual results, such as “Confirmation received.” Put the criteria for success in the page body |

For projects, create a separate `Projects` database with a `Project name` title and `Status` status. Optionally add `Dates` (Date) and `People` (Person). Set up the [relation](https://www.notion.com/help/relations-and-rollups) on the Tasks side. To create projects through the assistant, also add the `Basic Project Template` described in the [project contract](../skills/notion-work-intake/references/project-contract.md).

## Create the New task template

1. In Tasks, open the dropdown beside **New**, select **New template**, and name it `New task`. See [Notion database templates](https://www.notion.com/help/database-templates).
2. Set `Status` to `Not Started`. Leave dates and relations blank so new tasks don’t inherit the same deadline or project.
3. In the page body, create each heading below once as a **Heading 2** block. Use the slash menu or convert each line after pasting. Leave the sections empty initially. Do not paste the whole example as a code block.

**Keep the Chinese headings exactly as shown.** You can write the task details in English.

```markdown
## 完成标准

## 备注

## 提醒安排

## 任务资料
```

| Heading | Meaning and content |
| --- | --- |
| `完成标准` | Completion criteria, such as “Receive a registration confirmation” |
| `备注` | Notes, background, links, steps, or working hours. Preparing materials on Thursday does not change Friday’s deadline |
| `提醒安排` | Reminder rules. Include this heading for Apple reminders and fill it on the individual task |
| `任务资料` | Optional task materials. Enter an address as `地址：Main hall` or insert Notion image blocks |

For Notion alone, the first two headings suffice. Close the editor and check that `New task` appears in the New menu. The assistant selects this template explicitly. You don’t need to enable recurring creation or make it the database default.

### Add a reminder to one task

The second [quick-start request](../README.en.md#quick-start) adds these lines to the original registration task. Keep the rule on that page so other tasks don’t inherit it.

```text
## 提醒安排
类型：自定义
时区：system
提醒1：提前 1 天 20:00
```

This means “custom reminder, one day before the deadline at 8 PM.” If the heading exists, insert only the last three lines. Keep the full-width colon `：` after each label and one field per line. Remove stray example text and empty blocks in the section. The next heading ends the rule.

`system` uses the Mac’s time zone at each sync. To specify a fixed zone, use a line such as `时区：Asia/Shanghai`. See [time zones](macos.en.md#time-zone-settings) and the [rule syntax](../skills/notion-apple-reminders/references/workflow.md#提醒安排与候选工具).

**Fill the reminder section before syncing.** The [parser](../tools/notion-apple-bridge/reminder_plan.py) rejects an empty reminder heading on a task. If the entire section is absent, ordinary tasks default to the exact deadline or 9 AM for date-only deadlines.

### Add Apple support to an existing task

Updating a template leaves existing pages unchanged. Add the reminder heading to the template, then check the original task. Add the missing heading and rule together, or ask the assistant to fill the existing section before syncing. Follow the same approach for task materials. Preserve the original page link, content, and deadline.

## Connector capabilities

| Goal | Required capability | If unavailable |
| --- | --- | --- |
| Search and review | Read the database, paginate results, and open task pages | Reviews cover only accessible or supplied tasks |
| Create and edit | Inspect properties and templates, apply a template, update fields and body, then read back | Draft in chat. Project links also require project access |
| Sync one task | Return a [complete fresh page](#before-connecting-apple) on every call | A link, ordinary REST response, or truncated Markdown cannot drive sync |
| Limited writeback | Read the current [data source schema](../tools/notion-apple-bridge/reconciliation.py) with matching `collection://<UUID>` and `schema`, and edit page properties | Use one-way sync |
| [Batch sync](macos.en.md#batch-sync) | Run `query_data_sources` in SQL mode and return complete `results`, `data_source_ids`, and `has_more`. Discovery of new tasks also queries `createdTime` | Sync individual pages |
| Images | Read image references and provide the matching original files locally | Sync pauses for affected tasks. See [image inputs](../skills/notion-apple-reminders/references/workflow.md#图片输入) |

## Connect Notion

Select the correct workspace and account in your assistant’s Notion connector. If it already works, skip the CLI setup.

For [Codex CLI](install.en.md#2-choose-an-assistant), add this block to `~/.codex/config.toml`, preserving other settings. If the section exists, check its URL instead of adding a duplicate.

```toml
[mcp_servers.notion]
url = "https://mcp.notion.com/mcp"
```

Sign in, choose the account and workspace in the authorization page, then reopen the project session. See [Notion’s MCP guide](https://developers.notion.com/guides/mcp/get-started-with-mcp).

```sh
codex mcp login notion
```

Check that the connector can read the database and template, create pages from that template, and update content. Read-only access suffices for queries. Keep credentials in the connector and the database private.

## Bind the data source

| Setting | Where to find it |
| --- | --- |
| `tasks.database_url` | Copy the link from Share on the original Tasks database page |
| `tasks.source_ds` | Fetch the database and find the task data source UUID. For `collection://<UUID>`, copy only the UUID with hyphens. Database, view, and task page IDs are different |

Alternatively, enable [developer mode](https://www.notion.com/help/turn-on-developer-mode-to-use-developer-tools-in-notion) in Notion on desktop or web and use the database’s developer menu to copy the data source ID. If the database has [multiple data sources](https://developers.notion.com/reference/database), select the one with your task fields.

From the project root, copy the [blank example](../examples/notion.example.json). This preserves any existing configuration.

```sh
umask 077
mkdir -p .local-runtime
cp -n examples/notion.example.json .local-runtime/notion.json
```

Edit `.local-runtime/notion.json`. Replace the fictional URL and UUID below with your own. Keep both project strings empty if you don’t use a project database.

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

For projects, fill in `projects.database_url` and `projects.source_ds` the same way. The Mac bridge’s `profile.json` must use the same `source_ds` as `tasks.source_ds`.

## Record your first task

Start with a read-only request.

> Check the configured Notion Tasks database. Verify the types of Task name, Status, Due, and Completed At, the status options, and the 完成标准 and 备注 headings in New task. Tell me what’s missing without changing anything.

If the connector cannot preview the template, inspect it in Notion. If it cannot apply the template, check the name, database, and permissions. Then send the first [quick-start request](../README.en.md#quick-start). Open the returned link and check the title, status, deadline, and completion criteria. If the template is still loading, wait and reopen the same page to avoid duplicates.

See the [task lifecycle](../skills/notion-work-intake/references/task-contract.md) and [connector workflow](../skills/notion-work-intake/references/tool-workflow.md).

### Before connecting Apple

- **Get the task page ID.** Fetch the page’s `id` or copy it in developer mode. The example page ID is `00000000-0000-0000-0000-000000000002`. The data source ends in `1`. If using the page URL, take the final 32 hexadecimal characters of the path, ignore the query and fragment, format in lowercase groups of `8-4-4-4-12`, and compare with the returned ID.
- **Check the page format.** The [bridge](../tools/notion-apple-bridge/bridge.py) expects `id`, `page_last_edited_at`, and untruncated `text` containing the matching `<parent-data-source>`, `<properties>`, and full `<content>` or a supported blank-page marker. If the format differs, keep the original task and use Notion on its own.

Use the active task in `Not Started` or `In Progress` to [configure your Mac](macos.en.md).
