"""Merge a pull or merge request only when CI passed and an independent model approved the exact head commit, or the owner accepted what is missing."""

from __future__ import annotations

import contextlib
import io
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import quote, urlsplit

import forge
from adapters.merge_guard import MERGE_PROTECTED
PAGE = 100
GITHUB_COMPARE_FILES = 300
GITLAB_DIFF_FILES = 1000
REVIEW_LINE = re.compile(
    r"^[ \t]*Reviewed-by-model:[ \t]*(?P<model>[^;\n]+?)[ \t]*;[ \t]*head=(?P<head>[0-9a-f]{40,64})[ \t]*;[ \t]*base=(?P<base>[^\s;]+)[ \t]*(?:;[ \t]*verdict=[ \t]*(?P<verdict>[^\r\n]*?)[ \t]*)?\r?$",
    re.IGNORECASE | re.MULTILINE)
AUTHOR_LINE = re.compile(r"^[ \t]*Author-model:[ \t]*(?P<model>\S[^\n]*?)[ \t]*$", re.IGNORECASE | re.MULTILINE)
SKIPPED_RUNS = {"neutral", "skipped"}
ACCEPTABLE = ("independent-review", "reviewed-head", "verdict")
TRUSTED_REVIEW_STATES = {"APPROVED", "COMMENTED"}
PENDING_PIPELINES = {"created", "waiting_for_resource", "preparing", "pending", "running", "scheduled"}

Api = Callable[..., object]


class MergeRefused(ValueError):
    pass


@dataclass
class Change:
    """What the forge reports about one pull or merge request, in a forge-neutral form.

    `notes` holds comments and non-dismissed review bodies only; review lines are never read from `description`."""

    target_branch: str
    head_sha: str
    open: bool
    draft: bool
    description: str
    notes: list[str]
    ci: list[tuple[str, str]]
    head_branch: str = ""


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


def ci_check(ci: list[tuple[str, str]], head_sha: str) -> Check:
    outcomes = [outcome for _, outcome in ci]
    bad = [f"{name}: {outcome}" for name, outcome in ci if outcome in ("pending", "failed", "stale")]
    if not ci:
        return Check("ci", False, "no pipeline or checks reported for the head commit")
    if bad:
        return Check("ci", False, "; ".join(bad))
    if "passed" not in outcomes:
        return Check("ci", False, "no check actually ran and succeeded; skipped or neutral results alone are not a pass")
    return Check("ci", True, f"{outcomes.count('passed')} check(s) passed on {head_sha[:12]}")


def check_run_outcome(status: str, conclusion: str) -> str:
    if status != "completed":
        return "pending"
    if conclusion == "success":
        return "passed"
    return "skipped" if conclusion in SKIPPED_RUNS else "failed"


def combined_status_outcome(state: str) -> str:
    return "passed" if state == "success" else "pending" if state == "pending" else "failed"


class _Untrusted(Exception):
    pass


REWRITTEN = "the reviewed commit is no longer part of this branch (force-push or rebase)"


def _github_compare(api: Api, repo: str, reviewed: str, head: str) -> tuple[int, int, int, list[str]]:
    found = api("GET", f"repos/{repo}/compare/{reviewed}...{head}?per_page=1")
    if found["status"] != "ahead":
        raise _Untrusted(REWRITTEN)
    files = found["files"]
    if len(files) >= GITHUB_COMPARE_FILES:
        raise _Untrusted("the comparison is truncated")
    return (found["ahead_by"], sum(item["additions"] for item in files), sum(item["deletions"] for item in files),
            [item["filename"] for item in files])


def _gitlab_compare(api: Api, repo: str, reviewed: str, head: str) -> tuple[int, int, int, list[str]]:
    project = quote(repo, safe="")
    base = api("GET", f"projects/{project}/repository/merge_base?refs%5B%5D={reviewed}&refs%5B%5D={head}")
    if base["id"].lower() != reviewed:
        raise _Untrusted(REWRITTEN)
    found = api("GET", f"projects/{project}/repository/compare?from={reviewed}&to={head}")
    diffs = found["diffs"]
    if (found.get("compare_timeout") or len(diffs) >= GITLAB_DIFF_FILES
            or any(item.get("collapsed") or item.get("too_large") for item in diffs)):
        raise _Untrusted("the comparison is truncated")
    added = removed = 0
    for item in diffs:
        lines = item["diff"].split("\n")
        hunks = lines[next((n for n, line in enumerate(lines) if line.startswith("@@")), len(lines)):]
        added += sum(line.startswith("+") for line in hunks)
        removed += sum(line.startswith("-") for line in hunks)
    return len(found["commits"]), added, removed, [item["new_path"] for item in diffs]


