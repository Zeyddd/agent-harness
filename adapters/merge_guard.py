"""Push and merge guard: git hook files, the shared command patterns and per-tool rules."""

from __future__ import annotations

import json
import os
import re
import subprocess
import shlex
from pathlib import Path

from .settings import BindingError

GIT_CONFIG_BLOCK = ("# BEGIN agent-harness git guard", "# END agent-harness git guard")
GUARD_NAME = "agent-harness-pre-push-guard"
CONFIG_HOOK_MIN_GIT = (2, 54)
PUSH_PROTECTED = ("main", "master", "dev", "develop", "prod", "production")
MERGE_PROTECTED = ("dev", "develop", "prod", "production")

GUARD_SCRIPT = f"""#!/bin/sh
zero_only() {{ case "$1" in *[!0]*) return 1;; esac; return 0; }}
status=0
while read -r local_ref local_sha remote_ref remote_sha; do
  case "$remote_ref" in
    {"|".join(f"refs/heads/{name}" for name in PUSH_PROTECTED)})
      echo "agent-harness: pushing to ${{remote_ref#refs/heads/}} is blocked; open a pull request instead ($remote_ref)" >&2
      status=1
      continue;;
  esac
  if zero_only "$local_sha"; then
    case "$remote_ref" in
      refs/heads/*)
        echo "agent-harness: deleting the remote branch $remote_ref is blocked" >&2
        status=1;;
    esac
    continue
  fi
  zero_only "$remote_sha" && continue
  if ! git cat-file -e "$remote_sha^{{commit}}" 2>/dev/null \\
      || ! git merge-base --is-ancestor "$remote_sha" "$local_sha" 2>/dev/null; then
    echo "agent-harness: $remote_ref would not fast-forward (a force push); fetch and integrate instead" >&2
    status=1
  fi
done
exit $status
"""

PUSH_PREFIXES = ("git push", "git * push")
_COMBINED = "uvnqfd46"
PUSH_TAILS = (
    "*--force*", "*--no-verify*", "*--delete*", "*--mirror*",
    "-f*", "* -f*", "-d*", "* -d*",
    *(f"{lead}-{letter}{flag}*" for letter in _COMBINED for flag in "fd" for lead in ("", "* ")),
    "+*", "* +*", ":*", "* :*",
    *(pattern for name in PUSH_PROTECTED for pattern in (
        f"* {name}", f"* {name} *", f"*:{name}", f"*:{name} *", f"*+{name}", f"*+{name} *",
        f"* refs/heads/{name}", f"* refs/heads/{name} *", f"*:refs/heads/{name}", f"*:refs/heads/{name} *")),
)
GIT_CONFIG_OVERRIDES = (
    "git -c *hooksPath*", "git -c *hook.*", "git * -c *hooksPath*", "git * -c *hook.*",
    "git --config-env*hooksPath*", "git --config-env*hook.*", "git * --config-env*hooksPath*",
    "git * --config-env*hook.*",
)
MERGE_COMMANDS = ("gh pr merge", "gh * pr merge", "glab mr merge", "glab * mr merge")
MERGE_MUTATIONS = ("mergePullRequest", "enablePullRequestAutoMerge", "addPullRequestToMergeQueue",
                   "enqueuePullRequest", "mergeBranch", "mergeRequestAccept")
MERGE_ENDPOINT = re.compile(
    r"(^|/)((pulls|merge_requests)/[^/]+/merge(-async)?|repos/[^/]+/[^/]+/merges|merge_trains/merge_requests/[^/]+)$")
MERGE_API = tuple(
    f"{client} {middle}api {tail}" for client in ("gh", "glab") for middle in ("", "* ")
    for tail in ("*/merge", "*/merge *", "*/merge-async", "*/merge-async *", "*/merges", "*/merges *",
                 "*merge_trains*", *(f"*{name}*" for name in MERGE_MUTATIONS)))


def shell_patterns() -> list[str]:
    """Glob patterns for shell commands the harness refuses: unsafe pushes and forge merges."""
    patterns = [f"{prefix} {tail}" for prefix in PUSH_PREFIXES for tail in PUSH_TAILS]
    patterns.extend(GIT_CONFIG_OVERRIDES)
    patterns.extend(MERGE_COMMANDS)
    patterns.extend(f"{command} *" for command in MERGE_COMMANDS)
    patterns.extend(MERGE_API)
    return patterns


def claude_rules() -> list[str]:
    """Claude Code reads a rule ending in `:*` as old prefix syntax, so a literal colon there never matches;
    `:**` keeps the colon literal (https://code.claude.com/docs/en/permissions#wildcard-patterns)."""
    return [f"Bash({pattern[:-1] + '**' if pattern.endswith(':*') else pattern})" for pattern in shell_patterns()]


_FORCE_FLAGS = ["--force", "--force-with-lease", "--force-if-includes", "-f", "--no-verify",
                "--delete", "-d", "--mirror"]
_REMOTES = ["origin", "upstream"]
_PROTECTED_REFS = [ref for name in PUSH_PROTECTED for ref in (
    name, f"HEAD:{name}", f"HEAD:refs/heads/{name}", f":{name}", f"+{name}", f"+HEAD:{name}")]


def _rule(pattern: list, reason: str, match: list[list[str]], not_match: list[list[str]],
          decision: str = "forbidden") -> str:
    return (
        "prefix_rule(\n"
        f"    pattern = {json.dumps(pattern)},\n"
        f'    decision = "{decision}",\n'
        f"    justification = {json.dumps(reason)},\n"
        f"    match = {json.dumps(match)},\n"
        f"    not_match = {json.dumps(not_match)},\n"
        ")\n"
    )


