---
name: repo-health
description: "Audits a repository's engineering baseline read-only (formatter, linter, type checker, tests, CI, pre-commit, secret scan, dependency audit, comment clutter, patterns agents copy), ranks the top three fixes and raises them once per repo and long-lived branch. Use for repo health checks and baseline audits. It asks whether the engineering baseline exists; for plans another model can execute use improve."
---

# Audit the repository baseline and nudge once

## When to use

- At a natural boundary (planning or completion) in a repo that lacks a formatter, linter, type checker, tests or CI, or that holds patterns likely to mislead future work. Also when the user asks for a health check or baseline audit.
- Not mid-task, and not if the repo's AGENTS.md or CLAUDE.md already records a repo-health decision for that branch. The point is one useful nudge: in Chen et al. (CHI 2025), raising suggestion frequency cut participants' preference for the proactive assistant by half, despite productivity gains.
- The audit is read-only. It proposes changes and applies them only after the user approves, including the decline note in step 7.

## Procedure

1. **Pick the target.** Use the branch the user named; at a natural boundary, the long-lived branch you are working on; otherwise the default branch. Run `git fetch origin` and audit the origin branch it tracks; if the local branch differs from it, say how (ahead, behind) and ask which to audit. Run the checks in steps 3 and 4 against that commit: use the current checkout only if it is clean and at that commit, otherwise a temporary `git worktree add --detach` that you remove afterwards. State the branch and commit in the report heading.
2. **Check for a prior decision.** `grep -n "repo-health" AGENTS.md CLAUDE.md 2>/dev/null`. Decisions are recorded per branch; a note for one branch doesn't silence another, and a note naming no branch covers the whole repo. If there is a decline note for the target, stop unless the user asked.
3. **Detect the stack** from manifests and configs: `pyproject.toml`, `uv.lock`, `requirements*.txt`, `package.json` and its lockfile, `tsconfig.json`, `biome.json`, `eslint.config.*`, `.pre-commit-config.yaml`, `.github/workflows/`, `.gitlab-ci.yml`, Dockerfiles and charts. Treat CI as the record of what really runs. Check which branches each CI job runs on (`only`, `rules`, `branches`). A job that never runs on the target branch is not enforced there. Push and pull or merge request triggers filter differently, so check which branch each rule tests (for a merge request, the source or the target). A config that CI never runs, or runs with `continue-on-error` or `|| true`, is not enforced.
4. **Check each item.** Run a tool only if it is already installed in an existing environment: `.venv/bin/<tool>`, `node_modules/.bin/<tool>`, or on `PATH`. Don't install anything; propose installs in the findings. Plain `uv run`, even with `--locked`, syncs first: it creates or updates `.venv` and can download packages (`--locked` only stops it rewriting `uv.lock`), so use `uv run --no-sync` only where `.venv` already exists. `npx` installs a missing package without prompting in CI or without a TTY. Running tests or other repository code executes that code; propose it and run it only after the user approves.

   | Item | Look for | Read-only check |
   |---|---|---|
   | Formatter | `[tool.ruff.format]`, Biome, Prettier | `ruff format --check --no-cache .`, `biome ci .` |
   | Linter | `[tool.ruff.lint]`, Biome, ESLint | `ruff check --no-fix --no-fix-only --no-cache --statistics .` (project `fix` or `fix-only = true` would otherwise edit files) |
   | Type checker | pyright/mypy config, `"strict": true` in tsconfig | `node_modules/.bin/pyright`, `tsc --noEmit`; skip the PyPI `pyright` wrapper (Python shebang), which can download Node and the npm package on first run |
   | Tests | test dirs, runner config | read the config; run the suite only with approval |
   | CI | workflows run the same four commands | read the workflow files |
   | Pre-commit | hooks that match CI | read the config; `pre-commit install` writes to `.git/hooks`, so skip it |
   | Secrets | gitleaks config or CI step | `gitleaks git --redact --no-banner -v --log-opts="<commit>" .` (that commit's history), `gitleaks dir --redact .` (working tree) |
   | Dependencies | lockfile present | see below |
   | Comment clutter | narrating comments, commented-out code | `ruff check --no-fix --no-fix-only --no-cache --select ERA001 --statistics .`, then sample the files most often changed |
   | Copyable patterns | workarounds, deprecated APIs, duplicate ways to do one thing | see below |
   | Project instructions | `AGENTS.md` or `CLAUDE.md` in the repo, or at the workspace root for a multi-repo project | read it; if there is no `AGENTS.md`, or it holds no project facts, propose one (moving facts from an existing `CLAUDE.md` and leaving `@AGENTS.md` there) using the headings Scope, Out of scope, Constraints (for example branches that must not change), Branches and How I work, and ask the user to fill them in rather than guessing |

   **Dependency audit** needs network unless an offline database is cached. `npm audit` sends a description of your dependencies to the registry. In sensitive or air-gapped settings, ask before running it.
   - Python: `pip-audit --locked .` for a `pylock.*.toml`, or `osv-scanner scan source -r .`, which reads `uv.lock`. Plain `pip-audit .` or `-r` may resolve dependencies like `pip install` (its security model says so), so ask first. `uv audit` exists but is a preview feature.
   - JavaScript: `npm audit --audit-level=high`. Leave out `npm audit fix --force`, which can install SemVer-major changes.
   - Offline: download the database once where network is allowed (`osv-scanner --offline-vulnerabilities --download-offline-databases <dir>`, which may also make other requests), then audit with `osv-scanner --offline <dir>`, which sends nothing and needs no network.

   **Optional SAST:** `semgrep scan --config p/python --metrics=off --error`. Registry rules need network. In air-gapped repos: `semgrep scan --config rules.yaml --metrics=off --disable-version-check --error`, since the version check contacts Semgrep after a scan. Without `--metrics=off`, Semgrep sends metrics whenever it pulls registry rules.

   **Copyable patterns.** Tan's point: agents treat what the repo already does as the established pattern, "Each copy gives the next agent another example." Look for:
   - suppressions with no reason: bare `# type: ignore`, `# noqa` without a code, `eslint-disable`, `@ts-ignore`, `as any`;
   - swallowed errors such as `except Exception: pass`;
   - sleeps or retries papering over races;
   - two clients for one job, for example `requests` and `httpx`;
   - Pydantic v1 idioms (`class Config`, `.dict()`) in a v2 codebase;
   - `datetime.utcnow()`, deprecated since Python 3.12;
   - live `legacy/` code with no do-not-copy note.

   Ruff's `UP` rules catch outdated syntax. typescript-eslint `no-deprecated` flags uses of `@deprecated` APIs but needs type information.

   **Comment clutter.** Narrating comments restate the next line, or carry task history ("changed per review", ticket numbers). `ERA001` flags commented-out code. It can misfire on prose that looks like code, so confirm each hit by eye.
5. **Rank the top three by payoff, each with a cost.** Score each fix by how much it lets an agent check its own work, or how much risk it removes:
   1. secrets in history, or reachable vulnerable dependencies;
   2. missing tests, types or CI, because then no change can be checked;
   3. missing project instructions, because then agents can't know the scope or constraints;
   4. misleading patterns that agents will copy;
   5. clutter.

   Cost bands: S is config only, under an hour. M means fixing existing violations, which takes hours. L takes days. Make legacy adoption cheap:
   - format the whole repo in one commit and list it in `.git-blame-ignore-revs`;
   - start a gitleaks baseline (`--report-path` once, then `--baseline-path`) so only new leaks fail;
   - turn new lint rules on per directory, rather than mass `--add-noqa`, which adds the clutter you are removing.
6. **Present once,** at the boundary, in this shape:

   ```
   Repo health for <branch> at <commit> (raised once)
   1. Add CI running ruff, pyright, pytest: no check runs on PRs today (.github/ has no workflows). Payoff: every change gets checked. Cost: S.
   2. Rotate and baseline 2 leaked keys: gitleaks reports aws-access-token in config/dev.py history. Cost: M.
   3. Mark src/legacy/ do-not-copy and ban its client: 14 new modules import it. Cost: S.
   Want any of these? If not, may I record "declined" in a one-line note in AGENTS.md so I don't raise it again?
   ```

   Report secret locations and rule IDs, never the values.
7. **Record the outcome.**
   - Declined, and the user agreed to the note: append one line to AGENTS.md (or to CLAUDE.md if that is the file the repo uses), for example `- repo-health (branch main): audited 2026-11-25; user declined CI, pre-commit and secret-scan fixes; don't re-raise unless asked.` If neither file exists, ask before creating one. Don't commit.
   - Declined, and the user said no to the note or didn't answer: record the decline only in your report.
   - Accepted: that scope is approved. Apply the smallest fix first and verify it.
8. **Repeated corrections become checks.** When the user corrects the same mistake twice, propose a deterministic check whose message states the fix, because the agent reads the diagnostic exactly when it breaks the rule. Python (needs `TID` selected):

   ```toml
   [tool.ruff.lint.flake8-tidy-imports.banned-api]
   "requests".msg = "Use app.http.client (httpx, shared timeouts) instead."
   ```

   The TypeScript equivalents are ESLint `no-restricted-imports` and Biome `noRestrictedImports`, both with a custom message. Beyond imports, use a test that pins the invariant, or a pre-commit `repo: local` hook with `language: unsupported`, which replaced `system` in pre-commit 4.4.

## Pitfalls

- Fix commands are not audit commands: `ruff check --fix`, `npm audit fix` and `pre-commit install` all change files.
- Gitleaks prints matched secrets unless you pass `--redact`.
- Keep three states apart: not configured, configured but not enforced, and enforced but failing. Each needs a different fix.
- The first `pre-commit run` downloads every hook repo, so it is slow and needs network.
- Listing more than three items, or re-raising after a decline, turns the nudge into noise.

## Verify

- Each finding cites evidence: a file and line, or a command and its output.
- The report lists the commands you ran and the checks you skipped, with the reason (not installed, no network, needs services).
- `git status` shows no changes, except an AGENTS.md line the user agreed to.

## Sources

- https://docs.astral.sh/ruff/rules/commented-out-code/ , https://docs.astral.sh/ruff/settings/ , https://docs.astral.sh/ruff/formatter/ , https://docs.astral.sh/ruff/configuration/
- https://docs.astral.sh/uv/reference/cli/ , https://docs.astral.sh/uv/concepts/preview/
- https://github.com/astral-sh/ty (beta, 0.0.x version policy)
- https://github.com/gitleaks/gitleaks (README)
- https://docs.semgrep.dev/metrics , https://docs.semgrep.dev/running-rules , https://github.com/semgrep/semgrep/blob/v1.173.0/cli/src/semgrep/commands/scan.py (`--disable-version-check`)
- https://github.com/RobertCraigie/pyright-python#how-pyright-for-python-works
- https://pypi.org/project/pip-audit/ , https://github.com/pypa/pip-audit#security-model , https://docs.astral.sh/uv/concepts/projects/sync/ , https://docs.npmjs.com/cli/v11/commands/npm-exec/ , https://google.github.io/osv-scanner/usage/offline-mode/ , https://docs.npmjs.com/cli/v11/commands/npm-audit , https://google.github.io/osv-scanner/usage/ , https://google.github.io/osv-scanner/supported-languages-and-lockfiles/
- https://pre-commit.com/
- https://typescript-eslint.io/rules/no-deprecated/ , https://eslint.org/docs/latest/rules/no-restricted-imports , https://biomejs.dev/linter/rules/no-restricted-imports/
- https://ai.engineer/talks/O_zcc6Xl12g-all-code-is-slop-except-mine (Lauren Tan, "All Code Is Slop (Except Mine)", AI Engineer, 2026)
- https://arxiv.org/abs/2410.04596 (Chen et al., "Need Help? Designing Proactive AI Assistants for Programming", CHI 2025)
