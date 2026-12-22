# Troubleshooting and recovery

[简体中文](troubleshooting.md) · **English** · [Home](../README.en.md)

[Notion](notion.en.md) · [Mac setup](macos.en.md) · [Sync status](sync.en.md#sync-status)

If the Notion page or Apple reminder exists, keep it. A timed-out operation may already have saved changes. Avoid creating a duplicate, clearing the registry, or trying another shortcut.

## Check local status first

Run these read-only commands from the project root. Replace `demo.sqlite` with the actual registry filename. Set `runtime` again in each new Terminal session.

```sh
runtime=.local-runtime/notion-apple-bridge
python3.12 -B skills/notion-apple-reminders/scripts/run.py inspect --db "$runtime/demo.sqlite"
python3.12 -B skills/notion-apple-reminders/scripts/run.py sync-status --db "$runtime/demo.sqlite"
```

- `inspect` returns the effective `config`, the number of `pairs`, and `pending` operations. `READY` means there is no pending local operation.
- `sync-status` lists tasks and outstanding work. A new registry normally shows `LOCAL_IDLE` and an empty `tasks` list. Neither command contacts Notion or Apple.
- For pending work, keep the task link, operation ID, phase, and error. Have the assistant [fetch the page again and continue](sync.en.md). Verify `sent` or `unknown` outcomes without replaying the write. If still uncertain, preserve the records and follow the [maintenance guide](../tools/notion-apple-bridge/OPERATIONS.md).

## Common issues

| Symptom | What to check |
| --- | --- |
| Project, script, or registry missing | Use `pwd` and look for `AGENTS.md` and `tools/`. Check filenames and the hidden `.local-runtime/` directory. For a Dot, check the [device and path](dots.en.md) |
| Tasks or template missing | Check workspace, database permissions, `source_ds`, and the exact name `New task`. If the template is still loading, reopen the existing page later |
| Incomplete page or properties | Check the [connector response](notion.en.md#before-connecting-apple), field capitalization, types, status options, and empty or duplicate `提醒安排` headings |
| Project and list disagree | Use `"project_id": null` for an unlinked task, otherwise supply one project page UUID. The connector can return an array or a JSON-encoded array. Resolve multiple projects, invalid IDs, and mismatched bindings first |
| EventKit denied or list missing | Run [status and inspect](macos.en.md#configure-eventkit) from the actual execution environment. Terminal and the assistant may have different permissions. Check System Settings → Privacy & Security → Reminders, the account, writable list, and exact allowlisted URL |
| Shortcut missing, rejected, or failing to import | Check signing and import, then run `shortcuts list --show-identifiers`. Verify the installed UUID, permissions, and the checksum of the unsigned template after reimporting |
| Apple item exists but link, tags, or images remain unconfirmed | EventKit may already have saved it. Check the original operation and whether the shortcut finds exactly one item and independently reads its visible URL. Preserve ambiguous matches |
| Times differ across devices | Compare the Mac’s Date & Time settings, registry `timezone`, task rule, and UTC offset on the deadline. See [time zones](macos.en.md#time-zone-settings) |
| Unknown zone, skipped time, or repeated time | Check the Mac’s time zone and the data referenced by `/etc/localtime`. For a daylight saving transition, use an explicit alert such as `提醒1：指定时间 2030-11-03T01:30:00-04:00`. Choose the intended offset |
| Time zone changed after planning | Inspect the operation ID. For an undispatched `prepared` action, confirm cancellation of the old plan before replanning. For dispatched actions, verify the original outcome only |
| Reminder missing in Calendar | Confirm it has a date, then enable [Scheduled Reminders](sync.en.md#apple-calendar) and check the due date rather than the early alert date |
| `SYNCED` but no phone notification | Check Apple account and list sync, alert time, phone notification settings, and Focus. Local readback cannot confirm delivery |

## Correct registry settings

`init` copies `profile.json` into SQLite. Use the settings reported by `inspect`. Editing JSON leaves existing registries unchanged. Reinitializing the same database with a different profile triggers `registry scope is immutable`.

If the initial setup was wrong and you have never synced, first confirm zero pairs, empty pending operations, and no corresponding Apple item. [Initialize a new registry](macos.en.md#initialize-the-registry) with the corrected settings and a new filename. Use only the correct registry going forward, including in batch settings.

Keep a registry with any pairing or write history. Use `enroll` for new tasks. Before changing destinations, see [moving or stopping sync](../tools/notion-apple-bridge/OPERATIONS.md#更换目标与停止运行). A fixed time zone remains fixed after upgrading. To make a particular task’s local alert follow the Mac, ask to change its rule to `时区：system` and sync it. Registry date settings stay unchanged.

## Backup and migration

1. Resolve pending operations where possible. Keep receipts for unknown outcomes and avoid replaying them on the new Mac. Stop active syncs before copying. Back up the full private `.local-runtime/` folder, including Notion settings, SQLite and companion files, allowlists, shortcut bindings, image caches, and batch progress.
2. Preserve the project structure and restore the private configuration and registry files. Avoid using the same pairings simultaneously on two Macs. Reconnect Notion and confirm workspace, data source, and page access.
3. After moving or updating Swift, [rebuild the bridge](macos.en.md#configure-eventkit), check permissions and list IDs, and [verify the shortcut](macos.en.md#install-the-shortcut) and time zone. Update the Dot’s device name and project path.
4. Run the read-only commands above. Resolve identity or permission differences first. Matching names alone cannot restore pairings. After confirming the original task and pending state, sync one known task.

**Images.** Move `media-assets/` together with its SQLite registry and keep them in the same parent directory. New cache paths are relative to the registry directory. For legacy absolute paths, the bridge looks for the same filename in the current local cache and verifies its SHA-512 digest. It does not access the old machine’s path or rewrite receipts. Restore the original bytes if a file is missing or the digest differs. Use the same or a newer bridge version because older versions cannot resolve the new relative paths.

Before sharing a bug report, remove task text, real URLs, usernames, paths, and page and list IDs from output and screenshots. Keep the runtime folder, credentials, backups, and signed shortcuts private.
