# Agent harness

This repo installs one shared setup (policy, pstack workflow, skills, safety rules) into T3, Claude Code, Codex and Antigravity. [README.md](README.md) is the overview; [OPERATING.md](OPERATING.md) is the detailed reference this file points into.

## Set up or update this machine

Use this when the user asks to set up, update or repair this machine. The target is the same on macOS, Linux and Windows: the tools the user chooses (one or more) installed and signed in, the harness installed into each, no leftovers from an older harness, and, if they want it, the right Git account per project. Work through the steps in order and keep a short log of what you found and did.

### 1. Take stock (read-only)

- OS and CPU (`uname -s`, `uname -m`; on Windows `[System.Environment]::OSVersion`, `$env:PROCESSOR_ARCHITECTURE`), shell, and whether this is a desktop or a headless server. Versions on `PATH`: `python3` (Windows: `py -3` or `python`; 3.12 or newer), `git`, `claude`, `codex`, `agy`, `t3` or the T3 desktop app, and `gh`, `node` if relevant.
- The harness state folder and what it holds:
  - macOS: `~/Library/Application Support/agent-harness`
  - Linux: `${XDG_STATE_HOME:-~/.local/state}/agent-harness`
  - Windows: `%LOCALAPPDATA%\agent-harness`
- Older harness traces: another clone of this repo, a state folder whose `active` link points at a missing release, and harness-written files in `~/.claude`, `~/.codex`, `~/.gemini` that `python3 scripts/harness.py status` does not list as owned.
- `git status` here: the user's own local commits (such as a policy edit) are fine. Stop only for uncommitted changes to tracked files: the installer uses committed files only, so ask the user to commit them. To keep edits across machines, suggest a fork; changing a remote URL is blocked by the command guard, so the user runs that one command (`git remote set-url origin <fork URL>`).

### 2. Ask once

Give the user one list and get one answer:

- which tools to set up (Claude Code, Codex, Antigravity CLI, T3 Code; one or more), and which models they have for each role in `config/roles.json` (offer to update their copy; if they skip it, helpers use the session's model), and, if T3 is chosen, which model new T3 chats start with (pass it with `--t3-model`; if they skip it, T3 keeps its own default);
- each missing prerequisite or chosen tool you will install, and from which official source (table below);
- each old harness item you propose to delete, with its path and size;
- on Windows, the installer uses directory junctions for skills and releases, so Developer Mode is not required.

Install and delete only what the answer approves.

### 3. Install what is missing

Use each tool's official instructions as they are today; installers change, so read the linked page rather than reusing an old command. Prefer the OS package tool when the official page offers it (Homebrew on macOS, apt on Linux, winget on Windows).

| Tool | Official source | Notes |
|---|---|---|
| Python 3.12+, git | python.org, git-scm.com, or the package tool | git 2.54+ enables the config-based push guard |
| GitHub CLI `gh` | https://cli.github.com | optional: account checks, `forge`, `watch-prs` |
| Node LTS | https://nodejs.org | optional: only if a chosen installer needs npm |
| Playwright CLI (optional) | https://github.com/microsoft/playwright-cli | `npm install -g @playwright/cli@0.1.26`, then a Chromium browser; the `playwright-cli` skill drives it |
| T3 Code (optional) | https://github.com/pingdotgg/t3code/releases | current Nightly, then the checks in [After a T3 update](OPERATING.md#after-a-t3-update). Desktop app on macOS and Windows; headless CLI on a Linux server |
| Claude Code | https://code.claude.com/docs/en/quickstart | native installer |
| Codex CLI | https://developers.openai.com/codex/cli/ | |
| Antigravity CLI (`agy`) | https://antigravity.google/docs/cli/getting-started | |

Install only the chosen tools. Then stop for sign-ins. The user signs in to each chosen tool and, if used, runs `gh auth login` for each GitHub account they use. Never type a password or token yourself. Check each with its status command (`claude auth status`, `codex login status`, `gh auth status`, and so on).

### 4. Remove the old harness

For an existing install recorded in `<state>/installation.json`, preview with `python3 scripts/harness.py uninstall` and apply with `python3 scripts/harness.py uninstall --apply`. Delete any remaining older harness items only if approved in step 2; `uninstall` leaves unrecognized files and user state files (`bindings.json`, `forge-accounts.json`) in place and lists them. `python3 scripts/harness.py restore` only recovers an interrupted install or reinstalls the previous revision; it does not remove a first install.

### 5. Install the harness

From this checkout, following [Enroll a host](OPERATING.md#enroll-a-host) and [Preview and apply](OPERATING.md#preview-and-apply):

1. Install the installer's parser into the state folder: `python3 -m pip install --target "<state>/installer-deps" -r adapters/requirements-jsonc.txt`. `harness.py` finds it by itself.
2. Host settings: run `python3 scripts/bootstrap_bindings.py` with a `--native` option for each chosen tool (`claude`, `codex`, `antigravity`) without `--write`, check the paths, then add `--write`. If `bindings.json` already exists, merge only the observed changes. Add the T3 options once T3 is running and signed in ([T3 bindings](OPERATING.md#t3-bindings)). Optionally set `merge_guard` as in [Guard pushes and merges](OPERATING.md#guard-pushes-and-merges). Set `git_config` to the user-level git config (on Windows, `%USERPROFILE%\.gitconfig`); the git hook needs git 2.54 or newer, and with older git only the command guard hooks and tool rules install.
3. `python3 scripts/harness.py install --checkout "$PWD"` to preview. Read the plan and its `notes`. Apply with `--apply` while no agent session on this machine is mid-task. To update later: `git pull --ff-only && python3 scripts/harness.py install --apply` from the checkout (on Windows, run this in Git Bash, shipped with Git for Windows; local commits are kept, and if the pull fails on divergent commits, rebase or merge them first, then retry).

### 6. Set up Git accounts (optional)

If the user wants it, ask which GitHub (or GitLab) account each project folder uses. For each folder that does not use the default `gh` account:

- add a `forge-accounts.json` entry in the state folder for every project folder they name, the default account included, because `watch-prs` and `safe-merge` need one ([format](OPERATING.md#use-a-specific-forge-account));
- add a git rule so plain `git fetch`/`git push` there use that account without switching the active `gh` account: in the global git config, `[includeIf "gitdir/i:<folder>/"] path = <file>`, where `<file>` sets `credential.https://github.com.username` and a helper that returns `gh auth token --user <account>`. On Windows use forward slashes in `<folder>`.

Never switch the active `gh` account, and never print a token.

### 7. Prove it works

The job is done only when all of these pass; report each result:

- `python3 scripts/harness.py verify` ends with `OK`;
- a new session in each chosen tool shows the harness guidance and skills ([how to check each](OPERATING.md#verify-the-affected-routes));
- if step 6 was done, `git ls-remote` succeeds in one repo per account.

Finish with a short report: what was installed, removed and configured, the check results, and anything left for the user. If a step failed because this repo is wrong for this OS, fix it here on a branch, run the tests, and tell the user it needs a push before other machines get it.

## Changing the harness

- Commit before installing; the installer only uses committed content. Push to GitHub before updating other machines.
- Tests: install the parser once (`python3 -m pip install -r adapters/requirements-jsonc.txt`, or put `<state>/installer-deps` on `PYTHONPATH`), then `python3 -m unittest discover -s tests` and `python3 -m unittest adapters.test_bindings` from the repo root.
- Never switch branches in a shared checkout; use `git worktree add`.
