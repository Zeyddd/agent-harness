---
name: routing-rubric
description: "T3 Code model routing under pstack: which model and provider each pstack role uses (read from config/roles.json), what a worker or review brief contains, and T3 mechanics (capability IDs, worktrees, executed model, escalation, review records, safe-merge). Use when delegating, routing, picking a model or effort, or writing a worker or review brief."
---

# Route delegated work in T3 Code

pstack (`poteto-mode`) owns the workflow. This skill only says which model gets each role, what a brief contains, and how T3's delegation tools behave. Outside T3, use the host's own delegation tool and completion events in place of the T3 names below.

## Routes

`config/roles.json` (the role-preferences file your global instructions name) is the only source: each task class has a primary and a backup model, and only routes recorded there may receive project context. A model the user names always wins.

- A reviewer never comes from the family that wrote the change unless the user named it.
- Claude's own subagents follow `helper_models` in `config/roles.json`. They write code only as the implementation role (inside T3 through `delegate_task`; elsewhere the host's own helper: Claude Code a Claude Sonnet 5.6 subagent, Codex a smaller Codex model, Antigravity its own subagent on a Gemini model), or on a model the user chose.
- Use the backup when the primary is unavailable or blocked, and say so when you switch. If the backup is blocked too, ask the user; don't build the work yourself.

## Steps

2. Call `orchestrator_capabilities` for the real provider instance, model ID and effort option IDs; don't hardcode them.
3. Write the brief (below) and call `delegate_task`. Each worker that edits gets its own checkout: `isolation: "worktree"` when the project folder is the repository; in a folder holding several repositories, create the feature's worktree with `git -C <repo> worktree add` and delegate with `isolation: "shared"` and that path. Commit or pass uncommitted edits first. No secrets in `task`. Put the lines of the lead's `DECISIONS.md` that bear on the task in the brief's Context; don't copy the file into the worker's worktree.
4. Completion wakes you; between completions a heartbeat does. Don't poll `task_status` in a loop. Compare `model` with `executedModel` and tell the user when they differ. A finished turn with live child work (`workState`) is not done.
   - Start the heartbeat with the first helper; delete it when the last one finishes. In Claude Code use `CronCreate`, recurring, `*/15 * * * *` (it [fires only while the session is idle, and once if a time was missed](https://code.claude.com/docs/en/scheduled-tasks)). Without that tool, run a background command that sleeps 15 minutes and wakes you when it exits, and start it again after each check. Never sleep in the foreground.
   - At each check, look at every running helper's actual commits, diff and output, not only what it says: what is new since the last check, is it still what the user asked for, is it testing again something that already passed, is it blocked.
   - On track: leave it alone and send the user nothing. Drifting: tell it to drop the extra work and finish. Nothing new at two checks in a row: stop it, keep its work, tell the user.
   - No time estimates and no fixed time limit.
5. Run the brief's check yourself; the worker's "done" is a claim. If it fails, retry once one tier up with the failed diff and check output. If that fails too, stop and report what is missing.

## Worker brief

Workers start with only `task` plus the global instructions; don't repeat those rules.

```markdown
Goal: <the outcome in one sentence>
Context: <repo path, files involved, the relevant lines of the lead's DECISIONS.md, dirty state to preserve>
Asked for: <the user's request in their words, plus any additions they approved>; report anything else worth adding, don't build it
Coding: <yes if the worker changes code or tests, else no>
Proves: <done rows ("I do X -> I see Y") or tests> — pass: <the bar>   (required when Coding is yes)
Ceiling: <N> added hand-written lines, tests included, counted after the project's formatter; generated files excluded. Default 400; set it lower for small pieces.   (when Coding is yes)
Tests: reuse existing helpers and fixtures; one test per behaviour; add to an existing test file when one covers the area.   (when Coding is yes)
Output folder: <a folder of its own inside the workspace>
Output: at most five lines, then the commands run with their exit status (send long check output to a log in your output folder, e.g. `cmd > check.log 2>&1`, then read the log; never pipe a check into `tail` or `grep`), the files changed, and anything done outside this brief.
Stop and report if: the check fails twice with the same cause, the change would pass the ceiling, or the task needs a decision or access you don't have.
```

A coding brief states its pass bar. A bar the user set moves only with the user's yes.

### Review brief additions

```markdown
Author: <model that wrote the change; one line per model>
User-chose-model: <reviewer model, only when the user named one from the author's family>
Request: <the user's request in their words, plus approved additions>
Standard: approve when the change improves code health, even if it isn't perfect. Label minor comments Nit, Optional or FYI.
Block only for: a failing run at this head, a bug a user or attacker would hit, or a change the brief didn't list (including an unrequested message, setting, label, limit, prompt or AI call), each shown through the product's real entry points (including requests the UI never sends), not a mock, a hand-built state or a direct call into internals; give the command or input and what it showed. On a re-review, re-check only your earlier findings.
```

Name the author's model so the reviewer is chosen from a different family. Check each blocking finding yourself through the product's real entry points before acting on it, with a real run where a run can show it; one a user or attacker couldn't reach is listed once as "not reachable" and dropped, and a design or structure concern is an opinion or FYI. Two review rounds at most on the same work; if the author and reviewer still disagree, stop and give the user both sides to decide. The reviewer records `Reviewed-by-model: <model>; head=<full sha>; base=<target branch>; verdict=<approve or block>` on the PR; later commits don't start a new review by themselves: `safe-merge` shows what changed since the review and the user's "merge" covers it. A retarget is shown the same way. Merge only with `harness.py safe-merge`.

## Antigravity in T3

Antigravity's sandbox can't see the host's `/tmp` or the main checkout behind a T3 worktree. Give its workers an output folder inside their workspace, and let them run git outside the sandbox (`BypassSandbox`) rather than routing git steps elsewhere.
