---
name: project-bootstrap
description: "Starts a new project, or a feature with unclear requirements, by restating the goal, interviewing the user, and writing a short SPEC, tooling baseline and AGENTS.md before code. Use for new repos, greenfield services, 'spec this out', kickoffs and vague feature requests. Owner of the interview when nothing exists yet or the feature has no done-condition; to stress-test an existing spec use grill-with-docs."
---

# Bootstrap a project or an unclear feature

## When to use

- A new repository or service, or a feature with no clear definition of done, several plausible designs, or unstated users and constraints.
- Not for a bug with a reproduction, or a self-contained change whose done-condition is already clear.
- If the repo already uses a spec system (OpenSpec, Spec Kit, Kiro), keep its format and location instead of adding a parallel `SPEC.md`.

Scale the ceremony to the work, because heavy spec workflows on small problems cost more review than they save (Böckeler found one tool turned a small bug into 4 user stories with 16 acceptance criteria):

| Work | Do |
|---|---|
| Small feature, under a day | Steps 0-1, then acceptance criteria in the worktree's `DECISIONS.md` |
| Larger feature | Steps 0-2; step 5 if a hard-to-reverse decision appears |
| New project | All steps |

## Procedure

0. **Restate the goal in your own words** (the former `/in-your-own-words` skill; do only this step when a restatement is all that is wanted). In an existing repo, read the code and docs near the change first so you don't ask what the repo already answers. Then write three to five sentences: the problem, who has it, what changes for them, and what done looks like. List the assumptions you are making ("web app, not mobile; single tenant; Postgres already in use"). Do not ask for confirmation separately: put the restatement and assumptions at the top of step 1's single message so the user corrects them in the same reply.
0b. **Viability and cost take.** Read the code the feature would touch first (the Investigation playbook or `how` skill for an unfamiliar repo); for claims about a library, API or platform, check current official docs (Context7 or the vendor's docs), not memory. Then give a short take: viable or not; the hard part given the current code and roughly how big it is; a simpler or better route if one exists; a bad base in the way, if any. Point every item at its evidence (file:line or the doc read) and label it observed, inferred or guess. "No concerns" in one line is a complete answer; don't look for problems to fill the section. Then ask only the questions whose answer would change the build, per the policy's "Ask before building" bullet.
1. **Interview.** Send one message, the policy's single batch, with the restatement and assumptions followed by three to seven numbered questions, each with options and a recommended answer with a one-clause reason, so the user can reply "1 yes, 2 b". Ask only what changes the design: users and scale, data sensitivity, deployment target (cloud, on-prem, air-gapped), integrations, failure behavior, what is out of scope. For a choice with a conventional default, state the default instead of asking. Run another round only for answers that opened new branches. For deep domain or architecture ambiguity, load `grill-with-docs`.
2. **Record the acceptance criteria.** The worktree's `DECISIONS.md` is the feature's acceptance record: goal, non-goals and acceptance criteria. For a larger feature or a new project, also write a `SPEC.md` (at the root for a new project; for a feature, follow the repo's convention, for example `docs/specs/<feature>.md`) and reference it from `DECISIONS.md`. Keep the spec to about a page:

   ```markdown
   # <Name>: V1
   ## Goal
   ## Non-goals
   ## Users
   ## Acceptance criteria
   - [ ] <observable, testable condition>
   ## Constraints
   ## Open questions
   ```

   Turn vague wishes into checkable criteria ("fast search" becomes "p95 under 300 ms for `/search` at 50 rps on the staging dataset"; the numbers are an illustration, take the real ones from the user). Ideas that won't make V1 go in Non-goals with one line each. Present the spec and stop; start code only after the user approves it in a later turn. Suggest building from a fresh session that reads the spec, and reviewing the diff against it later.
3. **Set the tooling baseline** (new projects; for an existing repo with gaps, use `repo-health`). The target is one command each for format, lint, type-check and test, one passing test, and CI running the same commands. Propose the tool installs and files as a list and run them after approval; `uv add` and `npm i` need network or an internal mirror (`uv add --default-index <url>`).

   Python:

   ```bash
   uv init --package <name> && cd <name> &&
     uv add --dev ruff pyright pytest &&
     uv run ruff format --check . && uv run ruff check . && uv run pyright && uv run pytest
   ```

   `uv init <name>` creates the project in a new `<name>/` directory, so the later commands run there; the single `&&` chain stops at the first failure, so nothing runs in the parent directory if `uv init` or `cd` fails; to use the current directory instead, run `uv init --package` with no name.

   ```toml
   [tool.ruff.lint]
   extend-select = ["B", "UP", "I", "SIM", "ERA"]
   ```

   `extend-select` keeps Ruff's defaults; `select` replaces them. `ERA` flags commented-out code and skips `TODO`, `FIXME` and `XXX` comments. Use one type checker: pyright by default (its default mode is `standard`), mypy when the project depends on a mypy plugin. ty is in beta (0.0.x versions, diagnostics may change between releases), so don't make it the gating checker yet.

   TypeScript: set `"strict": true` explicitly in `tsconfig.json` (recent TypeScript defaults it on, older versions don't) and run `tsc --noEmit`. Biome is the default single tool: `npm i -D -E @biomejs/biome`, `npx biome init`, `npx biome check --write` locally and `npx biome ci .` in CI. Choose ESLint with Prettier when you need ESLint plugins, such as typescript-eslint's type-aware rules or a framework plugin.

   CI, from the uv GitHub guide (pin actions to a commit SHA):

   ```yaml
   - uses: astral-sh/setup-uv@<sha> # v9
   - run: uv sync --locked --all-extras --dev
   - run: uv run ruff format --check . && uv run ruff check . && uv run pyright && uv run pytest
   ```

   `--locked` fails when `uv.lock` is out of date instead of silently re-locking.
4. **Write a short AGENTS.md.** Include only what an agent can't infer from the code:
   - exact commands: install, format, lint, type-check, full tests, one test file;
   - non-obvious rules: patterns not to copy, directories that look dead but are live, env needed for integration tests;
   - decisions that live outside the repo.

   Leave out architecture overviews and directory tours. The ETH Zurich study found repository overviews didn't help agents, and context files raised inference cost by over 20%. Anthropic's guidance also lists architecture descriptions as advice to drop. By default Claude Code reads only `CLAUDE.md` when one exists, so if the repo needs a `CLAUDE.md`, make it import the shared file with a line `@AGENTS.md`; that works whether or not Claude is also set to load `AGENTS.md`.

   ```markdown
   # Commands
   - Install: uv sync
   - Check all: uv run ruff format --check . && uv run ruff check . && uv run pyright
   - Test one file: uv run pytest tests/test_ingest.py -q
   # Rules
   - Use app/errors.py helpers for API errors; don't raise bare HTTPException
   - Integration tests need DATABASE_URL; see .env.example
   ```
5. **ADRs only for hard-to-reverse decisions:** datastore, tenancy model, auth provider, sync calls versus a queue, public API shape, deployment target. Use Nygard's format (Title, Status, Context, Decision, Consequences), one or two pages, numbered files such as `docs/adr/0001-postgres-for-ingest.md`. To reverse a decision, write a new ADR that supersedes the old one instead of editing it. Reversible choices get no ADR.

## Pitfalls

- Writing the spec and starting code in the same turn removes the approval gate.
- Specs that restate the code or pile up user stories get skimmed. Böckeler would "rather review code than all these markdown files".
- Agents don't follow every spec instruction (Böckeler saw this repeatedly), so turn each acceptance criterion into a test or a named manual check.
- When scope changes, update the existing spec instead of starting new plan or progress files.

## Verify

- The user answered the batch of questions (restatement included) and approved the criteria.
- Each acceptance criterion maps to a test or a named manual check.
- On a clean checkout, the format, lint, type-check and test commands all pass, and CI has passed once.
- Every command in AGENTS.md runs as written when you paste it.

## Sources

- https://raw.githubusercontent.com/addyosmani/agent-skills/main/skills/spec-driven-development/SKILL.md
- https://github.com/cursor/plugins/blob/main/harness/pstack/claude-code/skills/in-your-own-words/SKILL.md
- https://code.claude.com/docs/en/best-practices
- https://code.claude.com/docs/en/memory
- https://martinfowler.com/articles/exploring-gen-ai/sdd-3-tools.html (Böckeler, October 2025)
- https://arxiv.org/abs/2602.11988 (Gloaguen et al., Evaluating AGENTS.md)
- https://docs.astral.sh/ruff/settings/ , https://docs.astral.sh/uv/concepts/projects/init/ , https://docs.astral.sh/uv/concepts/projects/sync/ , https://docs.astral.sh/uv/guides/integration/github/
- https://github.com/astral-sh/ty (version policy)
- https://github.com/microsoft/pyright/blob/main/docs/configuration.md
- https://www.typescriptlang.org/tsconfig/#strict
- https://biomejs.dev/guides/getting-started/ , https://biomejs.dev/recipes/continuous-integration/
- https://www.cognitect.com/blog/2011/11/15/documenting-architecture-decisions

## Attribution

The spec template, assumption listing and success-criteria reframing are adapted from Addy Osmani's `spec-driven-development` skill (MIT License, https://github.com/addyosmani/agent-skills). Step 0 is adapted from Lauren Tan's `in-your-own-words` skill (MIT License, https://github.com/cursor/plugins).