def changes_since(api: Api, client: str, repo: str, reviewed: str, head: str) -> str:
    """What the head adds on top of the reviewed commit, or why that cannot be told."""
    try:
        compare = _github_compare if client == "gh" else _gitlab_compare
        commits, added, removed, files = compare(api, repo, reviewed, head)
    except _Untrusted as why:
        return f"cannot show what changed since the review: {why}"
    except (ValueError, KeyError, TypeError):
        return "cannot show what changed since the review: the comparison failed"
    return (f"{commits} commit{'' if commits == 1 else 's'} since the review (+{added} -{removed}): "
            f"{', '.join(files) or 'no files changed'}")


def evaluate(change: Change, resolve: Callable[[str], set[str]], allow_protected: bool = False,
             since: Callable[[str], str] | None = None) -> list[Check]:
    """Every rule the merge needs, each with its outcome; merge only when all are ok."""
    trusted = change.notes
    blocked = change.target_branch in MERGE_PROTECTED and not allow_protected
    checks = [
        Check("open", change.open and not change.draft,
              "open and ready" if change.open and not change.draft else "closed, merged or a draft"),
        Check("target-branch", not blocked,
              f"targets {change.target_branch}" if not blocked
              else f"targets {change.target_branch}, which is merged into only when the owner asks (--allow-protected-target)"),
    ]
    checks.append(ci_check(change.ci, change.head_sha))
    authors = [found["model"] for text in [change.description, *trusted] for found in AUTHOR_LINE.finditer(text)]
    reviews = [found for text in trusted for found in REVIEW_LINE.finditer(text)]
    if not authors or not reviews:
        missing = [name for name, hits in (("Author-model", authors), ("Reviewed-by-model in a review or comment", reviews))
                   if not hits]
        checks.append(Check("independent-review", False, f"missing line: {', '.join(missing)}"))
        checks.append(Check("reviewed-head", False, "no review line records the reviewed head commit"))
        checks.append(Check("verdict", False, "no review to take a verdict from"))
        return checks
    review = reviews[-1]
    author_families = {name: resolve(name) for name in authors}
    reviewer_families = resolve(review["model"])
    unknown = [name for name, found in author_families.items() if not found]
    if not reviewer_families:
        unknown = [review["model"]]
    shared = reviewer_families & set().union(*author_families.values())
    if unknown:
        checks.append(Check("independent-review", False,
                            f"cannot place {unknown[0]!r} in a model family from roles.json"))
    elif shared:
        checks.append(Check("independent-review", False,
                            f"an author and the reviewer are both {', '.join(sorted(shared))}; a different family must review"))
    else:
        checks.append(Check("independent-review", True,
                            f"{', '.join(authors)} reviewed by {review['model']} ({', '.join(sorted(reviewer_families))})"))
    reviewed = review["head"].lower()
    retargeted = f"the review was for base {review['base']} but the change now targets {change.target_branch}"
    if reviewed != change.head_sha.lower():
        changed = f"; {since(reviewed)}" if since else ""
        if review["base"] != change.target_branch:
            changed += f"; {retargeted}"
        checks.append(Check("reviewed-head", False,
                            f"the head is now {change.head_sha[:12]} but {reviewed[:12]} was reviewed{changed}"))
    elif review["base"] != change.target_branch:
        checks.append(Check("reviewed-head", False, retargeted))
    else:
        checks.append(Check("reviewed-head", True,
                            f"the review covers head {reviewed[:12]} on base {change.target_branch}"))
    said = (review["verdict"] or "").lower()
    checks.append(Check("verdict", said == "approve",
                        "the latest review approves" if said == "approve"
                        else "the latest review says block" if said == "block"
                        else f"the latest review says verdict={said}; only approve or block count" if said
                        else "the latest review line has no verdict=approve or verdict=block"))
    return checks


def _complete(items: list, what: str) -> list:
    if len(items) >= PAGE:
        raise MergeRefused(f"{what} has {PAGE} or more entries; the guard does not page, so it cannot see them all")
    return items


