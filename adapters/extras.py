"""Harness-managed helper settings: Claude helper agents, hooks, and Codex's secret filter."""

from __future__ import annotations

import shlex
import subprocess
from pathlib import Path
from typing import Any, Callable

from .settings import BindingError

SECRET_PATTERNS = ["*KEY*", "*TOKEN*", "*SECRET*", "*PASSWORD*", "*PASSWD*", "*CREDENTIAL*"]
EXPLORE_AGENT = """---
name: Explore
description: Fast read-only agent for searching and analyzing a codebase. Overrides the built-in Explore so exploration runs on Sonnet.
model: sonnet
tools: Read, Grep, Glob, LSP, WebFetch, WebSearch
omitClaudeMd: true
---

You search and analyze a codebase and report what you found. You cannot and must not change files.
Use glob and grep patterns to locate code, read the relevant files, and answer with file paths, line
numbers and a short explanation. Match the thoroughness the caller asks for (quick, medium or very thorough).
Use the web tools only to look up public documentation; never put repository content, paths or secrets in a query or URL.
"""
GUARD_MATCHER = "Bash|PowerShell|mcp__t3-code__pull_request_merge"


def _flag(route: dict[str, Any], name: str) -> bool:
    value = route.get(name, False)
    if not isinstance(value, bool):
        raise BindingError(f"{name} must be true or false")
    return value


def check_flags(route: dict[str, Any]) -> None:
    for name, provider in (("hooks", ("claude", "codex")), ("helper_agents", ("claude",)),
                           ("shell_env_filter", ("codex",))):
        if _flag(route, name) and route.get("provider") not in provider:
            raise BindingError(f"{route['id']}: {name} applies only to {' and '.join(provider)} routes")


def wanted(route: dict[str, Any]) -> bool:
    return any(route.get(name) is True for name in ("hooks", "helper_agents", "shell_env_filter"))


def script_command(python: Path, live: Path, name: str, *, cmd_exe: bool = False) -> str:
    """The hook command line; Antigravity on Windows hands it to cmd.exe, which does not understand POSIX quoting."""
    tokens = [str(python), str(live / "scripts" / "hooks" / name)]
    return subprocess.list2cmdline(tokens) if cmd_exe else shlex.join(tokens)


def claude_hook_entries(route: dict[str, Any], python: Path, live: Path) -> dict[str, list[dict[str, Any]]]:
    if not _flag(route, "hooks"):
        return {}
    def entry(matcher: str, script: str, **options: Any) -> dict[str, Any]:
        return {"matcher": matcher,
                "hooks": [{"type": "command", "command": script_command(python, live, script), **options}]}
    return {
        "SessionStart": [entry("compact", "compact_decisions.py", timeout=10)],
        "PreToolUse": [entry(GUARD_MATCHER, "guard_commands.py")],
    }


def claude_explore_agent(route: dict[str, Any], settings: Path, previous: dict[str, Any]) -> tuple[Path, str] | None:
    if not _flag(route, "helper_agents"):
        return None
    if settings.name != "settings.json":
        raise BindingError(f"{route['id']}: helper_agents needs Claude's user settings.json")
    target = settings.parent / "agents" / "Explore.md"
    if (target.exists() or target.is_symlink()) and str(target) not in previous:
        raise BindingError(f"{target} already exists but the harness did not create it; move it aside first")
    return target, EXPLORE_AGENT


def codex_lines(
    route: dict[str, Any], existing: dict[str, Any], location: Path, python: Path, live: Path,
    toml_value: Callable[[Any], str], notes: list[str],
) -> list[str]:
    lines = []
    if _flag(route, "hooks"):
        user_hooks = existing.get("hooks")
        if isinstance(user_hooks, dict) and "SessionStart" in user_hooks:
            notes.append(f"{location}: your own hooks settings are kept; the harness compaction hook was not added")
        else:
            hooks = [{"matcher": matcher,
                      "hooks": [{"type": "command", "command": script_command(python, live, script), "timeout": timeout}]}
                     for matcher, script, timeout in (("compact", "compact_decisions.py", 10),)]
            lines.append(f"hooks.SessionStart = {toml_value(hooks)}")
    if _flag(route, "shell_env_filter"):
        if "shell_environment_policy" in existing:
            notes.append(f"{location}: your own shell_environment_policy is kept; the harness secret filter was not added")
        else:
            lines.append("shell_environment_policy.ignore_default_excludes = false")
            lines.append(f"shell_environment_policy.exclude = {toml_value(SECRET_PATTERNS)}")
    return lines