_RM_FLAGS = ["-rf", "-fr", "-Rf", "-fR", "-rfv", "-frv", "-vrf", "-vfr", "-rRf"]


def destructive_codex_rules() -> list[str]:
    """The commands guard_commands.py refuses, as far as prefix rules can say it (first arguments only)."""
    ask = "This destroys work or widens access, so the harness blocks it; ask the user."
    return [
        _rule(["rm", _RM_FLAGS], ask, [["rm", "-rf", "build"]], [["rm", "-r", "build"], ["rm", "-f", "a"]]),
        _rule(["rm", ["-r", "-R", "--recursive"], ["-f", "--force"]], ask, [["rm", "-r", "-f", "x"]], [["rm", "-r", "x"]]),
        _rule(["rm", ["-f", "--force"], ["-r", "-R", "--recursive"]], ask, [["rm", "-f", "-r", "x"]], [["rm", "-f", "x"]]),
        _rule(["git", "reset", "--hard"], ask, [["git", "reset", "--hard"]], [["git", "reset", "--soft", "HEAD^"]]),
        _rule(["git", "clean", ["-f", "-fd", "-df", "-fdx", "-dfx", "-xdf", "-xfd", "-fx", "-xf", "--force"]], ask,
              [["git", "clean", "-fdx"]], [["git", "clean", "-n"]]),
        *(_rule(["git", command, *lead, [".", "./", ":/"]], ask, [["git", command, *lead, "."]],
                [["git", command, *lead, "a.py"]])
          for command in ("checkout", "restore") for lead in ([], ["--"])),
        _rule(["git", "stash", ["drop", "clear"]], ask, [["git", "stash", "drop"]], [["git", "stash", "list"]]),
        _rule(["git", "remote", ["add", "set-url"]], ask, [["git", "remote", "add", "x", "u"]], [["git", "remote", "-v"]]),
        _rule(["gh", "repo", ["fork", "delete"]], ask, [["gh", "repo", "fork", "a/b"]], [["gh", "repo", "view"]]),
        _rule([["terraform", "pulumi", "cdk", "terragrunt"], "destroy"], ask, [["terraform", "destroy"]],
              [["terraform", "plan"]]),
    ]


def codex_rules() -> str:
    """Codex execpolicy rules. Prefix rules cannot match a flag at an arbitrary position."""
    unsafe = "Force pushes and hook bypasses are blocked by the harness; push normally or open a pull request."
    protected = "Pushing to a protected branch is blocked by the harness; open a pull request."
    merge = "Merges go through `harness.py safe-merge`, which checks CI and an independent review."
    safe = [["git", "push", "origin", "feature"], ["git", "push"]]
    parts = [
        _rule(["git", "push", _FORCE_FLAGS], unsafe, [["git", "push", "--force"]], safe),
        _rule(["git", "push", _REMOTES, _FORCE_FLAGS], unsafe, [["git", "push", "origin", "-f"]], safe),
        _rule(["git", "push", _REMOTES, _PROTECTED_REFS], protected, [["git", "push", "origin", "dev"]], safe),
        _rule(["git", "push", ["-u", "--set-upstream"], _REMOTES, _PROTECTED_REFS], protected,
              [["git", "push", "-u", "origin", "dev"]], safe),
        _rule(["git", "-c"], "A git -c override can switch off the harness push guard; approve it only if you intend that.",
              [["git", "-c", "core.hooksPath=/dev/null", "push"]], [["git", "push"]], decision="prompt"),
        _rule(["gh", "pr", "merge"], merge, [["gh", "pr", "merge", "12"]], [["gh", "pr", "view"]]),
        _rule(["glab", "mr", "merge"], merge, [["glab", "mr", "merge", "12"]], [["glab", "mr", "view"]]),
        *destructive_codex_rules(),
    ]
    return "\n".join(parts)


def git_version(executable: str = "git") -> tuple[int, int] | None:
    try:
        text = subprocess.run([executable, "--version"], capture_output=True, text=True,
                              timeout=10, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = re.search(r"(\d+)\.(\d+)", text)
    return (int(found.group(1)), int(found.group(2))) if found else None


def hook_mode(option: object) -> str:
    """Pick `config` (hook.<name>.command, git 2.54+) or `off` (no git hook)."""
    if option == "config":
        return option
    if option not in (None, "auto"):
        raise BindingError("merge_guard.git_hook must be auto or config")
    version = git_version()
    return "config" if version is not None and version >= CONFIG_HOOK_MIN_GIT else "off"


def quoted(value: str) -> str:
    if any(char in value for char in "\"\\\n\r") or (os.name != "nt" and "'" in value):
        raise BindingError(f"the git guard path {value!r} contains a quote, backslash or newline")
    return f'"{value}"'


def included_config(guard_path: str) -> str:
    if os.name == "nt":
        command = shlex.quote(_plain(guard_path)).replace('"', '\\"')
        return f'[hook "{GUARD_NAME}"]\n\tevent = pre-push\n\tcommand = "{command}"\n'
    return (f'[hook "{GUARD_NAME}"]\n\tevent = pre-push\n'
            f"\tcommand = \"'{_plain(guard_path)}'\"\n")


def guard_files(base: Path) -> list[tuple[Path, str, int]]:
    """Every file the guard installs under `base`, as (path, content, mode)."""
    guard = base / GUARD_NAME
    return [(guard, GUARD_SCRIPT, 0o755), (base / "gitconfig", included_config(guard.as_posix()), 0o644)]


def _plain(value: str) -> str:
    quoted(value)
    return value