def _block_lines(body: str) -> str:
    """The review lines of a withdrawn body that still count: a block, or any verdict other than approve."""
    return "\n".join(found[0] for found in REVIEW_LINE.finditer(body)
                     if (found["verdict"] or "").lower() not in ("", "approve"))


def github_change(api: Api, repo: str, number: int) -> Change:
    pull = api("GET", f"repos/{repo}/pulls/{number}")
    head = pull["head"]["sha"]
    runs = api("GET", f"repos/{repo}/commits/{head}/check-runs?per_page={PAGE}")
    status = api("GET", f"repos/{repo}/commits/{head}/status?per_page={PAGE}")
    comments = api("GET", f"repos/{repo}/issues/{number}/comments?per_page={PAGE}")
    reviews = api("GET", f"repos/{repo}/pulls/{number}/reviews?per_page={PAGE}")
    ci = []
    for run in _complete(runs.get("check_runs", []), "the check-run list"):
        outcome = check_run_outcome(run.get("status"), run.get("conclusion"))
        ci.append((run.get("name", "check"), outcome))
    if status.get("total_count", len(status.get("statuses", []))) > 0:
        aggregate = status.get("state")
        ci.append(("combined commit status", combined_status_outcome(aggregate)))
    withdrawn: dict[str, str] = {}
    for item in _complete(reviews, "the review list"):
        login = (item.get("user") or {}).get("login", "")
        if item.get("state") in ("CHANGES_REQUESTED", "DISMISSED"):
            withdrawn[login] = max(withdrawn.get(login, ""), item.get("submitted_at") or "")
    dated = [(item.get("created_at") or "", (item.get("user") or {}).get("login", ""), item.get("body") or "")
             for item in _complete(comments, "the comment list")]
    dated += [(item.get("submitted_at") or "", (item.get("user") or {}).get("login", ""), item.get("body") or "")
              for item in reviews if item.get("state") in TRUSTED_REVIEW_STATES]
    dated = [(at, login, _block_lines(body) if login in withdrawn and withdrawn[login] >= at else body)
             for at, login, body in dated]
    dated += [(item.get("submitted_at") or "", (item.get("user") or {}).get("login", ""), _block_lines(item.get("body") or ""))
              for item in reviews if item.get("state") == "CHANGES_REQUESTED"]
    return Change(
        target_branch=pull["base"]["ref"], head_sha=head, open=pull.get("state") == "open",
        draft=bool(pull.get("draft")), description=pull.get("body") or "",
        notes=[body for _, _, body in sorted(dated, key=lambda entry: entry[0])], ci=ci,
        head_branch=pull["head"].get("ref", ""))


WITHDRAWN_NOTE = re.compile(r"^(unapproved|requested changes)", re.IGNORECASE)


def gitlab_pipeline_ci(api: Api, project: str, number: int, request: dict) -> list[tuple[str, str]]:
    head = request["sha"]
    pipeline = request.get("head_pipeline")
    if not pipeline:
        return []
    name, state, tested = f"pipeline {pipeline.get('id')}", pipeline.get("status"), (pipeline.get("sha") or "").lower()
    if tested != head.lower() and pipeline.get("ref") == f"refs/merge-requests/{number}/merge":
        commit = api("GET", f"projects/{project}/repository/commits/{tested}")
        if head.lower() in [parent.lower() for parent in commit.get("parent_ids", [])]:
            tested = head.lower()
    if tested != head.lower():
        return [(f"{name} tested {tested[:12] or 'another revision'}, not the head", "stale")]
    return [(name, "passed" if state == "success" else "pending" if state in PENDING_PIPELINES else
             "skipped" if state == "skipped" else "failed")]


def gitlab_change(api: Api, repo: str, number: int) -> Change:
    project = quote(repo, safe="")
    request = api("GET", f"projects/{project}/merge_requests/{number}")
    head = request["sha"]
    notes = api("GET", f"projects/{project}/merge_requests/{number}/notes?sort=asc&order_by=created_at&per_page={PAGE}")
    ci = gitlab_pipeline_ci(api, project, number, request)
    kept: list[tuple[str, str]] = []
    for note in _complete(notes, "the note list"):
        author = (note.get("author") or {}).get("username", "")
        if note.get("system"):
            if WITHDRAWN_NOTE.match((note.get("body") or "").strip()):
                kept = [(who, body if who != author else _block_lines(body)) for who, body in kept]
                kept = [entry for entry in kept if entry[0] != author or entry[1]]
            continue
        kept.append((author, note.get("body") or ""))
    return Change(
        target_branch=request["target_branch"], head_sha=head, open=request.get("state") == "opened",
        draft=bool(request.get("draft")), description=request.get("description") or "",
        notes=[body for _, body in kept], ci=ci, head_branch=request.get("source_branch", ""))


