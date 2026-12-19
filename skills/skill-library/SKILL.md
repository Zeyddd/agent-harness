---
name: skill-library
description: Find relevant installed guidance by task intent, project stack and actual host capabilities without loading the full collection.
disable-model-invocation: true
---

# Find the relevant guide

## Inputs

Use the current task, detected project stack, selected-skills.json and the adapter's configured catalogue location. Read host availability separately from the shared selection. An installed instruction package and a working runtime are different facts.

## Procedure

1. Extract the required outcome, affected technology and any explicit mode choice. A concrete request such as “debug this FastAPI endpoint” already supplies routing intent; do not turn it into a skill-selection question.
2. The provider lists only the core guides with descriptions; every other installed guide is listed by name or not at all. When no listed guide clearly fits, run `skills list` from the global instructions (or `skills list --category <name>` when the category is obvious), pick the relevant guides by reading their descriptions, then `skills show <id>`; `skills search <words>` is a shortcut when you already know the guide's terms. Read the matching entry before opening its body. If a direct operation is already clear and needs no specialist guidance, perform that operation without a preliminary catalogue ritual.
3. Apply the recorded invocation class. Task-selected specialists follow the task and stack. Deliberate modes require an already requested style, broad assessment, adoption or media outcome.
4. Resolve actual lookup identities. Historical orchestration controller names must not become active aliases.
5. Check the selected entry's required tools, platform and content status. Use available guidance even when an unrelated optional runtime is absent. When execution is unavailable, identify the particular missing prerequisite and use an established suitable route if one exists.
6. Load only the relevant body and referenced detail. For overlapping guides, choose the owner of the current decision: frontend-design authors visual design; web-design-guidelines checks UI code, accessibility included; ecc-milestone-review reviews an implementation; postgres owns PostgreSQL work, including pgvector search (its references/pgvector.md). Additional references should answer a specific unresolved question.

## Output

Continue with the selected guidance. Keep a brief routing reason in the existing task record when the choice affects scope or explains an unavailable capability. Offer competing modes only when the user's intended outcome is genuinely unresolved.

The provider advertises the core guides' descriptions; every other selected package stays installed, invocable by name and findable with the search command. This guide neither installs packages nor changes permissions, models or discovery settings. Those bindings belong to the native adapters.

## Primary references

- [Claude Code skill discovery and invocation](https://code.claude.com/docs/en/skills).
- [Codex skill structure and progressive disclosure](https://learn.chatgpt.com/docs/build-skills).

Use the reference matching the installed runtime when maintaining an adapter; their controls are not interchangeable.
