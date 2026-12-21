# Agent harness

One shared setup for your AI coding agents: a written engineering policy, 132 skills and safety guards, installed into Claude Code, Codex, Antigravity CLI and T3 Code.

- Every tool you use starts from the same rules and the same skills, so a change of tool does not change how you work.
- Guards refuse the commands that hurt most: recursive deletes, force pushes, pushes to protected branches and merges by an agent.
- It is a policy you edit, not a product to configure. The policy here is the author's own; replace it with yours.

```text
$ python3 scripts/harness.py install --checkout "$PWD"      # preview, changes nothing
{
  "revision": "8aeb8f79ce6b...",
  "affected_routes": ["claude-native"],
  "planned_paths": [
    "~/.claude/CLAUDE.md",
    "~/.claude/agents/Explore.md",
    "~/.claude/settings.json",
    "~/.claude/skills/agentation",
    ...140 paths in all, mostly skills
$ python3 scripts/harness.py verify                         # after an install
Revision 4cf565f32471: 409 harness files and links, 13 shared settings files checked.
OK
```

## Install

You need Python 3.12 or newer, Git, and at least one of the tools above, installed and signed in. On Windows, the installer uses directory junctions for skills and releases, so Developer Mode is not required.

1. Clone it:

   ```sh
   git clone https://github.com/Zeyddd/agent-harness.git ~/agent-harness && cd ~/agent-harness
   ```

2. Make the policy yours before you install. Edit [policy/personal-policy.md](policy/personal-policy.md) (your rules) and [config/roles.json](config/roles.json) (which models do which job), then commit the edit. The installer uses committed files only, and warns if the policy has uncommitted changes.
3. Open your agent (Claude Code or Codex) in that folder and say: **set up this machine**. It follows [AGENTS.md](AGENTS.md). It asks which tools you want and which models you have for each role, installs only what you pick, and shows the plan before it changes anything.
4. Check the result:

   ```sh
   python3 scripts/harness.py verify
   ```

   It is read-only and ends with `OK`, or with `FAIL` lines that say how to fix each one.