def parse_reference(reference: str, client: str, host: str, repo: str | None, remote: str | None) -> tuple[str, int]:
    """Return the repository path and number from a pull or merge request URL, or a number plus --repo or origin."""
    if reference.isdigit():
        found = repo or _repo_from_remote(remote, host)
        if not found:
            raise MergeRefused("a bare number needs --repo or an origin remote on the selected host")
        return found, int(reference)
    parts = urlsplit(reference)
    if parts.scheme != "https" or (parts.hostname or "").casefold() != host:
        raise MergeRefused(f"the reference must be an https URL on {host} or a number")
    pattern = (r"/(?P<repo>[^/]+/[^/]+)/pull/(?P<number>\d+)/?" if client == "gh"
               else r"/(?P<repo>.+?)/(?:-/)?merge_requests/(?P<number>\d+)/?")
    found = re.fullmatch(pattern, parts.path)
    if found is None:
        raise MergeRefused("the URL is not a pull request (GitHub) or merge request (GitLab) address")
    return found["repo"], int(found["number"])


def _repo_from_remote(remote: str | None, host: str) -> str | None:
    if not remote:
        return None
    found = re.fullmatch(r"(?:https?://(?:[^@/]+@)?|ssh://(?:[^@/]+@)?|[^@/]+@)(?P<host>[^/:]+)(?::\d+)?[:/](?P<path>.+?)(?:\.git)?/?", remote)
    if found is None or found["host"].casefold() != host:
        return None
    return found["path"]


def forge_api(client: str, host: str, account: str) -> Api:
    """A JSON caller over the harness forge helper, so every request runs under the selected account."""
    def call(method: str, endpoint: str, fields: dict[str, str] | None = None, *, merge: bool = False):
        arguments = ["-X", method, endpoint]
        for key, value in (fields or {}).items():
            arguments += ["-f", f"{key}={value}"]
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            code = forge.run_request(client, host, account, arguments, allow_merge=merge)
        if code:
            raise MergeRefused(f"{client} api {method} {endpoint.split('?')[0]} failed")
        text = captured.getvalue()
        return json.loads(text) if text.strip() else None

    return call


def _confirm_unchanged(api: Api, client: str, repo: str, number: int, change: Change, allow_protected: bool = False) -> None:
    """Re-read the request right before merging; a retarget or new commit since the checks is refused."""
    if client == "gh":
        now = api("GET", f"repos/{repo}/pulls/{number}")
        target, head, open_ = now["base"]["ref"], now["head"]["sha"], now.get("state") == "open"
    else:
        now = api("GET", f"projects/{quote(repo, safe='')}/merge_requests/{number}")
        target, head, open_ = now["target_branch"], now["sha"], now.get("state") == "opened"
    if (target in MERGE_PROTECTED and not allow_protected) or target != change.target_branch:
        raise MergeRefused(f"the target branch changed from {change.target_branch} to {target} since the checks; run again")
    if head.lower() != change.head_sha.lower() or not open_:
        raise MergeRefused("the head commit or open state changed since the checks; run again")


def merge(api: Api, client: str, repo: str, number: int, change: Change, method: str, allow_protected: bool = False) -> object:
    """Merge with the reviewed head pinned, so the forge refuses if the head moved; never forced or auto."""
    if client != "gh" and method not in ("default", "merge", "squash"):
        raise MergeRefused("GitLab merges here as default, merge or squash")
    _confirm_unchanged(api, client, repo, number, change, allow_protected)
    if client == "gh":
        fields = {"sha": change.head_sha}
        if method != "default":
            fields["merge_method"] = method
        return api("PUT", f"repos/{repo}/pulls/{number}/merge", fields, merge=True)
    fields = {"sha": change.head_sha}
    if method == "squash":
        fields["squash"] = "true"
    return api("PUT", f"projects/{quote(repo, safe='')}/merge_requests/{number}/merge", fields, merge=True)


