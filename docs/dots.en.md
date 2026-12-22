# Use Personal Task Steward with Dots

[简体中文](dots.md) · **English** · [Home](../README.en.md)

Run the workflow on the device that holds your [local project](install.en.md). Planning needs file access. Saving tasks requires the [Notion connector](notion.en.md) on that device. For Apple Reminders, select the [Mac running the bridge](macos.en.md).

## Connect the device

1. Open the ChatGPT desktop app on the computer you want to use. Open your Dot’s profile, go to **Computers → Your computer → Allow access**, and review the scope before confirming. Labels may vary. See [OpenAI’s Dot guide](https://help.openai.com/en/articles/20001530-getting-started-with-your-dot).
2. Note the connected device’s display name. Keep it online with the desktop app open. If local access is missing, check that you’re on the intended computer and your workspace permits it.
3. From the [project root](install.en.md#1-open-the-project), run `pwd` in Terminal. Copy the absolute path of the folder containing `AGENTS.md`.

## Copy the instructions

Append both paragraphs to your Dot’s existing instructions. Replace `<device>` with the display name, such as `Mac mini`, and `<project root>` with the absolute path. Remove the angle brackets and save.

```text
When I explicitly ask to manage personal tasks, use Personal Task Steward in <project root> on <device> by default. This includes recording, finding, editing, completing, scheduling reminders, planning my day, breaking work down, reordering tasks, following up, and reviewing progress. Follow the project workflow directly. Do not create a parallel task or reminder system.

Read AGENTS.md and agent/personal-task-steward/INSTRUCTIONS.md in that directory. Respect the current request and workspace permissions. Keep planning changes in chat. Check the destination and scope before writing, and report the actual Notion and Apple results separately. If the device is unavailable or a write has an unknown outcome, explain what remains uncertain and preserve the original records. Do not recreate them through another entry point.
```

The [original Chinese template](../dots/INSTRUCTIONS.md) is also available. Keep tokens, database URLs, list IDs, and allowlists in the connector or private configuration. Keep your customized instructions out of version control.

## Confirm the execution location

> Draft a task to submit the registration form by Friday. Don’t save it. Tell me which instructions file you actually read.

Check the device and the path to `agent/personal-task-steward/INSTRUCTIONS.md`. A plausible draft alone doesn’t prove the connection works. While offline, draft from chat and check the original records after reconnecting. For writes, use the [quick start](../README.en.md#quick-start) or [set a preference for this chat](install.en.md#shorter-everyday-requests).