To do it by hand instead, see [Manual install](#manual-install).

## How I work with it

28 skills load on their own; the rest run when you or a workflow skill like `/poteto-mode` names them. These are the ones I type, as a loop (`/name` in Claude Code, `$name` in Codex):

1. **Understand.** `/in-your-own-words <task>`: the agent reads what it needs and restates my goal and the problem before it changes anything. I correct it once. When I have a draft spec or design, `/grill-with-docs` stress-tests it with the questions that change the outcome.
2. **Raise the bar.** `/be-delusional <task>` for a step change ("10x faster, half the code"), or `/sharpen` to go deeper without adding scope. Both rewrite the task and stop so I can read it.
3. **Do.** `/poteto-mode go`: it scales to the task. Bigger work gets a plan and helpers for the bulk; everything gets checked and reported once. I add limits in plain words ("use Sonnet for helpers", "await my approval"). For several competing attempts I use `/arena`, for parallel work `/swarm`, and for a large multi-part change `/figure-it-out`.
4. **Check.** `/interrogate`: several models attack the work, and I get one verdict instead of naming reviewers myself.
5. **Report.** `/ketchup`: what changed since my last message, in plain words. `/unslop` on anything written for other people.
6. **Learn.** `/correct` when an agent repeats a mistake: it makes the mistake impossible with a check where one fits, and writes a rule only where none does. `/session-friction-review` every week or two finds where time went.

After a break, `/recall` rebuilds where things stand. Not sure which skill fits? Ask `/poteto-help <question>`.

## What each tool gets

| Tool | What the harness installs | Limits |
| --- | --- | --- |
| Claude Code | Policy in `~/.claude/CLAUDE.md`, skills, a context hook, doc servers, an `Explore` helper on Sonnet. With the push guard: deny rules and a command guard. | The deny rules see only the command line, not a GraphQL body. |
| Codex | Policy in `~/.codex/AGENTS.md`, skills in `~/.agents/skills`, a context hook, doc servers, a filter for secret-like environment variables. With the push guard: command rules. | Codex rules match literal command words in order, so they cover fewer spellings and have no rule for `gh api`. |
| Antigravity CLI | Policy in `~/.gemini/AGENTS.md`, skills in `~/.gemini/config/skills`, doc servers. With the push guard: the command guard hook. | No deny rules. The command guard is its only push and merge block. |
| T3 Code | T3 settings (Auto as the default mode, approval for new devices) and the model new chats start with. Skills and policy come through each provider. | T3 rewrites some provider settings, so guards live in each provider's own files. Pair T3 with that provider's setup. |

The command guard refuses destructive deletes, `git reset --hard`, `curl | sh`, force pushes, pushes to `main`, `master`, `dev`, `develop`, `prod` and `production`, and forge merges. It reads the command line, so it cannot see commands built at run time. Details: [OPERATING.md](OPERATING.md#guard-pushes-and-merges) and [adapters/README.md](adapters/README.md).

`harness.py safe-merge` merges a pull request only when CI passes and a reviewer from a different model family has reviewed the exact head commit. It refuses to merge into `dev`, `develop`, `prod` or `production` unless you pass `--allow-protected-target`. It needs a second model family, so with one tool you merge on the forge yourself.

## What this changes on your machine

| Where | What | Applies when |
| --- | --- | --- |
| Each tool's global instructions file | A block between `BEGIN` and `END agent-harness` markers | Always |
| Skills folders (`~/.claude/skills`, `~/.agents/skills`, `~/.gemini/config/skills`) | Links to the skills (directory junctions on Windows) | Always |
| Claude and Codex hooks | A hook that re-shows your `DECISIONS.md` after context compaction | Always |
| Claude `settings.json`, Codex `rules/agent-harness.rules` | Deny rules for pushes and merges | Push guard on |
| Antigravity `hooks.json`, Claude hooks | The command guard | Push guard on |
| Your user-level git config | A marked `[include]` block for a pre-push hook | Push guard on |
| Doc servers (see below) | Remote servers added to the tool | Always, unless turned off |
| `~/.claude/agents/Explore.md` | Overrides Claude's built-in `Explore` helper so it runs on Sonnet, with read and search tools only | Claude |
| T3 `settings.json` | Auto mode, device approval, default model | T3 chosen |

The push guard is off until you add `merge_guard` to `bindings.json` ([how](OPERATING.md#guard-pushes-and-merges)). The installer only touches the values and blocks it wrote. Anything else in those files is yours and stays as it is ([docs/ownership.md](docs/ownership.md)).

**Doc servers.** Context7 (Claude, Codex, Antigravity) and OpenAI developer docs (Codex) are remote MCP services. Each receives the library name and the question your agent looks up. To turn them off, set `"tool_servers": false` on a route in your `bindings.json`, then run `python3 scripts/harness.py install --apply` from the checkout.

**Undo and uninstall.**

```sh
python3 scripts/harness.py restore          # preview reverting to the previous revision
python3 scripts/harness.py restore --apply
python3 scripts/harness.py uninstall        # preview removing the harness
python3 scripts/harness.py uninstall --apply
```

`restore` recovers an interrupted install from `pending.json`, or otherwise reinstalls the previous recorded revision from the checkout's git history using the current installer and `bindings.json` (keeping any user edits, as `install` does). It does not undo a first install or restore shared files byte-for-byte; only a successful revision reinstall clears `previous_revision` (recovering an interrupted install keeps it). If no previous revision is recorded, check out the target commit with `git checkout <sha>` (fetching it first if the checkout lacks it) and run `python3 scripts/harness.py install --apply`. If the recorded commit is missing from the checkout, fetch it first (for example, `git fetch --unshallow` or `git fetch origin <sha>`) or use a checkout that contains it, then run `git checkout <sha>` and `python3 scripts/harness.py install --apply`.

`uninstall` removes what the harness added—including unmodified skills, guards, marked blocks, claimed settings, empty containers and folders the harness created, and verified harness files in the state folder—without deleting your own content. Release folders are checked against the recorded git revision before deletion; modified, added or unverifiable release files stay and are listed. Pre-existing guard rules and replaced required settings are kept or restored. Any harness entry you edited or added inside a harness-created container or folder stays and is listed in the output. Older install records that predate uninstall creation metadata are treated conservatively: empty files, containers, folders, and enforced items whose pre-install state is unknown stay and are listed. User files in the state folder (`bindings.json` and `forge-accounts.json`) and `<state>/installer-deps` (the JSONC parser, kept so a future install works without failing on loaded Windows extensions) stay, with instructions on how to delete them if you want them gone too.

If you reinstall after uninstall and `uninstall` kept a file or managed block you edited (such as `~/.claude/agents/Explore.md`, `~/.codex/rules/agent-harness.rules`, or an edited `BEGIN`/`END` block in `CLAUDE.md`/`AGENTS.md`), move that file out of its installed location or remove the marker block before running `install --apply`, because a later install refuses to overwrite content the harness no longer owns. If you also deleted `<state>/installer-deps`, reinstall it with `python3 -m pip install --target "<state>/installer-deps" -r adapters/requirements-jsonc.txt`. If an uninstall is interrupted, re-run `python3 scripts/harness.py uninstall --apply` to finish it.

## Make it yours

- [policy/personal-policy.md](policy/personal-policy.md): the rules every agent follows. It is written in the author's voice. Rewrite it in place, commit, and install.
- [config/roles.json](config/roles.json): which model and effort each job uses, such as the partner, the coder and the reviewer. Put the models you have.
- `bindings.json` in the state folder, per machine: which tools, T3's default model, whether doc servers and the push guard are on. Setup writes it for you; it never goes in Git.

## Skills

Every skill is installed. The 28 below are shown to your agent automatically and chosen from their descriptions. The other 104 stay out of the model's list and run when you name them (`/name` in Claude Code, `$name` in Codex).

| Skill | Use it for |
| --- | --- |
| `api-design` | HTTP contracts, errors, pagination and compatibility |
| `backend-engineering` | Service contracts, retries, timeouts, concurrency, transactions |
| `building-pydantic-ai-agents` | Agents built with Pydantic AI |
| `ci-test-reliability` | Suites that behave differently under concurrency |
| `database-migrations` | Safe rollout of a schema or data change |
| `docker-patterns` | Dockerfiles, Compose and container deployments |
| `ecc-milestone-review` | Judging a milestone against its acceptance criteria |
| `evals-start` | Where to begin with LLM and RAG evaluation |
| `forge-accounts` | GitHub and GitLab API calls under the right account |
| `frontend-design` | Visual design that does not look templated |
| `improve-codebase-architecture` | Finding shallow modules and leaky seams |
| `llm-app-security` | Prompt injection and tool privilege in LLM apps |
| `observability-and-instrumentation` | Logs, metrics, traces and alerts |
| `playwright-cli` | Driving live pages and running Playwright tests |
| `playwright-fixtures` | Playwright test data, setup and flaky tests |
| `postgres` | Schemas, queries, indexes, locking and pgvector |
| `project-bootstrap` | Starting a project or a vague feature with an interview |
| `rag-engineering` | Building or fixing a retrieval pipeline |
| `repo-health` | Auditing a repository's engineering baseline |
| `routing-rubric` | Choosing a model per job and briefing workers |
| `search-first` | Check what exists before you build or add a dependency |
| `secrets-management` | Keeping credentials out of code, logs and prompts |
| `security-change-review` | Reviewing a diff for access and injection risks |
| `test-strategy` | The smallest useful checks for a change |
| `text-to-sql-engineering` | Plain-language questions turned into checked SQL |
| `unslop-ui` | Stripping generic AI wording and decoration from a UI |
| `vercel-react-best-practices` | React and Next.js performance |
| `web-design-guidelines` | Reviewing web UI files for accessibility and motion |

Find the rest:

```sh
python3 scripts/harness.py skills list --categories   # categories with counts
python3 scripts/harness.py skills search "API timeout retry"
python3 scripts/harness.py skills show backend-engineering
```

## Manual install

Example for Claude Code only. Install the settings-file parser once, write the bindings, preview, then apply.

```sh
case "$(uname -s)" in
  Darwin) HARNESS_STATE="$HOME/Library/Application Support/agent-harness" ;;
  Linux) HARNESS_STATE="${XDG_STATE_HOME:-$HOME/.local/state}/agent-harness" ;;
esac
D="$HARNESS_STATE/installer-deps"
rm -r "$D.new" 2>/dev/null || true
python3 -m pip install --target "$D.new" -r adapters/requirements-jsonc.txt &&
  PYTHONPATH="$D.new" python3 -c 'from importlib.metadata import version; import json5; assert version("json-five") == "1.1.2"' &&
  { [ ! -e "$D" ] || { rm -r "$D.old" 2>/dev/null; mv "$D" "$D.old"; }; } &&
  { mv "$D.new" "$D" || { mv "$D.old" "$D" 2>/dev/null; false; }; }
python3 scripts/bootstrap_bindings.py --native claude          # prints the bindings
python3 scripts/bootstrap_bindings.py --native claude --write  # saves them
python3 scripts/harness.py install --checkout "$PWD"           # preview
python3 scripts/harness.py install --checkout "$PWD" --apply
```

On Windows the state folder is `%LOCALAPPDATA%\agent-harness`; install the parser there into a fresh `installer-deps` folder the same way. Add `--native codex` or `--native antigravity` for those tools. T3 setup is in [OPERATING.md](OPERATING.md#t3-bindings). Bootstrap sets no model defaults in any tool; pass `--t3-model INSTANCE MODEL` to choose the one T3 starts new chats with.

## Update

```sh
git pull --ff-only &&
python3 scripts/harness.py install --apply
```

On Windows, run this in Git Bash (shipped with Git for Windows).

If `git pull --ff-only` fails because of divergent local commits, rebase or merge them onto the upstream branch, then retry.

`install` always uses the checkout's `HEAD` with that checkout's own installer, so your own commits (such as a policy edit) are kept. Run `python3 scripts/harness.py install` first to preview the changes.

## Licence, contributing, security

- Licence: MIT. Bundled third-party skills keep their own terms, listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- Contributing: [CONTRIBUTING.md](CONTRIBUTING.md).
- Security: [SECURITY.md](SECURITY.md).
