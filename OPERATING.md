# Shared engineering harness

The shared source holds 132 selected skills, and every host gets all of them. Only the 28 `commonly_advertised` skills are visible to the model. The rest carry `disable-model-invocation: true` in `SKILL.md` and `policy.allow_implicit_invocation: false` in `agents/openai.yaml`, so they stay invocable by name (`/name`, `$name`) but out of the model's list. Agents find them with `skills list`. `catalogue/selected-skills.json` holds the visible list, and `tests/test_skill_visibility.py` checks it against the flags.

`skills/` is the edited source; there is no assembly step or lock file. `catalogue/selected-skills.json` holds each skill's category, aliases, vocabulary and invocation class, and `HARNESS-SOURCE.json` files record provenance and adaptations.

Run the utility with Python 3.12 or newer from the checkout.

```sh
python3 scripts/harness.py status
python3 scripts/harness.py skills list --categories
python3 scripts/harness.py skills list
python3 scripts/harness.py skills search "API timeout retry"
python3 scripts/harness.py skills list --category security
python3 scripts/harness.py skills show backend-engineering
```

`search` ranks name, description, purpose, vocabulary and examples above full text. `list` prints every catalogue skill with category, routing policy and purpose (`--category NAME` for one category, `--categories` for names with counts). `show` prints the absolute package base and body, with prerequisite observations. Reading guidance grants no tool authority.

## Browse skills in T3

- Type `$` in T3's composer to open its skill picker, which lists every skill in the provider's skills folder, hidden ones included. To include skills in `/`, enable Settings → Chat → Advanced → Show skills in slash menu. Selecting a skill does not authorize unrelated changes or run its scripts.
- Providers advertise short metadata for visible skills and load full guidance on use. Antigravity inlines at most 24,000 bytes of a skill body, so longer sections live in `references/` files. An existing native or project skill can take precedence over a same-named installed one; do not replace user files silently.
- To refresh the picker, start a fresh task or restart the agent session on an idle thread; do not interrupt active work or restart the service.
- The harness has no `visualize` skill: that integration needs Codex's inline renderer and `window.openai` APIs, which T3 lacks. Use plain HTML, Mermaid and `diagram-design`.

## Model preferences

- Models and efforts per work type are written only in [config/roles.json](config/roles.json). Each role has a primary and a backup, and the review role never uses the family that wrote the change. The `routing-rubric` skill holds the procedure: worker briefs, one escalation step, verification.
- Manual friction reviews start with Claude Code's `/insights`. Resolve labels to the executing account's actual model IDs and efforts and record them in private host bindings. Extra High is a requested label, not a native enum. Use cross-provider selection only where T3's tools support it.
- Keep T3 free of projects until the user chooses which to register. Configuration updates keep active work, histories, authentication and unrelated account preferences. Sessions load changed guidance at a provider refresh or new-session boundary; staging a checkout does not refresh running sessions.
- T3's Claude and Codex instruction files carry only the T3-specific section, because those sessions already load the full policy from native global instructions. A T3 Antigravity route, or a file shared with a native route, keeps the full policy. Claude gets it through the append-system-prompt-file launch argument. Codex gets it through its `developer_instructions` override, and `guidancePath` in the host binding names the generated source.

## Install and sign in

On the execution host, check `uname -s`, `uname -m`, `python3 --version` and `git --version`. Check other executables on the `PATH` of the process that runs them. An SSH or service launch can have a different `PATH`, so include the runtime's directory and any Node interpreter.

