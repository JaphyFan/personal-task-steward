# Set up Apple Reminders on a Mac

[简体中文](macos.md) · **English** · [Home](../README.en.md)

[Connect Notion](notion.en.md) · [First sync](sync.en.md) · [Troubleshooting](troubleshooting.en.md)

For a new installation, first [create an active Notion task](notion.en.md#record-your-first-task). In Reminders, choose a writable list. A dedicated list without sensitive entries is a good starting point. If you already use the bridge, [back up the registry](troubleshooting.en.md#backup-and-migration) before upgrading.

## How the components work together

| Component | Role |
| --- | --- |
| [EventKit bridge app](../tools/notion-apple-bridge/eventkit.swift) | Creates, updates, and reads reminders in the selected account and list. Handles title, notes, due date, alarms, priority, completion, and native URL. Returns the Apple reminder ID |
| [Reusable shortcut](../tools/notion-apple-bridge/build_shortcuts.py) | Checks the visible URL on that same item, fills it in when needed, manages tags and [images](../skills/notion-apple-reminders/references/workflow.md#图片输入), and reads parent and child relationships |
| [Python workflow](../skills/notion-apple-reminders/scripts/run.py) | Compares both sides, calls EventKit and Shortcuts, and records pairings and receipts in SQLite to reuse the same item when rescheduling |

Full sync requires both EventKit and the shortcut, even without tags or pictures. After syncing, you can [see scheduled reminders in Apple Calendar](sync.en.md#apple-calendar).

## Prerequisites

Work on the Mac that will run sync. The Python code uses the standard library, including `sqlite3`, `zoneinfo`, and `fcntl`. Leave `NOTION_APPLE_GUI_TRANSPORT` unset for the local command-line workflow.

Open Terminal at the [project root](install.en.md#1-open-the-project). If Swift or the macOS SDK is missing, install [Apple’s command line tools](https://developer.apple.com/documentation/xcode/installing-the-command-line-tools) and wait for installation to finish.

```sh
xcode-select --install
```

Use Python 3.12 in both Terminal and the assistant. If needed, install [python@3.12](https://formulae.brew.sh/formula/python%403.12) with Homebrew or choose a 3.12 installer from [Python.org](https://www.python.org/downloads/macos/).

```sh
brew install python@3.12
```

The first command below should show `Python 3.12.x`. Check that the remaining tools resolve. The scripts use `/usr/bin/swiftc`, `/usr/bin/codesign`, and `/usr/bin/shortcuts`.

```sh
python3.12 --version
command -v python3.12
xcrun --find swiftc
xcrun --show-sdk-path
command -v codesign
command -v shortcuts
```

## Create local configuration files

Use one Terminal session. In a new session, return to the project root and set `runtime=.local-runtime/notion-apple-bridge` again. The `-n` flag preserves existing files.

```sh
umask 077
runtime=.local-runtime/notion-apple-bridge
mkdir -p "$runtime"
cp -n examples/profile.example.json "$runtime/profile.json"
cp -n examples/eventkit-allowlist.example.json "$runtime/eventkit-allowlist.json"
cp -n examples/shortcuts.example.json "$runtime/shortcuts.json"
```

Use `open "$runtime"` to open the folder in Finder. Edit JSON in a plain-text editor. Keep straight double quotes and the original file extensions.

## Configure EventKit

macOS provides EventKit. The [build script](../tools/notion-apple-bridge/build.py) compiles the Swift source into `$runtime/NotionAppleBridge.app` and signs it locally with an ad hoc signature. Building does not request access or change reminders.

```sh
python3.12 -B tools/notion-apple-bridge/build.py
printf '%s\n' '{"provider":"eventkit","action":"status"}' |
  python3.12 -B tools/notion-apple-bridge/bridge.py native --input -
```

**Permission.** The `status` action only checks permission. The bridge accepts `authorization` value `3`. If access is missing, review [full Reminders access](https://developer.apple.com/documentation/eventkit/accessing-the-event-store) with the device owner. If approved, run the following and respond to the system prompt.

```sh
printf '%s\n' '{"provider":"eventkit","action":"authorize"}' |
  python3.12 -B tools/notion-apple-bridge/bridge.py native --input -
```

**List selection.** Inspect accounts and lists. In `lists`, select an entry where `writable` is `true`. Save its `account_id` and its `id`, which becomes `list_id`.

```sh
printf '%s\n' '{"provider":"eventkit","action":"inspect"}' |
  python3.12 -B tools/notion-apple-bridge/bridge.py native --input -
```

Check that the assistant can read the selected list under the same Mac user. If Terminal works but the assistant cannot access it, ask the assistant to check only `status` and its execution environment before rebuilding or resetting permissions.

## Bind the original task

The allowlist restricts the accounts, lists, and pages the bridge can access. Replace every fictional identifier below. The [Notion example](notion.en.md#bind-the-data-source) uses a data source ending in `0001` and a registration task ending in `0002`.

### profile.json

Edit `$runtime/profile.json` using the [profile template](../examples/profile.example.json). Copy the two Apple IDs from the same list. Use hyphenated task page UUIDs in `source_ids`. Match `source_ds` to `tasks.source_ds` in `.local-runtime/notion.json`.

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

For unlinked tasks, keep `project_id` null. Otherwise use the project **page** UUID and a separate registry per project. The task may have at most one project and it must match the profile. Match title and status names to the database. Keep `Done` and `preserve`.

### Time zone settings

The default `"timezone": "system"` stores the word `system`. Each sync reads the current time zone of the Mac running the bridge. For a fixed list and batch review time zone, enter an [IANA name](https://docs.python.org/3.12/library/zoneinfo.html) such as `America/New_York` before initialization.

- **Date-only tasks** keep the calendar date. Without a separate rule, the alert defaults to 9 AM in the registry’s time zone.
- **Timed tasks** keep the instant specified by the UTC offset. The local clock display may change. Alerts at the deadline or a number of minutes before it use that instant.
- **Day-based alerts** use the [task rule](notion.en.md#add-a-reminder-to-one-task). `时区：system` follows the Mac. `时区：Asia/Shanghai` keeps Shanghai time for that alert. An absolute `指定时间` rule uses its own UTC offset.

For example, an all-day task has an alert at 8 PM the previous evening. Move the Mac from Shanghai to Tokyo time and sync before either alert time. The system rule moves to 8 PM Tokyo time. A fixed Shanghai rule corresponds to 9 PM Tokyo time. Changing system settings alone does not trigger sync.

**Exceptions**

- Ordinary sync recalculates future alerts. Elapsed alerts are not replayed, and recognized snoozes are preserved. Recurring tasks retain the current occurrence generated by Apple.
- Limited writeback pauses for an edited timed deadline if Apple supplies no zone or a different zone name from the resolved registry zone. Compare both dates, times, and zones before choosing the intended instant.
- For skipped or repeated local times during daylight saving changes, [specify an exact time and UTC offset](troubleshooting.en.md#common-issues). Changing zones between planning and dispatch may require a new plan.

Existing explicit zones remain in effect. After updating Swift, [rebuild the app](#configure-eventkit). See [upgrade and backup guidance](troubleshooting.en.md#backup-and-migration).

### eventkit-allowlist.json

Edit the [allowlist](../examples/eventkit-allowlist.example.json) in `$runtime/eventkit-allowlist.json`. Put each list ID in `list_ids` and use it as a key in `managed_sources`. Each value is an **array of URLs**. Remove hyphens from the task UUID, lowercase it, and append it to `https://app.notion.com/p/`. Share links containing titles or query parameters will be rejected.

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

Registries in one installation share the allowlist and shortcut settings. Preserve existing approved mappings. Each allowed list requires at least one task URL.

## Install the shortcut

The [generator](../tools/notion-apple-bridge/build_shortcuts.py) creates a reusable template with no task data. Record the SHA-256 of the **unsigned** file you actually generated.

```sh
python3.12 -B tools/notion-apple-bridge/build_shortcuts.py --output "$runtime/fields.shortcut"
shasum -a 256 "$runtime/fields.shortcut"
```

1. **Review and sign.** Inspect the actions. If signing is required, check `shortcuts help sign`. [Apple’s signing process](https://support.apple.com/guide/shortcuts-mac/apd455c82f02/mac) sends a copy to Apple for validation. The people-who-know-me mode includes contact information. Use this example only if you accept those conditions. Keep the signed file private.

   ```sh
   shortcuts sign --mode people-who-know-me \
     --input "$runtime/fields.shortcut" --output "$runtime/fields-signed.shortcut"
   ```

2. **Import.** [Import the file](https://support.apple.com/guide/shortcuts-mac/apd02bffbaac/mac) in Shortcuts on the Mac. Use `fields-signed.shortcut` if signed, otherwise `fields.shortcut`. Review the permission prompts on first use.
3. **Bind.** Run `shortcuts list --show-identifiers`. Find the imported shortcut and edit [shortcuts.json](../examples/shortcuts.example.json) under `$runtime`. Use its UUID for `shortcut_id` and the 64 lowercase hexadecimal characters from the unsigned template’s checksum for `template_sha256`. Omit spaces and the filename. The name alone cannot identify the shortcut. Recheck after importing or editing. The checksum alone cannot establish whether installed actions changed.

Replace both placeholders in this example.

```json
{
  "shortcut_id": "00000000-0000-0000-0000-000000000003",
  "template_sha256": "0000000000000000000000000000000000000000000000000000000000000000"
}
```

## Initialize the registry

Initialization copies `profile.json` into SQLite. Editing JSON later will not update an existing registry. Confirm the source, project, page, account, list, and direction first. Choose `notion_only` for one-way sync. Select `limited` before initialization only for authorized [limited writeback](sync.en.md#sync-direction).

Run this once for a **new registry**. Keep the printed configuration private.

```sh
python3.12 -B tools/notion-apple-bridge/bridge.py --db "$runtime/demo.sqlite" init --input "$runtime/profile.json"
```

For new and existing registries, check local status without contacting either service.

```sh
python3.12 -B skills/notion-apple-reminders/scripts/run.py sync-status --db "$runtime/demo.sqlite"
```

A new registry normally returns `LOCAL_IDLE` and an empty `tasks` array. The first page is registered but has no Apple item yet. Skip `enroll` for that page. Local status does not verify shortcut execution. Return to the assistant for the [first sync](sync.en.md#first-sync).

## Batch sync

For individual pages, skip this step. For batches, copy [daily-sync.example.json](../examples/daily-sync.example.json) to `.local-runtime/notion-apple-bridge/daily-sync.json`. List registry filenames from that directory in `registries`, for example `["demo.sqlite"]`. Use letters, digits, underscores, or hyphens followed by `.sqlite`. Exclude test databases, absolute paths, and symbolic links.

With `new_since` null, `daily-plan` covers registered tasks only. For authorized incremental discovery, set an ISO timestamp with a time zone as the starting point and pass `include_new: true` for that request. Batch setup creates no scheduled job. Ordinary sync does not delete reminders. See [maintenance](../tools/notion-apple-bridge/OPERATIONS.md) for separately authorized trash cleanup.

Batch queries require the connector’s `query_data_sources` SQL mode and SQLite with `json_extract` support.
