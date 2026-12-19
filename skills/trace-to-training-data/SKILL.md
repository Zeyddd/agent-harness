---
name: trace-to-training-data
description: "Convert reviewed model traces into curated training examples while preserving provenance, grading and held-out evaluation data."
disable-model-invocation: true
---

# Trace to training data

Bridge an existing graded run to a training dataset. Use [evals-start](../evals-start/SKILL.md), whose references cover writing a code-check evaluator and validating a judge, when the task needs a grader or verdict validation. Conversion consumes the available validated traces. Generating new rollouts or starting a training job requires its own scope.

## Input and output

Each trace carries a `task_id`, `trace_id`, `run_id`, the ordered `messages` including the response, a validated `verdict`, and grader or human-review provenance that identifies the authority and points to the recorded decision. Use reward only if finite, comparable within the intended group and meaningful for the selection. A validated passing verdict or reviewed correction is sufficient evidence without a reward.

- **SFT.** Export a trainer-compatible `{"messages": [...]}` row for each selected accepted example. Filter to accepted traces before doing any optional ranking. An all-failing batch yields no ordinary SFT examples. A corrected response can enter after a recorded review validates the actual correction. Retain the original verdict and the correction's review provenance.
- **DPO.** Export a `{"prompt": ..., "chosen": ..., "rejected": ...}` row. Pair distinct outcomes for the same task with the same ordered prompt and context. Require evidenced preference, such as a validated pass versus fail whose outcomes differ. Skip ties, unmatched prompts and inadequate candidates. Limit pairs only with a documented quality, coverage or resource reason.
- **Provenance.** For each row, keep the original task, run and trace IDs, source split, decision or review evidence, and conversion version. Use a protected sidecar linked by a fingerprint of the exported row when the trainer schema does not admit metadata. Record the dataset split, input sources, deduplication and review rules in the dataset card.

Confirm the trainer's format, including roles, chat templates and whether it accepts multi-turn or tool-bearing messages. The [conversion recipes](references/conversion-recipes.md) demonstrate the basic text case.

## Conversion order

1. Validate source identities, decision evidence and schema. Resolve incomplete grades with the existing evaluator or reviewer.
2. Exclude all protected holdout task IDs and canonical prompt overlaps before stripping IDs. Treat candidate trace data as sensitive and keep it in the authorized scope.
3. Select eligible SFT examples or DPO pairs. Optional ranking, reward bands or sampling fractions require comparable evidence and a stated objective. Preserve coverage when a ranking would skew the data.
4. Check every selected row and its sidecar for secrets and private data. Redact only if the resulting trace or pair preserves the label and intended training signal. Require a passing check on the redacted data or drop the row. Keep summary counts without raw rejected payloads.
5. Deduplicate against the existing training dataset and within the new batch. Recheck holdout overlap after nontrivial transformations. Export approved data in the trainer's format with the separately protected provenance.
