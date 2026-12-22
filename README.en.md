# Personal Task Steward

[简体中文](README.md) · **English**

Capture tasks, plan your day, and follow up in plain language. You can plan entirely in chat, save tasks to Notion, or sync them to Apple Reminders on a Mac.

## Features

| Feature | What you can do | What you need |
| --- | --- | --- |
| Daily planning | Break work into steps, fit tasks into available time, and adjust priorities when plans change | A list of tasks and your available time |
| Follow-ups and reviews | Identify what you’re waiting for, decide when to follow up, and summarize progress and blockers | Notes in chat or a connected task database |
| Notion tasks and projects | Create, find, edit, complete, reopen, and link tasks to projects | A [Tasks database and template](docs/notion.en.md), optionally a Projects database |
| Apple Reminders | Set alerts at or before a deadline, recalculate them after rescheduling, and sync links, tags, and images to project-specific lists | The [macOS bridge and shortcut](docs/macos.en.md) |
| Apple Calendar | View, edit, and complete synced reminders with dates in Calendar without creating duplicate events | [Show Scheduled Reminders](docs/sync.en.md#apple-calendar) |
| Batch sync and limited writeback | Sync selected tasks. With permission, send changes to titles, single dates, priorities, existing tags, and completion of ordinary one-off tasks back to Notion | Optional [batch settings](docs/macos.en.md#batch-sync) and [writeback settings](docs/sync.en.md#sync-direction) |
| Dots | Use the same assistant and task database from a Dot | [Connect your device and copy the instructions](docs/dots.en.md) |

## Quick start

[Open the project](docs/install.en.md) in an AI assistant that can read local files. For planning alone, you can start with just the conversation. You don’t need a Mac or a Notion account.

To save your first task, [connect Notion](docs/notion.en.md), then try this request.

> Add a task in Notion to submit the event registration form by 6 PM next Friday. It’s done when I get a confirmation.

Use the returned task link to [set up the Mac bridge](docs/macos.en.md). In the same conversation, add an alert to that task.

> Remind me in Apple Reminders at 8 PM the night before.

The alert is set for Thursday at 8 PM. The deadline stays Friday at 6 PM. Once both services are configured, you can do both in one request.

> Add the monthly report to Notion, due next Wednesday at 5 PM. Remind me in Apple Reminders at 2 PM that day.

The assistant asks for clarification when the destination is unclear. Sync runs on request, with no background schedule by default. Local reminder times follow the Mac’s system time zone at each sync unless you specify a time zone.

## Guides

The setup guides are available in English. Keep the exact field names and Chinese headings in the [Notion template](docs/notion.en.md#create-the-new-task-template) so the bridge can read your tasks.

| Goal | Guide |
| --- | --- |
| Install and choose an assistant | [Installation](docs/install.en.md) · [Example conversations in Chinese](examples/conversations.md) |
| Use a Dot | [Device access and instructions](docs/dots.en.md) |
| Build your task database | [Notion fields, templates, and connector](docs/notion.en.md) |
| Set up Apple Reminders | [EventKit, Shortcuts, and the local registry](docs/macos.en.md) |
| Sync, reschedule, or enable writeback | [Sync workflow and status messages](docs/sync.en.md) |
| Resolve errors or move to another Mac | [Troubleshooting and recovery](docs/troubleshooting.en.md) |

[Assistant instructions](agent/personal-task-steward/INSTRUCTIONS.md) · [Notion intake](skills/notion-work-intake/SKILL.md) · [Reminder workflow](skills/notion-apple-reminders/SKILL.md) · [Bridge source](tools/notion-apple-bridge/README.md) · [MIT License](LICENSE)
