# Installation and first use

[简体中文](install.md) · **English** · [Home](../README.en.md)

Start with the features you need. Each row lists the additional setup for that feature.

| Goal | What you need | How to tell it’s ready |
| --- | --- | --- |
| Plan, follow up, or review | This project and an AI assistant with local file access | The assistant reads the project instructions and drafts a task |
| Save tasks in Notion | A [connector, Tasks database, and template](notion.en.md) | You can open the task link returned by the assistant |
| Sync with Apple Reminders | Notion setup plus a Mac with Python 3.12, Swift, EventKit, and Shortcuts | The [first sync](sync.en.md) returns `SYNCED` |
| Ask a Dot | [Connect the device](dots.en.md) where you set up the features you need | The Dot reads the instructions from that project |

Even if you start a request on your phone, the [default time zone](macos.en.md#time-zone-settings) comes from the Mac running the sync.

## 1. Open the project

Extract the source ZIP or use a local checkout. Choose a stable, writable location. The project root contains [AGENTS.md](../AGENTS.md), `agent/`, `skills/`, `examples/`, and `tools/`. Keep the directory structure intact so the scripts can locate the bridge. Run all commands from this root.

On a Mac, press Command–Space and open Terminal. Type `cd ` with a trailing space, drag the project folder into Terminal, then press Return. Check the location and files.

```sh
pwd
ls
```

Later steps create a hidden `.local-runtime/` directory. In Finder, press Command–Shift–Period to reveal it, or run `open .local-runtime` from the root once it exists. Edit only the local copies. Keep the templates under `examples/` blank.

## 2. Choose an assistant

- **Codex desktop** — Follow the [quickstart](https://developers.openai.com/codex/quickstart/), sign in, open the project folder, and start a conversation.
- **Codex CLI** — If you use Homebrew, run the following commands and sign in when prompted. See [other installation options](https://github.com/openai/codex#readme).
- **Other assistants** — Ask the assistant to read [AGENTS.md](../AGENTS.md) and the [operating instructions](../agent/personal-task-steward/INSTRUCTIONS.md). Saving tasks requires Notion access. Apple sync also requires running local scripts and reading full connector responses.

```sh
brew install --cask codex
codex
```

Custom agent registration is optional. If your host supports it, copy the [TOML example](../config/personal-task-steward.toml.example) privately, replace both occurrences of `<仓库根目录>` with the project’s absolute path, and load it using your host’s instructions. For a Dot, see [Dots setup](dots.en.md).

## 3. Draft a task

> Personal Task Steward, draft a task to submit the registration form by 6 PM next Friday. Remind me at 8 PM the night before. Don’t save anything yet. Reply in English.

The draft should distinguish Thursday’s alert from Friday’s deadline. If the assistant misses the workflow, ask it to read `agent/personal-task-steward/INSTRUCTIONS.md`. To save the task, [connect Notion](notion.en.md).

### Shorter everyday requests

Once both services are ready, you can specify your preferences once per conversation.

> In this chat, save tasks to Notion when I say “make a note.” When I ask for a reminder, save the rule on that task and sync it to Apple Reminders. Keep planning drafts in chat.

Repeat the preference in a new chat or name the destination in each request. Connecting services and accepting a plan do not create tasks or start background sync.
