---
name: no-comments
description: "Delete code comments under pstack's strict exception list, fix flagged workarounds, and offer encodings for claimed constraints."
disable-model-invocation: true
---

# No comments

Nearly all code should carry no comments. Delete narration, banners, commented-out code and workaround sermons.

## Rules

Only these exceptions survive.

- Legal or license headers.
- Non-obvious behavior forced by an external dependency, platform, vendor, or protocol we cannot reshape. Surprises in our own code are not exceptions. Delete the comment and mark the exact symbol `MUST KILL` for rename, extract, type, or rearchitecture that makes the behavior obvious without prose.
- `// prettier-ignore`. Lint suppressions survive only when their rule is faulty, pedantic, or style-only.
- Doc comments that define a public API contract.
- Issue or RFC links that explain a constraint code cannot express.

That list is the only leash. When unsure whether an exception applies, delete the comment.

`eslint-disable`, `@ts-ignore`, `@ts-expect-error`, and similar suppressions stink. Look up the rule. If it catches real bugs or protects correctness or safety, delete the suppression and mark the exact guilty symbol `MUST KILL`.

`IMPORTANT`, `do not remove`, `too risky`, `fine for now`, and long justifications are scent, not conviction. Before judging, read nearby code. If the claim is not obvious there, trace the named symbol or call, run `/why` from the **why** skill on it, or both. Only a foreign keep-list gotcha proven true today on a live path survives. Our-code surprises die with the reshape flag above. Doubt after the check means delete.

A long justification without a proven keep-list exception is a confession. Delete it. Never polish it into a shorter alibi. Mark the exact guilty symbol `MUST KILL`.

## Steps

1. Scope: the caller's files or diff, else the current diff against the base branch (default `main`), including the working tree.
2. Apply the rules yourself, or give this file and the scope to a helper subagent.
3. Fix each `MUST KILL` target with the smallest in-scope change. If the root cause is out of scope, land the smallest in-scope fix and report the rest open.
4. Constraint comments (`do not remove`, `talk to X first`): offer the cheapest in-scope type, test, or lint that encodes the constraint. If it is accepted, encode, then delete. Otherwise delete and report the constraint open.
5. Report deletions, kept comments with the exception each meets, and open `MUST KILL` items.
