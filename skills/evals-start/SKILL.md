---
name: evals-start
description: "Entry point for LLM and RAG evaluation work, with references for trace error analysis and review interfaces, eval-pipeline audit, synthetic data, code-check evaluators, LLM-judge prompts and validating a judge. Use when the user asks for help with evals or does not know where to begin; read the matching reference. It also covers RAG retrieval and answer evaluation."
---

<!-- Modified by the agent-harness maintainers from the upstream Apache-2.0 work; see LICENSE. -->

# Evals

One entry point for eval work. Match the situation, then read that reference in full and follow it; do not improvise a lighter version.

| Situation | Read |
|---|---|
| Has traces, wants to find failure modes, no established taxonomy yet | [error-discovery](references/error-discovery.md) (its [review loop](references/error-discovery-review-loop.md)) |
| Has an existing eval pipeline and wants to know if it can be trusted | [eval-audit](references/eval-audit.md) |
| Has no traces to review yet | [generate-synthetic-data](references/generate-synthetic-data.md), then error-discovery |
| Has a known failure mode and needs an evaluator | The rule is objective (format, schema, regex, execution): [write-code-eval](references/write-code-eval.md). It needs interpretation: [write-judge-prompt](references/write-judge-prompt.md), then validate it |
| Has an LLM judge or evaluator and wants to check its quality | [validate-evaluator](references/validate-evaluator.md) |
| Wants a custom annotation interface for some other labeling task | [build-review-interface](references/build-review-interface.md) |
| Wants to evaluate a RAG pipeline | [evaluate-rag](references/evaluate-rag.md) |

Most requests that mention error analysis with traces in hand mean error-discovery. New users with an existing pipeline usually need eval-audit first. When in doubt about which row fits, ask the user instead of guessing.
