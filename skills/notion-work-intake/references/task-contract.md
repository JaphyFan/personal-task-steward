# Task Contract

Read this file completely before creating or updating a Task. This file exclusively owns Task field semantics, lifecycle, relations, body mapping, and Task-specific validation.

## Contents

- Task semantics and title
- Due and optional properties
- Lifecycle
- Relations
- Page body
- Validation

## Task semantics and title

For a request already routed to Task by `SKILL.md`, treat complexity, duration, multiple steps, Project membership, or research/decision content as Task context only; these traits do not authorize creation of another record type.

Derive a concise, actionable Task Name that preserves the core action and primary object. A one-time deadline may be moved to Due; an execution window or event time may be moved to the existing 备注 section. Preserve recurrence, frequency, and time-window wording when it is part of task meaning. Preserve the title verbatim when requested.

Examples:

- `明天 9 点更新公众号数据` → Task Name `更新公众号数据`; Due stays empty; 备注 preserves tomorrow at 09:00 as the execution time.
- `明天 9 点前提交数据` → Task Name `提交数据`; Due contains tomorrow at 09:00 as the deadline.
- `每日更新公众号数据` → Task Name retains `每日` because recurrence is semantic and Due cannot represent it alone.

## Due and optional properties

### Due

- Due means a deadline. Parse only user-provided deadlines with reliable request-time context and timezone; execution windows, appointments/events, and reminders retain their separate meaning in `备注` or the existing reminder arrangement.
- Store a date when only a deadline date is supplied; store a datetime when a specific deadline time is supplied. Never invent 09:00 or 23:59 for a date-only deadline.
- Set an end only for an explicitly expressed Due date range; do not derive an end from a single date.
- Leave Due empty when no deadline is given or parsing is unreliable; preserve the original time wording in `备注`. If an update such as “改到明天” could change execution, deadline or reminder, clarify only that ambiguity before the dependent mutation.
- Do not reclassify or migrate existing dates unless the user explicitly requests that change.
- Never discard recurrence merely because Due cannot encode it.

### Optional properties

Populate `Priority`, `Execution Mode`, `Assign`, and `TickTick Link` only from explicit, reliably parsed user input and only when the runtime property is writable and compatible. Do not infer them. Failure to resolve these non-critical values does not block Task creation; preserve necessary original information in `备注` when useful.

If the user explicitly requires a particular assignee and it cannot be uniquely resolved, stop before writing with the tool-defined `Needs Input` result.

## Lifecycle

Preserve the `New task` template's default Status on creation when it is a valid runtime option.

When the user explicitly marks a Task complete:

1. Resolve the actual completed Status option from runtime schema.
2. Set Status and `Completed At` to the currently confirmed timestamp in the smallest atomic mutation supported.
3. Verify both after writing.

When the user explicitly restores a Task to incomplete:

1. Resolve the requested/appropriate non-completed runtime Status without guessing among ambiguous options.
2. Set Status and clear `Completed At` together when possible.
3. Verify both after writing.

Never complete a Task because Due has passed. Write `Outcome` only for an actual result explicitly supplied by the user. Write `Validation Result` only when the user explicitly supplies it or the current operation actually performs and confirms that validation.

## Relations

Resolve relation targets only through the mechanics in Tool Workflow and against each runtime relation's actual target data source.

### Project

Write only the Task's `Project` relation; never write the Project's reverse `Tasks` relation.

Accept Project context only from:

1. A Project explicitly named or linked in the current request.
2. The unique Notion Project most recently created or read successfully in this conversation.
3. An unambiguous reference such as “这个项目” or “刚创建的项目.”

Never infer Project from the Git repository, working-directory name, historical background, long-term memory, or a broad business topic.

| Situation | Task behavior |
|---|---|
| User requires a Project relation but the target is not unique | Stop before writing with `Needs Input` |
| User does not request a relation and no explicit Project exists | Create an unlinked Task |
| Exactly one explicit Notion Project exists in current context | Relate it |
| Context may refer to several Projects and relation is optional | Create an unlinked Task |
| Task exists but relation write fails | Preserve Task and return `Partial Success` |

### Sprint

Relate only a user-specified Sprint or exactly one explicit Sprint in current context. Never derive Sprint from Due, choose “Current Sprint” by default, create a Sprint, or write `Is Current Sprint`.

### Research

Research relation is an optional Task capability, never a trigger. Relate only when the user explicitly requests an existing Research and the target is unique. A title containing “research/研究” does not imply a relation. Never create/update Research or substitute another Research database for the runtime relation target.

### Parent Task and Subtasks

For explicitly requested independently tracked subtasks, reuse the canonical Tasks database after its dedicated hierarchy configuration has been verified. Fetch the actual same-database self-relation Schema; write only the child's `Parent Task` relation and verify the reverse `Subtasks` relation. Do not create a second task database, infer a parent from adjacent titles, create self-relation Schema during ordinary intake, or convert prose/checklist steps into separate records without the user's task scope. Each child has its own page and URL. Reuse an explicitly established Project, and never inherit a Due unless requested. If the exact parent or required Schema is unavailable, preserve successful records and report the missing relation rather than claiming a hierarchy.

## Page body

Expect the `New task` template to contain existing sections `完成标准` and `备注`. Preserve the template and update only the relevant existing section:

| User-supplied content | Destination |
|---|---|
| Acceptance criteria, Definition of Done, completion conditions | 完成标准 |
| Background, scope, subtasks, constraints, links, instructions, execution/event times, unresolved original time wording | 备注 |

Do not create duplicate headings or replace the whole page. Write only user-supplied content or suggestions the user has explicitly accepted for saving. When invoked through the established Notion-to-Apple intake, `notion-apple-reminders` owns the authorized reminder choice and its existing 提醒安排 section; this does not authorize other AI-generated body content, new fields or schemas.

## Validation

Before reporting Task success, re-read and confirm:

1. Membership in the canonical Task database, correct identity, and confirmed Notion URL.
2. The title and other properties written in this operation, including lifecycle pairs when applicable.
3. On creation, the `New task` template and required body sections. On body updates, the edited sections and mapped content.
4. Every relation written in this operation, including the reverse readback required by the subtask contract.

Do not claim optional values that were omitted, incompatible, or unverified.
