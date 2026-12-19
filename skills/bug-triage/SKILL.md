---
name: bug-triage
description: "Turn a human bug report, screenshot, or recording into a concise issue with supporting evidence and a duplicate check."
disable-model-invocation: true
---

<!-- Modified by the agent-harness maintainers from the upstream Apache-2.0 work; see LICENSE. -->

Preserve the reporter’s wording, attribution, observed result and uncertainty. Read attached evidence first. Ask only for facts that materially affect diagnosis or triage, such as the affected route or configuration. A report is useful even when the behavior happens intermittently.

Search the current project's tracker for the distinctive symptom or exact error. On GitHub resolve the repo from the project's remote and search open and closed issues and related PRs. Read likely matches before suggesting a duplicate. Record where you searched and any coverage limit. A previously closed issue can describe a regression.

Draft a symptom-based title and short body using the reporter's observations. In a separate evidence block provide each diagnostic's source, environment, result and limits. Mark hypotheses explicitly. Preserve an existing issue's attribution and add new evidence separately. Submit or comment only when the user's task includes that action.
