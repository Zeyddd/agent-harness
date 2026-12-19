---
name: egm-review
description: "Run an independent fresh-context review of consequential design documents with EGM reviewer personas, standards and staged review protocols. For code or an implementation milestone use ecc-milestone-review."
disable-model-invocation: true
---

<!-- Modified by the agent-harness maintainers from the upstream Apache-2.0 work; see LICENSE. -->

Use this when review quality depends on whether an independent reader can understand a design without the authors' conversation. Identify the design document and the review question. For ordinary patches use the project's usual review.

From this skill’s installed directory run `python3 unpack.py` (Windows: `py -3 unpack.py`). The command returns an absolute temporary plugin path. Use that path for all bundled files. Read its `docs/codex.md` (or your provider’s corresponding integration), `skills/egm-review/SKILL.md`, then the specified `agents/` persona and `resources/document_standards/` files for each stage. Use the current provider's supported fresh-context delegation. Start with empty conversation history and a read-only remit. Give reviewers the design, chosen standards and relevant evidence, withholding the author's conversation and conclusions.

Wait for actual reviewer results. An unavailable fresh context or failed reviewer makes that stage incomplete. Retain evidence, disagreements and scope limits in the review. The user’s requested output, review scope, provider rules and decision authority apply throughout. Only apply changes when authorized. Remove the extracted temporary directory after all reviewers finish.
