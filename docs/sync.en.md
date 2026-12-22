# Sync Notion with Apple Reminders and view tasks in Calendar

[简体中文](sync.md) · **English** · [Home](../README.en.md)

[Connect Notion](notion.en.md) · [Install the bridge](macos.en.md) · [Troubleshooting](troubleshooting.en.md)

## First sync

After [initializing the registry](macos.en.md#initialize-the-registry), the first task has a Notion page and a local registration. Include the original page link with your request. If you use multiple lists or registries, specify which one.

> Add an Apple reminder to this registration task for 8 PM the night before the deadline. Save the reminder rule on this task.

The assistant adds the [rule](notion.en.md#add-a-reminder-to-one-task) to the original Notion page and syncs that page to the configured list. Saving a rule you requested does not grant permission for Apple edits to change Notion.

**Check the result.** Look for `SYNCED` and a report for both services. In the [quick-start example](../README.en.md#quick-start), the list should contain one item due Friday at 6 PM with a Thursday 8 PM alert and a link to the original page. Check phone delivery separately on the device.

If only one side succeeded or you see `BLOCKED`, keep the link and operation record. [Resume the original operation](troubleshooting.en.md) to avoid creating a duplicate.

## Apple Calendar

After syncing a task with a due date, open Calendar on the Mac. Choose **View → Show Calendar List** if the sidebar is hidden, then select **Scheduled Reminders**. Date-only items appear in the all-day area. Timed items appear at their scheduled time. The registration task appears on Friday at 6 PM, even though its alert fires on Thursday.

Calendar and Reminders show the same reminder. You can edit or complete it in either app. The bridge creates no separate calendar event or time block. For eligible edits to reach Notion, enable [limited writeback](#sync-direction) and request another sync. Updated iCloud reminders support this integration. Other accounts may offer fewer features. See [Apple’s Calendar guide](https://support.apple.com/guide/reminders/remn2ff3b312/mac).

## After a time zone change

> Sync this registration task to Apple Reminders again.

[Time zone settings](macos.en.md#time-zone-settings) determine which local alerts move. Only selected tasks are processed. Completed ordinary tasks retain their history. Verify previously dispatched operations with unknown outcomes before continuing.

## Everyday requests

- **New task** — “Add the monthly report to Notion, due next Wednesday at 5 PM. Remind me in Apple Reminders at 2 PM that day.” The assistant creates the page, then uses `enroll` to add the authorized page and URL to the registry and allowlist. Do not repeat `init`.
- **Reschedule** — “Move registration to Saturday at 6 PM, keep the previous evening’s reminder, and sync to Apple.” The original pairing stays in place. A Notion-only change requires a new sync request.
- **Check status** — `sync-status` reads the local registry. [observe](../agent/personal-task-steward/TOOLS.md) reads selected Apple core fields. Neither performs a full sync.
- **Batch or delete** — [Batch sync](macos.en.md#batch-sync) requires an explicit scope. Ordinary sync leaves Apple items in place. For copies of trashed pages, see [deletion scope](../tools/notion-apple-bridge/OPERATIONS.md#删除范围).

## Sync status

| State | Meaning | Next step |
| --- | --- | --- |
| `READY` | `inspect` found no pending operations | Check the effective profile and pair count |
| `LOCAL_IDLE` | `sync-status` found no pending operations locally | Start the first sync or fetch current data. Remote state is unknown |
| `PENDING` | Local work remains unresolved | Use the original page and operation ID |
| `ENROLLED` | Registration and allowlist checked | Fetch the page again and sync |
| `PLANNED` | The next action is recorded | Fetch again and continue with the same sync command |
| `READBACK_REQUIRED` | An action was dispatched | Fetch again and verify the original action without resending |
| `NOTION_WRITE_REQUIRED` | The connector must apply a specific change | Only within authorized writeback scope, execute once and fetch again |
| `SYNCED` | Core fields, visible URL, and media verified with no remaining difference | Finished for this task |
| `SKIPPED` | An unpaired completed or archived task was skipped | Request historical import separately if needed |
| `NOT_SAVED` | The adapter confirmed that it saved nothing | Address the rejection before continuing |
| `BLOCKED` | Missing evidence, conflicting changes, or an execution problem | Preserve successful work and investigate |

For `APPLE_UI_REQUIRED`, `NATIVE_OBSERVATION_REQUIRED`, or hierarchy differences, see [native features](../skills/notion-apple-reminders/references/native-features.md). Some actions require permission to use the Mac desktop and accessibility information.

## Sync direction

- **One-way** — `notion_only` and older profiles without a mode block Apple-to-Notion changes, including completion. Keep `--no-notion-writeback` to enforce that restriction for a single call even on a bidirectional profile. Keep `--require-creation-receipt` so a new item can be paired only with its original receipt.
- **Limited writeback** — Only remove `--no-notion-writeback` when the profile is `limited` and the user authorized the changes. Include the current full database schema. Eligible changes include the title, a single date, priority, existing tags, and completion of ordinary one-off tasks. Preserve both sides on conflict. Execute a `NOTION_WRITE_REQUIRED` request once, then fetch again.

Use `inspect` to see the effective mode. One-way sync pauses when changes require writeback. Previously dispatched requests can still be verified. Unissued plans remain subject to the current profile. Direct requests to edit Notion follow the [Notion workflow](notion.en.md#connector-capabilities).

## How sync works

```mermaid
flowchart TD
    N["Notion Tasks"] <-->|"Read or authorized write"| A["Assistant and Notion connector"]
    A -->|"Full page"| B["run.py sync"]
    B -.->|"Authorized writeback request"| A
    B <-->|"Pairings and receipts"| L[("Local SQLite")]
    B <--> E["EventKit bridge"]
    B <--> S["Shortcut"]
    E <-->|"Core fields and native URL"| R["Apple reminder"]
    S <-->|"Visible URL, tags, and images"| R
    R <-->|"Same scheduled reminder"| C["Apple Calendar"]
```

1. The [assistant](../skills/notion-work-intake/SKILL.md) saves the task or rule and fetches the full page. The [parser](../tools/notion-apple-bridge/bridge.py) needs `id`, `text`, and `page_last_edited_at`, including source, properties, and content in the text.
2. The [sync entry point](../tools/notion-apple-bridge/sync_entry.py) checks scope and pending actions. Reuse existing IDs. For later new tasks, [enroll](../tools/notion-apple-bridge/OPERATIONS.md#单条新任务登记) first. Cache original images with `cache-assets` before sync.
3. The [workflow](../tools/notion-apple-bridge/workflow.py) reads current values. EventKit creates an item or changes only the necessary fields. The shortcut filters by title, notes, completion, and applicable deadline, checks uniqueness, list, and prior URL, then handles the visible URL before tags and images. Ambiguous matches stop the operation.
4. Each call advances at most one phase. After `PLANNED` or `READBACK_REQUIRED`, fetch the page again and continue. Only `SYNCED` confirms the selected fields and media. Check phone display and delivery separately.

### Command-line input

The following one-way command can **write to Apple Reminders**. Run from the project root. It waits for JSON on standard input until end-of-file. It does not fetch Notion pages on its own.

```sh
python3.12 -B skills/notion-apple-reminders/scripts/run.py sync \
  --db .local-runtime/notion-apple-bridge/demo.sqlite --input - \
  --no-notion-writeback --require-creation-receipt
```

Provide one JSON object per call. See the [input contract](../skills/notion-apple-reminders/references/workflow.md#固定入口).

| Command | Required input |
| --- | --- |
| One-way `sync` | `page` containing the freshly fetched full connector page |
| Limited `sync` | `page` and a fresh full data source `schema` |
| `enroll` | `page` and `new_task: true` for the newly authorized task |

Use a new fetch every time. A URL, hand-built object, cached response, or another task cannot substitute for the selected page.

## Preview a local reminder rule

Run this command from the project root to read a [fictional task](../examples/propose.json). It needs no registry and makes no remote writes.

```sh
python3.12 -B skills/notion-apple-reminders/scripts/run.py propose --input examples/propose.json
```

The default zone is `system`. For a fixed zone, add `"timezone": "Asia/Shanghai"` alongside `source` in the input object. A `CANDIDATE` is an optional suggestion. It does not schedule an alert.
