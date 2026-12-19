### Opening a PR

> Harness: the forge commands here are GitHub's. On GitLab, map each with the forge line in the **poteto-mode** skill. Merges go only through `harness.py safe-merge`.

Used by playbooks that call for a PR.

Work from a git worktree off trunk, and keep unrelated work out of it. Rebase into small, landable commits.

Title: `type(scope): subject`, naming a real symbol when one carries the change. Body: a one-minute briefing under 40 lines with these `##` headings in order, dropping empty ones: `## Why`, `## What changed`, `## Scope`, `## Tradeoffs` (only rejected alternatives a reviewer would otherwise ask about), `## Blast Radius`, `## Verification`.

Stack follow-ups by base branch. Open PRs ready, through the run's PR tool with `draft: false`. Without one, use `gh pr create` without `--draft`. Opening a PR does not start a babysit.
