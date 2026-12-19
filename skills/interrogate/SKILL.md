---
name: interrogate
description: "Use for \"interrogate\", \"adversarial review\", \"multi-model review\", \"challenge this\", \"stress test this code\", \"find blind spots\", or \"tear this apart\". Adversaries try to break a change or design, and findings count only when reachable through the product's real entry points."
disable-model-invocation: true
---

# Interrogate

Adversaries try to break a change or a design. A finding counts when a user or attacker could reach it through the product's real entry points, including requests the UI never sends. Report the findings. Do not apply fixes.

## Frame

The scope is what the user names. Otherwise it is the branch diff from its merge base with the base branch, through the working tree. State the intent with the **in-your-own-words** skill, from the user's message, the commits, and the PR description. Ask the user when the intent is unclear.

## Fan out

Run Phase A steps 3 and 4 and Phase B of the **arena** skill, with four changes. Take the adversaries from the `review` role in `config/roles.json`, one per runner in its panel. Drop panel members from the author's model family before dispatch, unless the user named the model; if too few remain, add a non-family model from the role's candidates. Copy the scope's uncommitted changes into each worktree. Spawn each adversary as a general-purpose subagent. In place of the arena task and rationale, give each adversary the scope, the intent, and this brief:

> Break this change. Show each finding with a real run through the product's entry points, such as a failing test, a repro script, or command output. Keep repros in your own worktree. Report each finding with a title, the exact command, the output it printed, and the output the intent requires. Where a run would be unsafe, give the code evidence and label it \"evidence only\". Leave out style, naming, structure, risks that need a future change to matter, and anything needing access no outsider has (hand-edited data, internal calls, mocks); list those once as \"not reachable\". Design or structure problems are opinions. No findings is a valid result.

## Verify

Verify each finding per arena Phase F by rerunning its command. Keep a finding when the output shows the failure and the failure breaks the intent. Keep an evidence-only finding when the code evidence is concrete, marked as not run. Drop the rest. Merge findings that share a root cause.

Skip arena Phases C, D, and E. Adversaries find different failures, so the verdict keeps every verified finding, not one adversary's list.

## Output

- **Intent**: the restatement.
- **Findings**: for each finding, marked demonstrated or evidence only, the command, its output, how it breaks the intent, and the adversaries that found it. Say "no verified findings" when none survive.
- **Not reachable** and **Opinions**: one line each.
- **Dropped**: for each adversary, the count of dropped findings and why.