def run(api: Api, client: str, repo: str, number: int, resolve: Callable[[str], set[str]],
        apply: bool, method: str = "default", allow_protected: bool = False,
        accept: tuple[str, ...] = (), head: str | None = None) -> tuple[dict, bool]:
    """Evaluate the change and merge it when `apply` is set and every check passed or was accepted.

    `head` is the commit the owner was shown; `accept` needs it so their yes cannot cover later commits.
    Returns the report and success."""
    refused = sorted(set(accept) - set(ACCEPTABLE))
    if refused:
        raise MergeRefused(f"{', '.join(refused)} cannot be accepted; only {', '.join(ACCEPTABLE)}")
    if accept and not head:
        raise MergeRefused("--accept needs --head with the full sha of the commit the owner was shown")
    change = (github_change if client == "gh" else gitlab_change)(api, repo, number)
    if head and head.lower() != change.head_sha.lower():
        raise MergeRefused(f"the head is {change.head_sha}, not the --head {head}; show the owner what changed and ask again")
    checks = evaluate(change, resolve, allow_protected,
                      lambda reviewed: changes_since(api, client, repo, reviewed, change.head_sha))
    accepted = {c.name for c in checks if not c.ok and c.name in accept}
    ready = all(c.ok or c.name in accepted for c in checks)
    report = {
        "change": f"{repo}#{number}", "target_branch": change.target_branch, "head": change.head_sha,
        "checks": [{"name": c.name, "ok": c.ok, "detail": c.detail} | ({"accepted": True} if c.name in accepted else {})
                   for c in checks],
        "ready": ready, "merged": False, "head_branch": change.head_branch,
    }
    if ready and apply:
        merge(api, client, repo, number, change, method, allow_protected)
        report["merged"] = True
    return report, ready


def _git(path: str, *arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", path, *arguments], capture_output=True, encoding="utf-8", errors="replace", check=False)


CACHE_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}


def _is_cache(relative: str) -> bool:
    parts = relative.rstrip("/").split("/")
    return bool(CACHE_DIRS & set(parts[:-1])) or (relative.endswith("/") and parts[-1] in CACHE_DIRS)


def cleanup_worktree(repo_dir: str, branch: str, merged_head: str, repo: str, host: str) -> str:
    """After a merge, remove the linked worktree that has `branch` checked out, and the branch, only when nothing would be lost.

    The worktree must belong to `repo` on `host`, sit exactly at `merged_head`, and hold no ignored files except DECISIONS.md and Python or linter caches.
    Never forces, never touches the main checkout or another branch. Returns one line saying what happened."""
    if not branch:
        return ""
    listing = _git(repo_dir, "worktree", "list", "--porcelain").stdout.split("\n\n")
    entries = [dict(line.split(" ", 1) for line in block.splitlines() if " " in line) for block in listing if block.strip()]
    found = [entry for entry in entries[1:] if entry.get("branch") == f"refs/heads/{branch}"]
    if not found:
        return ""
    path = found[0]["worktree"]
    remote = _git(path, "remote", "get-url", "origin").stdout.strip()
    owner = _repo_from_remote(remote, host)
    if owner is None or owner.casefold() != repo.casefold():
        return f"kept worktree {path}: it belongs to {owner or 'a different repository'}, not {repo}"
    head = _git(path, "rev-parse", "HEAD").stdout.strip()
    if head != merged_head:
        return f"kept worktree {path}: its HEAD is {head[:12]}, not the merged commit {merged_head[:12]}"
    lines = [entry for entry in _git(path, "status", "--porcelain", "-z", "--ignored=matching", "--untracked-files=normal").stdout.split("\0") if entry]
    if any(not line.startswith("!!") for line in lines):
        return f"kept worktree {path}: it has uncommitted changes"
    ignored = [line[3:] for line in lines if line[3:] != "DECISIONS.md" and not _is_cache(line[3:])]
    if ignored:
        return f"kept worktree {path}: it has ignored files that would be deleted: {', '.join(ignored)}"
    if Path.cwd().resolve().is_relative_to(Path(path).resolve()):
        return f"kept worktree {path} and branch {branch}: you're inside it; remove it after leaving"
    removed = _git(repo_dir, "worktree", "remove", path)
    if removed.returncode:
        return f"kept worktree {path}: {removed.stderr.strip()}"
    deleted = _git(repo_dir, "branch", "-d", branch)
    if deleted.returncode:
        return f"removed worktree {path}; kept branch {branch}: {deleted.stderr.strip()}"
    return f"removed worktree {path} and branch {branch}"