| Component | Setup on the execution host |
| --- | --- |
| T3 Code | Install the current Nightly: the desktop app on macOS or Windows, or the CLI on a headless Linux host. Start one owner for that server's state. Then run [After a T3 update](#after-a-t3-update). [Releases](https://github.com/pingdotgg/t3code/releases) · [Install guide](https://github.com/pingdotgg/t3code/blob/main/docs/user/install.md) |
| Claude Code | Install the official native CLI and run `claude auth login`, or check `claude auth status`. T3 must resolve the same authenticated CLI or a separately authenticated instance. [Quickstart](https://code.claude.com/docs/en/quickstart) |
| Codex | Install the official CLI. Run `codex login` or check `codex login status`. Over SSH, use the device flow if offered. [Codex CLI](https://developers.openai.com/codex/cli/) |
| Antigravity CLI | Install `agy` for native CLI use, run it and complete Google sign-in (URL and code flow over SSH). Connect the separate T3-managed Antigravity instance from T3. [Setup](https://antigravity.google/docs/cli/getting-started?app=antigravity) · [Authentication](https://antigravity.google/docs/install) |

Refresh provider capabilities before choosing a model, effort, billing route or approval mode on a newer build. Device pairing and sign-in stay manual. Headless T3 on a new Linux host: run the upstream installer, follow its PATH guidance and confirm `t3 --version`.

```sh
curl -fsSL https://t3.codes/install.sh | T3CODE_CHANNEL=nightly sh
```

Browser automation uses the `playwright-cli` skill. Each machine needs `npm install -g @playwright/cli@0.1.26` and a Chromium browser (`npx playwright install chromium`). Inside Codex's `workspace-write` sandbox the daemon cannot write `~/.cache/ms-playwright/daemon`. The CLI has no setting for that directory, so the harness sets nothing; pointing `XDG_CACHE_HOME` at a writable folder works around it.

## Enroll a host

The state directory is `~/Library/Application Support/agent-harness` on macOS, `${XDG_STATE_HOME:-$HOME/.local/state}/agent-harness` on Linux and `%LOCALAPPDATA%\agent-harness` on Windows. Keep `bindings.json`, forge identities, installation receipts and provider account files out of Git.

### Native bindings

From the clone, leave off `--write` to print the JSON. Check the paths against the active providers, then write the private `bindings.json`.

```sh
python3 scripts/bootstrap_bindings.py \
  --native claude --native codex --native antigravity --write
```

Select only the providers you use. If the effective provider home differs from the default, pass `--claude-home`, `--codex-home` or `--antigravity-home`. Guidance files are `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md` and `~/.gemini/AGENTS.md`. Skills folders are `~/.claude/skills`, `~/.agents/skills` (Codex) and `~/.gemini/config/skills`; T3's Claude, Codex and Antigravity read the same folders.

### T3 bindings

Start the T3 server and complete the provider sign-ins first.

- Settings file: `$HOME/.t3/userdata/settings.json` by default, or the file in the server's custom data directory. Provider instance IDs are in `providerInstances` there or in the server's provider diagnostics; `claudeAgent` and `codex` are the defaults when entries are omitted.
- Antigravity profile: `providers/antigravity/<64-character-profile-id>` below the T3 data directory, for the authenticated instance. If several exist, inspect the active provider. Leave the flag out until you know which one.

T3 can link the profile's `AGENTS.md` to a shared native guide, and the bootstrap stops at such a link. Confirm the backing file and its consumers, then either turn the link into a regular private file (at an idle provider boundary, keeping the content and the native backing file) and rerun the preview, or keep the link and review an explicit binding that declares the same backing file on every consumer.

This creates native and T3 bindings together on a new host. Replace the profile path with the observed one, and omit a provider's options if that route is unavailable.

```sh
T3_ANTIGRAVITY_PROFILE='/absolute/path/to/providers/antigravity/<observed-profile-id>'
python3 scripts/bootstrap_bindings.py \
  --native claude --native codex --native antigravity \
  --t3-settings "$HOME/.t3/userdata/settings.json" \
  --t3-claude-instance claudeAgent --t3-codex-instance codex \
  --t3-antigravity-profile "$T3_ANTIGRAVITY_PROFILE" --write
```

The bootstrap refuses to replace an existing binding file. Generate to stdout and merge only the observed changes, keeping existing IDs, paths, provider overrides, account roots and launch arguments. Record separate routes when provider homes or servers differ. Provider model defaults and native permissions stay as they are. To set T3's default model, pass `--t3-model INSTANCE MODEL` or add `t3_model_selection` to the `t3-defaults` route; otherwise none is set. For approved permissions, add the `settings` and `permission` fields from [the binding reference](adapters/README.md).

### Preview and apply

Managed edits to existing JSON or JSONC need the pinned parser. It lives in the state folder, and `harness.py` finds `<state>/installer-deps` itself, so no `PYTHONPATH` is needed.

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

python3 scripts/harness.py install --checkout "$PWD"
python3 scripts/harness.py install --checkout "$PWD" --apply
python3 scripts/harness.py status
```
Apply only after reviewing the preview, at a quiet boundary. The preview's `notes` list settings in shared files that were not applied because you or the provider already set them (see [docs/ownership.md](docs/ownership.md)). Catalogue lookup works without the parser.

## Verify the affected routes

Use an idle existing session, a metadata interface or a fresh session. A receipt records installed files; only the client shows what loads.

| Surface | Check guidance and skills | Effective autonomy |
| --- | --- | --- |
| Claude Code | `/context all` lists startup memory paths. `/skills` shows local and account-synced skills separately. | Native Auto where the account supports it, otherwise the native supervised default. |
| Codex | Check the effective `AGENTS.md`. App-server `skills/list` lists every installed skill; the model's own list shows only the visible ones. | The native workspace permission profile and the reviewer setting for that version. |
| Antigravity | Native CLI `/context` lists detected system files. Keep the managed T3 profile separate from the standalone CLI account home. | Standalone CLI sandbox and review settings are authoritative. Use T3 Auto when verified, or select Supervised. The harness rejects the ACP permission overlay because it failed to enforce an exact deny. |
| T3 | Check the full managed set in the provider's `$` picker. Refresh an idle provider session and keep the conversation. | Check the provider's actual Auto or Supervised mode and device approval settings. Defaults and existing thread settings can differ. |
Each native runtime enforces its own sandbox and approval controls. [Provider permission details](adapters/README.md#provider-bindings)

## After a T3 update

Use T3's own updater. Headless: `t3 update <version> --yes` installs that version and restarts the background service. Desktop: Check for Updates in the app menu, then confirm the restart. Make sure no thread is running, since the restart interrupts it.

T3 updates replace T3's app and server, not the user-level files the harness writes. The bindings rely on T3's Claude sessions loading the user-level Claude settings, `CLAUDE.md` and `~/.claude/skills`, and T3's Codex sessions using `~/.codex` as home. After updating, run `python3 scripts/verify_install.py` on each host (read-only; it should end with `OK`). Then open one new Claude thread and one new Codex thread and check:

- the Claude transcript lists `~/.claude/CLAUDE.md` in its loaded memory, and `$` lists the managed skills with core descriptions;
- the Codex thread follows `~/.codex/AGENTS.md`, and `$` lists the managed skills;
- titles are generated (T3 owns the title model; set it in T3's settings).

## Use a specific forge account

Install `gh` and `glab` only for the forges you use. Sign in with `gh auth login --hostname github.com` and `glab auth login --hostname "$GITLAB_HOST"` (set `GITLAB_HOST` to the authorized host). Check an existing login with `gh auth status` or `glab auth status --hostname "$GITLAB_HOST"`. Leave identities in their native stores and pick one per project. [GitHub CLI](https://cli.github.com/manual/gh_auth_login) · [GitLab CLI](https://docs.gitlab.com/cli/auth/login/)

Use the helper for GitHub or GitLab API requests, with an existing username and host. A delegated worker gets the same account, host and action authority.

```sh
python3 scripts/harness.py forge --client gh --host github.com --account example-user -- user
python3 scripts/harness.py forge --client glab --host gitlab.example.org --account example-user -- 'projects/team%2Fexample'
```

For a recurring project, add a binding to `forge-accounts.json` in the state directory. It holds usernames and hostnames only; credentials stay in the native store. Keep it private and local.

```json
{
  "projects": {
    "example": {"client": "gh", "host": "github.com", "account": "example-user"}
  }
}
```

```sh
python3 scripts/harness.py forge --project example -- 'repos/example-org/example'
```

- The helper reads an existing credential, checks the username through the host's `user` endpoint, and passes the credential only to the scoped native API subprocesses. A missing credential or identity mismatch stops the request.
- Use fully specified relative API endpoints. Flags: `--method`, `--field`, `--raw-field`, `--paginate`, and `--input -` for a JSON body on standard input, in any order around the one endpoint. Filter output in the caller (`| jq`); the helper redacts the credential.
- Request files (`@file`, `--input <path>`) and `--template` are refused, as are merge endpoints (use `safe-merge`, [below](#guard-pushes-and-merges)).
- Git fetch and push credentials and the commit author follow your Git configuration. GitHub CLI must support `auth token --user --no-refresh`. GitLab CLI keeps one credential per host, and the helper checks the selected username before use.

## Guard pushes and merges

Set `merge_guard` in `bindings.json` to turn this on; it is off without it. To turn it off, remove `merge_guard` from `bindings.json` and run `install --apply`; that removes the git pre-push hook, Claude's `permissions.deny` rules, Codex's `rules/agent-harness.rules` and Antigravity's guard hook. Two protections remain: the forge helper's built-in refusal of merge endpoints and mutations is always on, and Claude's `PreToolUse` command guard is controlled independently by `hooks` on the Claude route (enabled by default natively). Setting `"hooks": false` on that route removes Claude's command guard hook, and also disables its `SessionStart` compaction hook.

```json
{"merge_guard": {"git_config": "/home/you/.gitconfig", "git_hook": "auto"}}
```

It writes four things.

**1. A git pre-push hook for every repository.** It blocks any push that does not fast-forward (every force push, including `--force-with-lease`), deleting a remote branch, and any push to `main`, `master`, `dev`, `develop`, `prod` or `production`. `git_config` names the user-level git config that gets a marked `[include]` block pointing at files in `<state>/git-hooks/`.

- `git_hook: config` uses git's config-based hooks (`hook.<name>.event` and `.command`, git 2.54 or newer). It leaves `core.hooksPath` and each repository's own hooks alone, and also applies where a repository sets its own `core.hooksPath` (husky and similar).
- `git_hook: auto` (default) picks `config` on git 2.54 or newer. On older git it installs no git hook, and the preview says the command guard and deny rules are then the only push guard. Re-run the install after upgrading git.

**2. Rules in the tools that take them.** Claude gets `permissions.deny` entries; Codex gets `rules/agent-harness.rules` beside its `config.toml`. They cover `git push` with `--force`, `--force-with-lease`, `-f`, `--no-verify`, `--delete`, `--mirror`, combined short flags such as `-uf`, `+refspec` and `:branch` pushes, and pushes to a protected branch (also as `refs/heads/<name>`); `git -c` overrides of `core.hooksPath` or `hook.*`; `gh pr merge` and `glab mr merge`; and, in Claude only, `gh api` and `glab api` calls to a `/merge` endpoint (including `merge-async`) or naming a merge mutation.

The patterns see only the command line, not a GraphQL body. Codex prefix rules match literal words in order, so they cover a flag directly after `push` or after `origin`/`upstream`, not every position. They ask for approval on any `git -c` and have no rule for `gh api` or `glab api`. The command guard covers these gaps wherever it runs. Your own entries are kept. An enforced deny rule is written back on the next install, and `verify` reports it missing as a failure.

**3. The command guard** ([scripts/hooks/guard_commands.py](scripts/hooks/guard_commands.py)), a `PreToolUse` hook on Claude's `Bash` and `PowerShell` tools and T3's merge tool (matcher `Bash|PowerShell|mcp__t3-code__pull_request_merge`; PowerShell exists on Windows) and on Antigravity's `run_command`, plus Codex execpolicy rules for the plain forms. Antigravity gets it through a claimed entry in `~/.gemini/config/hooks.json` natively and a hooks-only `agent-harness` plugin in the T3 profile.

- It holds in every mode, T3 Full access included. It is the only push and merge block Antigravity has: T3 rewrites Antigravity's settings file (`<profile>/antigravity-acp/settings.json`) and answers its confirmations itself, so the harness writes no deny rules there and Antigravity's own allow and deny rules have no effect under T3.
- It checks every command word, not only the first: after `then`, `do`, `else`, `{`, `!`; past `sudo`, `env`, `timeout`, `nice`, `nohup`, `xargs`, `command`, `exec`, `time` and their options; after `find -exec`; and inside `sh|bash|zsh|dash -c`, `eval`, `cmd /c` and `pwsh|powershell -Command` strings.
- It refuses recursive forced deletes in any spelling: `rm -rf`, `Remove-Item`/`ri`/`rm` with `-Recurse` and `-Force` (case-insensitive, abbreviations such as `-r -fo`), `rd|rmdir /s`, `del|erase /s`, `find -delete`.
- It refuses `git reset --hard`, `git clean -f`, whole-tree `git checkout`/`git restore`, `git checkout -f`, `git switch -f` or `--discard-changes`, `git branch -D`, `git stash drop|clear`, `git remote add|set-url`, `gh repo fork|delete` and infrastructure `destroy`.
- It refuses a download piped into an interpreter (`sh`, `bash`, `python*`, `node`, `perl`, `ruby`, `pwsh`, `iex`), or run through `bash <(curl ...)` or `bash -c "$(curl ...)"`, and the push and merge commands above, with the same patterns as the Claude deny rules (`adapters/merge_guard.py`).
- In Claude it refuses T3's `pull_request_merge` tool outright; merge with `safe-merge`. Codex and Antigravity have no such hook for that tool here.
- It reads the command line, so quoted text that is not run (`echo 'rm -rf'`, `grep 'git reset --hard'`) stays allowed. It cannot see commands built at run time (`x=rm; $x -rf d`) or scripts it is asked to run.

**4. A refusal in the forge helper** (built in) for the merge endpoints (`.../merge`, `.../merge-async`, `repos/.../merges`, GitLab merge trains) and the GraphQL mutations `mergePullRequest`, `enablePullRequestAutoMerge`, `enqueuePullRequest`, `addPullRequestToMergeQueue`, `mergeBranch` and `mergeRequestAccept`, including in a body streamed with `--input -` (the helper reads it, JSON-escaped spellings included). `safe-merge` is the only caller allowed through.

The rules and the guard stop an agent from typing the command; the git hook stops the push itself. `git push --no-verify` skips the git hook, so the guard and the rules refuse it. `harness.py verify` checks what the install wrote. A harness entry you removed or changed is a `CHANGED BY YOU` note when the installer would leave your edit alone. A missing item the installer enforces is a `FAIL` with a hint to re-run the install: the Claude deny rules, the Claude guard hook entry, the git `[include]` block and the Antigravity guard hook entry. Another `include.path` added inside the harness block of the git config is moved below the block, where it keeps working. A hook added inside the Antigravity guard entry stops the install until you move it to its own entry.

### Merge with `safe-merge`

```sh
python3 scripts/harness.py safe-merge https://github.com/org/repo/pull/12 --project example
python3 scripts/harness.py safe-merge 12 --project example --repo org/repo --repo-dir ~/code/repo
python3 scripts/harness.py safe-merge https://gitlab.example.org/team/app/-/merge_requests/5 --project work --apply
```

It reads the project's forge account from `forge-accounts.json` (as `forge --project` does) and prints each check. Without `--apply` it only reports. With `--apply` it merges only when every check passes or was accepted (below), pins the merge to the reviewed head commit (`sha`), and never uses an admin override, auto-merge or a skipped pipeline. A bare number needs `--repo` or an `origin` remote on the selected host; `--repo-dir` only supplies that remote, and no other local clone is needed.

| Check | Passes when |
| --- | --- |
| `open` | the change is open and not a draft |
| `target-branch` | the target is not `dev`, `develop`, `prod` or `production`, unless `--allow-protected-target` is passed (only when the owner explicitly asked for that merge). `main` and `master` stay mergeable |
| `ci` | nothing failed or is pending, and at least one check ran and succeeded. GitHub: check runs plus the commit's combined status `state`, which covers every status, not only the first page. GitLab: the merge request's own current pipeline (`head_pipeline`), which must have tested the head commit or, for a merged-results pipeline, a merge commit whose parent is the head. An older green pipeline is never substituted. Skipped or neutral results alone are not a pass |
| `independent-review` | every `Author-model` line names a family different from the latest `Reviewed-by-model` line, families taken from the model labels in [config/roles.json](config/roles.json) |
| `reviewed-head` | the `head=` in that review line is the exact head commit being merged and `base=` is the branch it targets now, so a later commit or a retarget fails it; for later commits the detail shows the commits, lines and files changed since the review |
| `verdict` | the latest review line ends in `verdict=approve`; `verdict=block` or no verdict fails |

Record the review as a pull request comment, a submitted review body (not a dismissed one; a changes-requested one counts only for a `verdict=block` line) or a merge request note. Review lines in the description are ignored; `Author-model` lines may be in the description or a comment. The latest review line wins.

```
Author-model: Claude Opus 5.5
Reviewed-by-model: GPT-6.3 Astra; head=<full head commit sha>; base=<target branch>; verdict=<approve or block>
```

- List one `Author-model` line per model that wrote the change. A model string is placed in a family by its leading word (`Claude`, `GPT`, `Gemini`, or a provider name), so ids such as `claude-opus-5-5` work. An unknown model is refused.
- Pushing again, rebasing, amending or retargeting after the review fails `reviewed-head` but doesn't start another review: the report shows what changed (a rebase or retarget is named, not counted), and your "merge" covers it (`--accept reviewed-head`).
- A GitHub account that later submits changes-requested, or whose review is dismissed, loses its earlier approvals. On GitLab, a later system note from that account saying it unapproved or requested changes does the same. On both, its `verdict=block` lines stay. GitLab exposes no other withdrawal, so a reviewer who only edits or deletes their own note is not detected.
- A forge approval alone does not pass, because it carries no model family. Anyone who can comment can write a review line, so the check proves the process was followed, not who wrote the line.
- `--accept <check>` (repeatable) lets a failing `independent-review`, `reviewed-head` or `verdict` through, only for what the owner was told is missing and then said to merge, such as a same-family review they chose. It needs `--head <full sha>`, the commit they were shown, and is refused when the head differs. The report marks the check `accepted`, never passed. `open`, `target-branch` and `ci` can't be accepted, and an approval the forge requires still applies.

Just before the merge call, `safe-merge` re-reads the request and refuses if the target changed, is now protected (without the flag), the head moved, or the change closed. On GitHub the merge call also pins the expected head `sha`. A race remains between that re-read and the forge handling the merge: neither forge lets the call pin the base branch, so a maintainer retargeting in that window can still land the change on the new base. Branch protection on those branches for the merging identity is the only complete fix, and the harness does not set it up.

## Use T3

Choose the provider, model and effort before starting work, with Auto when verified for the route and otherwise Supervised. Confirm with an actual edit and test.

- Antigravity: refresh capabilities when a cold instance omits Auto, then select Auto explicitly (for an existing thread, apply it there and check the effective mode). Without native Auto, use explicit Supervised review and leave remaining approvals to the user.
- A Supervised ACP session can read files despite an exact deny in a permission overlay. Standalone Antigravity CLI permissions are a separate route. The command guard applies in every mode ([what it refuses](#guard-pushes-and-merges)).
- T3 native delegation carries the brief, patch and dirty inputs, host and authority. Use T3's PR actions and watcher for follow-up; publication and merge keep their approval requirements.

## Several machines

### Update

Run the update from the harness checkout on each named host, through its native shell or SSH, with `APPROVED_COMMIT` set to the full commit ID. Offline hosts stay pending. Each host needs a credential that can read the repository. On Windows, run the shell examples below in Git Bash (shipped with Git for Windows).

```sh
git fetch origin && git merge --ff-only "$APPROVED_COMMIT" &&
test "$(git rev-parse HEAD)" = "$APPROVED_COMMIT" &&
python3 scripts/harness.py install &&
python3 scripts/harness.py install --apply &&
python3 scripts/harness.py verify
```

If you have divergent local commits (such as a policy edit), `git merge --ff-only` fails and the chain stops; rebase or merge them onto `"$APPROVED_COMMIT"` yourself, then approve the reconciled revision (set `APPROVED_COMMIT` to that new commit ID) before retrying. If HEAD is already ahead of `"$APPROVED_COMMIT"`, the merge succeeds without moving HEAD and the `test` stops the chain; keep the local commits and decide which revision is intended before installing.

- `install` always stages committed `HEAD` from the checkout using that checkout's own installer. Keep the pinned parser path available if the change touches existing JSON or JSONC.
- Apply at a quiet task boundary. A diverging local edit to a target file is kept and its path reported.
- After changed startup guidance or settings, refresh affected native sessions at a quiet boundary, keep their conversations, and confirm the loaded guidance.
- T3 is not pinned. Update it only with the user's yes, then run [After a T3 update](#after-a-t3-update).
- The installer restores only files it owns. Recover project work and provider histories from your own backup into an isolated directory and bring back only what you need. Keep backups and keys outside Git.
- Compare with another host over SSH, read-only: `python3 scripts/harness.py verify --compare-hosts SSH_HOST`.
- **If an install broke or was interrupted:** `restore --apply` first recovers an interrupted install from `pending.json` (returning changed files to their earlier state, stopping on a local edit, and keeping `previous_revision`). When no install is pending, `restore` previews and `restore --apply` reinstalls `previous_revision` from the checkout's git history through the normal install path (keeping user edits as `install` does, and clearing `previous_revision` only when that reinstall completes). If no previous revision is recorded, run `git checkout <sha>` (fetching it first if needed) and then `python3 scripts/harness.py install --apply`. If the recorded commit is missing from the checkout, fetch it first (for example, `git fetch --unshallow` or `git fetch origin <sha>`) or use a checkout that contains it, then run `git checkout <sha>` and `python3 scripts/harness.py install --apply`.
- **To uninstall:** run `python3 scripts/harness.py uninstall` to preview, then `python3 scripts/harness.py uninstall --apply`. It recovers an interrupted install first (cleaning up harness state leftovers after a killed first install), removes release folders, skills, guards, marked blocks, claimed settings, and empty harness-created containers and folders. Edits inside installed skills are deleted by uninstall and by updates, so copy a skill out first. Your own skills, edited entries and blocks, pre-existing guard rules, replaced required settings, uncertain leftovers from older records, `bindings.json`, `forge-accounts.json`, `installer-deps`, and unrecognized state-folder files stay and are listed. If uninstall is interrupted, `installation.json` keeps the removal plan and kept report until `uninstall --apply` finishes it; `install` and `restore` refuse meanwhile. A state folder with neither `installation.json` nor `pending.json` is left untouched. Before reinstalling, move aside kept edited files or remove edited `BEGIN`/`END` blocks.

### Scoped update credential

If the default HTTPS credential fails and GitHub CLI has the intended account on that host, use it for this fetch only. Check that `origin` uses HTTPS on `github.com`, and set `FORGE_ACCOUNT` to the GitHub login that can read the repository. Run from the harness checkout.

```sh
scoped_harness_fetch() (
  set +x
  unset GH_TOKEN GITHUB_TOKEN GH_DEBUG GIT_TRACE GIT_TRACE_CURL GIT_CURL_VERBOSE
  PATH="$HOME/.local/bin:$PATH"
  export PATH
  : "${FORGE_ACCOUNT:?Set the authorized GitHub login}"
  credential=$(gh auth token --hostname github.com --user "$FORGE_ACCOUNT") || exit
  test -n "$credential" || exit 1
  export GH_TOKEN="$credential" GIT_TERMINAL_PROMPT=0
  export GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=credential.helper GIT_CONFIG_VALUE_0=
  export GIT_CONFIG_KEY_1=credential.helper GIT_CONFIG_VALUE_1='!gh auth git-credential'
  git fetch origin
)

scoped_harness_fetch &&
git merge --ff-only "$APPROVED_COMMIT" &&
test "$(git rev-parse HEAD)" = "$APPROVED_COMMIT" &&
python3 scripts/harness.py install &&
python3 scripts/harness.py install --apply &&
python3 scripts/harness.py verify
```

If the fast-forward fails because of divergent local commits, reconcile them onto `"$APPROVED_COMMIT"` as above and approve the reconciled revision (set `APPROVED_COMMIT` to that new commit ID) before retrying.

For an offline host, a verified Git bundle can carry the pinned commit: check its full commit ID, keep the durable origin and branch, and run `install` from that checkout.

### Remote use with T3 Connect

- Enable T3 Connect in Settings → Sharing & access. Headless host: run `t3 up --connect --no-lan --headless` when setting up the service, which then runs as a user service. Desktop host: the T3 app is the server, so keep it running. Complete native sign-in, enable Require approval for new devices and review existing grants. On a phone or other client, sign in to the same T3 account, select the host, compare the waiting code and approve once. Test revocation with a temporary device. The host must stay awake and reachable; remote tasks stay on it after you disconnect.
- To preview a host's localhost page, open the thread's right panel → Browser in the desktop app and enter the URL. It uses the private preview tunnel, and localhost stays on the host. Port forwarding is also in the Servers list and the Forwarded ports command; stop forwards after use. On a phone, use Open on this device.
- Agent-owned streamed browsers on Linux hosts with AppArmor need T3's administrator setup, because AppArmor blocks their sandbox. Run the exact `sudo t3 browser setup` command the host reports. The desktop preview works without it. Do not disable the sandbox.
