#!/usr/bin/env python3
"""Refuse shell commands that destroy work, widen access or push and merge unsafely, the ones Claude's Auto mode stops by default.

Reads a Claude Code PreToolUse payload (`tool_input.command` of the Bash or PowerShell tool, or T3's merge tool; blocks with exit 2)
or an Antigravity PreToolUse payload (`toolCall.args.CommandLine`; answers with a JSON decision on stdout).
List of what Auto stops: https://code.claude.com/docs/en/permission-modes
"""

from __future__ import annotations

import json
import re
import shlex
import sys
from fnmatch import fnmatchcase
from pathlib import Path

BREAKS = {"|", "||", "&&", ";", "&", "(", ")", ";;", "|&"}
KEYWORDS = {"then", "do", "else", "elif", "{", "}", "!", "if", "while", "until", "done", "fi"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
INTERPRETERS = SHELLS | {"python", "node", "perl", "ruby", "pwsh", "powershell", "iex", "source", "."}
PROGRAM_FLAGS = {"python": "cm", "node": "ep", "perl": "eE", "ruby": "e"}
DOWNLOADERS = {"curl", "wget", "iwr", "irm", "invoke-webrequest", "invoke-restmethod"}
WHOLE_TREE = {".", "./", ":/", "*", ":(top)"}
GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
DESTROY_TOOLS = {"terraform", "pulumi", "cdk", "terragrunt"}
LAUNCHER_VALUES = {
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U"}, "doas": {"-u", "-C"},
    "env": {"-u", "-C", "-S"}, "timeout": {"-s", "-k"}, "nice": {"-n"},
    "xargs": {"-I", "-n", "-L", "-P", "-s", "-E", "-d", "-a", "-l", "-i"},
    "nohup": set(), "time": set(), "command": set(), "exec": set(),
}
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
DOWNLOAD_SUBSTITUTION = re.compile(r"\s*\$\(\s*(curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod)\b", re.I)
MAX_DEPTH = 4
T3_MERGE_TOOL = "mcp__t3-code__pull_request_merge"
TEXT_BLOCK = re.compile(r"<<(-?)\s*(?:(['\"])([^'\"\n]+)\2|\\(\w+))")
TEXT_READERS = {"cat", "tee", "git", "gh", "glab", "python"}


def _merge_guard():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from adapters import merge_guard

    return merge_guard


def _git_operation(args: list[str]) -> str:
    """`git` plus its options before the subcommand, and `git push ...` when the subcommand is push."""
    index, leading = 0, ["git"]
    while index < len(args) and args[index].startswith("-"):
        step = 2 if args[index] in GIT_VALUE_OPTIONS else 1
        leading += args[index:index + step]
        index += step
    pushed = ["push", *args[index + 1:]] if args[index:index + 1] == ["push"] else []
    return " ".join(["git", *pushed]) + "\n" + " ".join(leading)


API_VALUE_OPTIONS = {"-X", "--method", "-f", "-F", "--raw-field", "--field", "--input", "-H", "--header", "-q", "--jq",
                     "-t", "--template", "--hostname", "-p", "--preview", "--cache", "-R", "--repo"}
API_FIELD_OPTIONS = ("-f", "-F", "--raw-field", "--field", "--input")


def _forge_merge(name: str, rest: list[str], guard) -> bool:
    """gh or glab merging a change: `pr|mr merge`, or an api call that mutates a merge endpoint or runs a merge mutation."""
    positional, skip = [], False
    for arg in rest:
        if skip:
            skip = False
        elif arg.startswith("-"):
            skip = arg in API_VALUE_OPTIONS
        else:
            positional.append(arg)
    if positional[:2] == [("pr" if name == "gh" else "mr"), "merge"]:
        return True
    if positional[:1] != ["api"]:
        return False
    method = next((rest[i + 1].upper() for i, arg in enumerate(rest[:-1]) if arg in ("-X", "--method")), None)
    method = method or next((arg.split("=", 1)[1].upper() for arg in rest if arg.startswith("--method=")), None)
    sends = any(arg.split("=", 1)[0] in API_FIELD_OPTIONS or (arg[:2] in ("-f", "-F") and len(arg) > 2) for arg in rest)
    if (method or ("POST" if sends else "GET")) in ("GET", "HEAD"):
        return False
    endpoint = positional[1].split("?")[0].lstrip("/") if len(positional) > 1 else ""
    return bool(guard.MERGE_ENDPOINT.search(endpoint)) or any(
        mutation in arg for mutation in guard.MERGE_MUTATIONS for arg in rest)


def _segments(command: str) -> list[tuple[list[str], str]]:
    """Each simple command's words and the operator that ends it; quoted text stays one word."""
    text = command.replace("$(", " $( ").replace("`", " $( ").replace("\n", " ; ")
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        tokens = text.split()
    result: list[tuple[list[str], str]] = []
    words: list[str] = []
    for token in tokens:
        if token in BREAKS:
            result.append((words, token))
            words = []
        else:
            words.append(token)
    result.append((words, ""))
    return result


def _name(word: str) -> str:
    name = re.split(r"[\\/]", word)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def _commands(words: list[str]) -> list[list[str]]:
    """The word lists that start a command: the segment itself and what follows each find -exec."""
    pieces, current = [], []
    for word in words:
        if word in ("-exec", "-execdir", "-ok"):
            pieces.append(current)
            current = []
        else:
            current.append(word)
    return pieces + [current]


def _resolve(words: list[str]) -> tuple[str, list[str]]:
    """The program a command really runs and its arguments, past keywords, assignments and launchers."""
    index = 0
    while index < len(words):
        word = words[index]
        if word in KEYWORDS or ASSIGNMENT.match(word):
            index += 1
            continue
        name = _name(word)
        if name not in LAUNCHER_VALUES:
            return name, words[index + 1:]
        index += 1
        while index < len(words):
            arg = words[index]
            if arg.startswith("-"):
                index += 2 if arg in LAUNCHER_VALUES[name] else 1
            elif ASSIGNMENT.match(arg) or (name == "timeout" and re.fullmatch(r"[\d.]+[smhd]?", arg)):
                index += 1
            else:
                break
    return "", []


def _rm(args: list[str]) -> bool:
    """rm, Remove-Item and its aliases: recursive and forced, in POSIX or PowerShell spelling."""
    recursive = force = False
    for arg in args:
        if arg == "--":
            break
        low = arg.lower()
        if arg == "--recursive" or (2 <= len(low) <= 8 and "-recurse".startswith(low)):
            recursive = True
        elif arg == "--force" or low == "-f" or (3 <= len(low) <= 6 and "-force".startswith(low)):
            force = True
        elif re.fullmatch(r"-[dfiIPrRvWx]+", arg):
            recursive |= "r" in arg or "R" in arg
            force |= "f" in arg
    return recursive and force


def _git(args: list[str]) -> str | None:
    index = 0
    while index < len(args) and args[index].startswith("-"):
        index += 2 if args[index] in GIT_VALUE_OPTIONS else 1
    if index >= len(args):
        return None
    command, rest = args[index], args[index + 1:]
    if command == "reset" and "--hard" in rest:
        return "git reset --hard discards uncommitted work; commit or stash first, or ask the user"
    dry = "-n" in rest or "--dry-run" in rest or any(re.fullmatch(r"-[A-Za-z]*n[A-Za-z]*", arg) for arg in rest)
    if command == "clean" and not dry and any(re.fullmatch(r"-[A-Za-z]*f[A-Za-z]*", arg) or arg == "--force" for arg in rest):
        return "git clean -f deletes untracked files; ask the user"
    staged_only = command == "restore" and ("--staged" in rest or "-S" in rest) and not (
        "--worktree" in rest or "-W" in rest)
    if command in ("checkout", "restore") and not staged_only and WHOLE_TREE & set(rest):
        return f"git {command} on the whole tree discards uncommitted changes; ask the user"
    forced = {"checkout": {"-f", "--force"}, "switch": {"-f", "--force", "--discard-changes"}}
    if forced.get(command, set()) & set(rest):
        return f"git {command} --force discards uncommitted changes; ask the user"
    if command == "branch" and "-D" in rest:
        return "git branch -D deletes a branch with unmerged commits; ask the user"
    if command == "stash" and rest[:1] in (["drop"], ["clear"]):
        return "dropping a stash loses work, and the stash list is shared by every worktree; ask the user"
    if command == "remote" and rest[:1] in (["add"], ["set-url"]):
        return "changing where pushes go needs the user's yes"
    return None


def _inner(name: str, rest: list[str]) -> str | None:
    """The command string a shell, eval, cmd or PowerShell runs from its argument."""
    if name in SHELLS:
        for index, arg in enumerate(rest[:-1]):
            if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", arg):
                return rest[index + 1]
    elif name == "eval":
        return " ".join(rest)
    elif name == "cmd":
        if rest[:1] and rest[0].lower() in ("/c", "/k"):
            return " ".join(rest[1:])
    elif name in ("pwsh", "powershell"):
        for index, arg in enumerate(rest):
            if len(arg) >= 2 and "-command".startswith(arg.lower()):
                return " ".join(rest[index + 1:])
    return None


def _without_redirects(args: list[str]) -> list[str]:
    kept: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif re.fullmatch(r"&?[<>]+[&|]?", arg):
            skip = True
            if kept and kept[-1].isdigit():
                kept.pop()
        else:
            kept.append(arg)
    return kept


def _language(name: str) -> str:
    return "python" if re.fullmatch(r"python[\d.]*", name) else name


def _only_read(line: str) -> bool:
    """The text block this line opens goes to programs that store or read it, through every pipe stage."""
    receiving = False
    for words, operator in _segments(line):
        receiving = receiving or any("<<" in word for word in words)
        if receiving and _language(_resolve(words)[0]) not in TEXT_READERS:
            return False
        if receiving and operator not in ("|", "|&"):
            return True
    return False


def _without_text_blocks(command: str) -> str:
    """The command without its quoted heredoc bodies that no shell runs: file contents, commit messages, Python code."""
    lines, kept, index = command.split("\n"), [], 0
    while index < len(lines):
        line = lines[index]
        kept.append(line)
        index += 1
        blocks = TEXT_BLOCK.findall(line)
        if len(blocks) == 1 and _only_read(line):
            dash, _, quoted, escaped = blocks[0]
            word = quoted or escaped
            end = next((i for i in range(index, len(lines))
                        if (lines[i].lstrip("\t") if dash else lines[i]) == word), None)
            index = index if end is None else end + 1
    return "\n".join(kept)


def _reads_stdin(name: str, args: list[str]) -> bool:
    """An interpreter that runs the program it reads from stdin, because its arguments name no script and no program text.
    A shell's `-c` string inherits that stdin, so the commands in it count too."""
    language = _language(name)
    if language not in INTERPRETERS:
        return False
    args = _without_redirects(args)
    if name == "iex":
        return True
    if name in ("pwsh", "powershell"):
        return not args or "-" in args
    inner = _inner(name, args) if name in SHELLS else None
    if inner is not None:
        return any(_reads_stdin(*_resolve(words)) for words, _ in _segments(inner))
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in ("-", "/dev/stdin"):
            return True
        elif not arg.startswith(("-", "+")):
            return False
        elif name in SHELLS:
            if re.fullmatch(r"-[A-Za-z]*s[A-Za-z]*", arg):
                return True
            skip = arg in ("--rcfile", "--init-file") or bool(re.fullmatch(r"[-+][A-Za-z]*[oO]", arg))
        elif arg.startswith(("--eval", "--print")):
            return False
        elif not arg.startswith("--") and any(flag in arg for flag in PROGRAM_FLAGS.get(language, "")):
            return False
    return True


def _runs_download(name: str, rest: list[str]) -> bool:
    """The program itself is a download: `sh -c "$(curl ...)"` or `bash <(curl ...)`, not a download used as data."""
    index = next((i for i, arg in enumerate(rest) if not arg.startswith("-")), len(rest))
    if rest[index:index + 1] == ["<("]:
        return _name(" ".join(rest[index + 1:index + 2])) in DOWNLOADERS
    text = _inner(name, rest) or " ".join(rest[index:index + 1])
    return bool(DOWNLOAD_SUBSTITUTION.match(text))


def _check(name: str, rest: list[str], depth: int) -> str | None:
    windows_delete = name in ("rd", "rmdir", "del", "erase") and any(arg.lower() == "/s" for arg in rest)
    if (name in ("rm", "ri", "remove-item", "rd", "rmdir", "del", "erase") and _rm(rest)) or windows_delete:
        return "recursive forced deletes (rm -rf, Remove-Item -Recurse -Force, rd /s, del /s) are blocked; delete named paths without -f, or ask the user"
    if name == "find" and "-delete" in rest:
        return "find -delete removes every match; list the matches first, or ask the user"
    if name == "git":
        found = _git(rest)
        if found:
            return found
    if name in DESTROY_TOOLS and "destroy" in rest:
        return f"{name} destroy tears down infrastructure; ask the user"
    if name == "gh" and rest[:2] in (["repo", "fork"], ["repo", "delete"]):
        return f"gh repo {rest[1]} needs the user's yes"
    if name in INTERPRETERS and _runs_download(name, rest):
        return "running a downloaded script unreviewed is blocked; download, read, then run it"
    if name in ("git", "gh", "glab"):
        guard = _merge_guard()
        blocked = _forge_merge(name, rest, guard) if name != "git" else any(
            fnmatchcase(line, pattern) for line in _git_operation(rest).split("\n") for pattern in guard.shell_patterns())
        if blocked:
            return "force pushes, hook bypasses, pushes to main, master, dev, develop, prod, production and forge merges are blocked; push normally, open a pull request, or use harness.py safe-merge"
    inner = _inner(name, rest)
    return problem(inner, depth + 1) if inner and depth < MAX_DEPTH else None


def problem(command: str, depth: int = 0) -> str | None:
    downloaded = False
    for words, operator in _segments(_without_text_blocks(command)):
        name, args = _resolve(words)
        if downloaded and _reads_stdin(name, args):
            return "piping a download into an interpreter that runs stdin as code is unreviewed; download, read, then run it"
        downloaded = operator in ("|", "|&") and (downloaded or name in DOWNLOADERS)
        for piece in _commands(words):
            name, rest = _resolve(piece)
            found = name and _check(name, rest, depth)
            if found:
                return found
    return None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(payload, dict):
        return 0
    call = payload.get("toolCall")
    antigravity = isinstance(call, dict)
    if antigravity:
        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        command = str(args.get("CommandLine", ""))
    else:
        data = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
        command = str(data.get("command", ""))
    try:
        if payload.get("tool_name") == T3_MERGE_TOOL:
            reason = "T3's merge tool skips the merge checks and is blocked; merge with harness.py safe-merge"
        else:
            reason = problem(command)
    except Exception as error:
        reason = f"the guard failed ({type(error).__name__}: {error}), so the command is blocked; fix the harness install"
    if antigravity:
        print(json.dumps({"decision": "deny", "reason": f"agent-harness: {reason}"} if reason else {"decision": "allow"}))
        return 0
    if reason:
        print(f"agent-harness: {reason}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
