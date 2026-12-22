# Project Contract

Read this file completely before creating or updating a Project. This file exclusively owns Project fields, template selection, body mapping, and Project-specific validation.

## Project semantics

For a request already routed to Project by `SKILL.md`, treat a long-term goal, vision, direction, complexity, or multiple steps as Project context rather than independent authorization to create other record types.

## Fields

Use the business concepts `Project name`, `Status`, `Dates`, `People`, and page body only through compatible runtime properties. Never create or substitute a similar field when a concept is absent.

Preserve the chosen template's default Status on creation when valid. Populate Dates and People only from explicit, reliably parsed input. If the user requires a particular person and the target is not unique, stop before writing with `Needs Input`; otherwise omit unresolved optional values.

## Select the template

Honor an explicitly requested allowed template after confirming it exists.

Use `Research / Governance Project Template` only when the user explicitly needs the Project to maintain at least one of:

- Constraints
- Major Unknowns
- Independent Research records
- Independent Decision records
- Governance, audit, or review lifecycle

Use `Basic Project Template` for every other Project. Complexity, duration, and workload do not select the governance template. A user-requested template that is absent requires `Needs Input`; an absent default template causes the tool-defined `Failed` result.

## Map Basic Project body

Preserve the template and update only existing destinations with user-supplied content:

| User information | Destination |
|---|---|
| Project goal | Project Brief → Goal |
| Scope | Project Brief → In Scope |
| Exclusions | Project Brief → Out of Scope |
| Success criteria | Project Brief → Success Criteria |
| Current focus | Current State → Current Focus |
| Main blocker | Current State → Main Blocker |
| Main document | Key Links → Main Document |
| Repository | Key Links → Repository |
| Deliverable | Key Links → Deliverable |

## Map Research / Governance body

Preserve the template and update only existing destinations with user-supplied content:

| User information | Destination |
|---|---|
| Project goal | Project Brief → Goal |
| Why now | Project Brief → Why Now |
| Scope | Project Brief → In Scope |
| Exclusions | Project Brief → Out of Scope |
| Success criteria | Project Brief → Success Criteria |
| Time, cost, technical, security, data, or dependency constraint | Project Brief → Constraints |
| Major unknown | Project Brief → Major Unknowns |
| Current focus | Current State → Current Focus |
| Main blocker | Current State → Main Blocker |
| Main document | Key Links → Main Document |
| Working files or repository | Key Links → Working Files / Repository |
| Deliverable | Key Links → Deliverable |
| External dependency | Key Links → External Dependencies |

Embedded Tasks, Research, and Decisions are views only. Their presence never authorizes record creation.

## Validation

Before reporting Project success, re-read and confirm:

1. Membership in the canonical Project database and correct identity/name.
2. The selected template, its expected structure, and default Status.
3. Every claimed Status, Dates, People, and body destination.
4. The confirmed Notion URL.

Do not claim an omitted, incompatible, or unverified value.
