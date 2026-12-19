from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import forge
import safe_merge

QUERY = """query($owner:String!,$name:String!,$number:Int!){viewer{login}
repository(owner:$owner,name:$name){pullRequest(number:$number){state isDraft reviewDecision mergeable mergeStateStatus
reviewThreads(first:100){nodes{isResolved}} comments(last:50){nodes{createdAt author{login}}}
reviews(last:50){nodes{submittedAt body author{login}}}
commits(last:1){nodes{commit{oid committedDate statusCheckRollup{contexts(first:100){nodes{__typename
... on CheckRun{name status conclusion} ... on StatusContext{context state}}}}}}}}}}"""


class Ref(NamedTuple):
    url: str
    client: str
    host: str
    repo: str
    number: int


def parse(url: str) -> Ref:
    parts = urlsplit(url)
    for client, pattern in (("gh", r"/([^/]+/[^/]+)/pull/(\d+)/?"), ("glab", r"/(.+?)/(?:-/)?merge_requests/(\d+)/?")):
        found = re.fullmatch(pattern, parts.path)
        if parts.scheme == "https" and parts.hostname and found:
            return Ref(url, client, parts.hostname.lower(), found[1], int(found[2]))
    raise ValueError(f"not a pull or merge request URL: {url}")


def decide(info: dict) -> tuple[str, str]:
    if info["state"] == "merged":
        return "done", "merged"
    if info["state"] == "closed":
        return "action", "closed without merge: tell the owner"
    if info["conflict"]:
        return "action", "merge conflict: report the branch that needs a rebase"
    if info["ci"] == "failed":
        names = ", ".join(info["failed"]) or "unknown"
        return "action", f"CI failed ({names}): fix and push"
    if info["review"] == "changes_requested":
        return "action", "changes requested: address the review"
    if info["threads"] or info["comments"]:
        return "action", f"{info['threads']} unresolved thread(s), {info['comments']} new comment(s): reply and fix"
    if info["draft"]:
        return "wait", "waiting: still a draft"
    if info["ci"] == "pending":
        return "wait", "waiting"
    if info["ci"] == "unconfirmed":
        return "wait", f"waiting: {info['ci_detail']}"
    if info["merge_unknown"]:
        return "wait", "waiting: merge status not computed yet"
    if info["review"] == "required":
        return "wait", "waiting for review"
    return "done", "green: ready for safe-merge"


def github_outcome(node: dict) -> tuple[str, str]:
    if node["__typename"] == "CheckRun":
        return node["name"], safe_merge.check_run_outcome(node["status"].lower(), (node["conclusion"] or "").lower())
    state = node["state"].lower()
    return node["context"], "pending" if state == "expected" else safe_merge.combined_status_outcome(state)


def classify(ci: list[tuple[str, str]], head: str) -> dict:
    failed = [name for name, outcome in ci if outcome == "failed"]
    pending = any(outcome in ("pending", "stale") for _, outcome in ci)
    verdict = safe_merge.ci_check(ci, head)
    state = "failed" if failed else "pending" if pending else "passed" if verdict.ok else "unconfirmed"
    return {"ci": state, "failed": failed, "ci_detail": verdict.detail}


def moment(text: str) -> datetime:
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def new_comments(events: list[tuple[str, str, bool]], viewer: str, commit_time: str) -> int:
    mine = [moment(when) for when, author, _ in events if author == viewer]
    cutoff = max([moment(commit_time), *mine])
    return sum(author != viewer and counts and moment(when) > cutoff for when, author, counts in events)


def github_info(data: dict) -> dict:
    pr = data["repository"]["pullRequest"]
    commit = pr["commits"]["nodes"][0]["commit"]
    rollup = commit["statusCheckRollup"]
    nodes = (rollup or {"contexts": {"nodes": []}})["contexts"]["nodes"]
    viewer = data["viewer"]["login"]
    decision = (pr["reviewDecision"] or "").lower()
    events = [(node["createdAt"], (node["author"] or {}).get("login", ""), True) for node in pr["comments"]["nodes"]]
    events += [(node["submittedAt"], (node["author"] or {}).get("login", ""), bool((node["body"] or "").strip()))
               for node in pr.get("reviews", {"nodes": []})["nodes"] if node["submittedAt"]]
    return {
        "state": {"MERGED": "merged", "CLOSED": "closed"}.get(pr["state"], "open"),
        **classify([github_outcome(node) for node in nodes], commit.get("oid", "")),
        "review": "required" if decision == "review_required" else decision,
        "threads": sum(not node["isResolved"] for node in pr["reviewThreads"]["nodes"]),
        "comments": new_comments(events, viewer, commit["committedDate"]),
        "conflict": pr["mergeable"] == "CONFLICTING",
        "draft": bool(pr.get("isDraft")),
        "merge_unknown": "UNKNOWN" in (pr["mergeable"], pr.get("mergeStateStatus")),
    }


GITLAB_MERGE_PENDING = {"checking", "unchecked", "preparing", "approvals_syncing"}


def gitlab_info(api, ref: Ref) -> dict:
    project = quote(ref.repo, safe="")
    base = f"projects/{project}/merge_requests/{ref.number}"
    mr, approvals = api("GET", base), api("GET", f"{base}/approvals")
    discussions, viewer = api("GET", f"{base}/discussions?per_page=100"), api("GET", "user")["username"]
    ci = safe_merge.gitlab_pipeline_ci(api, project, ref.number, mr)
    result = classify(ci, mr["sha"])
    if result["ci"] == "failed":
        jobs = api("GET", f"projects/{project}/pipelines/{mr['head_pipeline']['id']}/jobs?scope=failed")
        result["failed"] = [job["name"] for job in jobs if not job.get("allow_failure")]
    notes = [note for item in discussions for note in item["notes"] if not note.get("system")]
    committed = api("GET", f"projects/{project}/repository/commits/{mr['sha']}")["committed_date"]
    events = [(note["created_at"], note["author"]["username"], bool((note.get("body") or "x").strip())) for note in notes]
    waiting = (approvals.get("approvals_left") or 0) > 0
    return {
        "state": {"merged": "merged", "closed": "closed"}.get(mr["state"], "open"),
        **result, "review": "required" if waiting else "approved" if approvals.get("approved") else "",
        "threads": sum(any(n.get("resolvable") and not n.get("resolved") for n in item["notes"]) for item in discussions),
        "comments": new_comments(events, viewer, committed),
        "conflict": bool(mr.get("has_conflicts")),
        "draft": bool(mr.get("draft")),
        "merge_unknown": mr.get("detailed_merge_status") in GITLAB_MERGE_PENDING,
    }


class Fetcher:
    def __init__(self, state: Path, project: str | None = None):
        self.state, self.project, self.apis = state, project, {}

    def binding(self, ref: Ref) -> tuple[str, str, str, str]:
        try:
            projects = json.loads((self.state / "forge-accounts.json").read_text(encoding="utf-8"))["projects"]
        except (OSError, ValueError, KeyError, TypeError):
            projects = {}
        labels = [self.project] if self.project else [ref.repo, ref.repo.rsplit("/", 1)[-1]]
        for label in labels:
            if label in projects:
                try:
                    client, host, account = forge.selected_account(self.state, label, None, None, None)
                except forge.ForgeError:
                    continue
                if client == ref.client and host == ref.host:
                    return label, client, host, account
        wanted = f"project {self.project!r}" if self.project else f"a project named {' or '.join(repr(label) for label in labels)}"
        raise RuntimeError(f"no forge binding for {ref.repo} on {ref.host}: forge-accounts.json needs {wanted} "
                           f"with client {ref.client} and host {ref.host}")

    def api_for(self, ref: Ref):
        label, client, host, account = self.binding(ref)

        def arguments(method, endpoint, fields):
            args = ["-X", method, endpoint]
            for key, value in (fields or {}).items():
                args += ["-F" if key == "number" else "-f", f"{key}={value}"]
            return args

        def call(method, endpoint, fields=None):
            captured = io.StringIO()
            try:
                with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(io.StringIO()):
                    code = forge.run_request(client, host, account, arguments(method, endpoint, fields))
            except forge.ForgeError as error:
                raise RuntimeError(f"forge binding {label!r} for {ref.repo} failed: {error}") from error
            if code:
                raise RuntimeError(f"forge binding {label!r} for {ref.repo} failed: {client} api {endpoint.split('?')[0]}")
            return json.loads(captured.getvalue())
        return call

    def __call__(self, ref: Ref) -> dict:
        if ref.url not in self.apis:
            self.apis[ref.url] = self.api_for(ref)
        api = self.apis[ref.url]
        if ref.client == "gh":
            owner, name = ref.repo.split("/")
            data = api("POST", "graphql", {"query": QUERY, "owner": owner, "name": name, "number": ref.number})
            return github_info(data["data"])
        return gitlab_info(api, ref)


def watch(refs, fetch, interval: int, timeout: int | None, once: bool, sleep=time.sleep, clock=time.monotonic) -> int:
    deadline = None if timeout is None else clock() + timeout * 60
    last = None
    while True:
        lines, statuses = [], []
        for ref in refs:
            info = fetch(ref)
            status, step = decide(info)
            statuses.append(status)
            lines.append(f"#{ref.number} {ref.repo}: {info['state']} - {step}")
        if lines != last:
            print("\n".join(lines), flush=True)
            last = lines
        if "action" in statuses:
            return 1
        if all(status == "done" for status in statuses):
            return 0
        if once:
            return 0
        remaining = None if deadline is None else deadline - clock()
        if remaining is not None and remaining <= 0:
            print("watch-prs: timed out", file=sys.stderr)
            return 2
        sleep(interval if remaining is None else min(interval, remaining))
        if deadline is not None and clock() >= deadline:
            print("watch-prs: timed out", file=sys.stderr)
            return 2


def run(urls: list[str], state: Path, interval: int, timeout: int | None, once: bool, project: str | None = None) -> int:
    try:
        refs = [parse(url) for url in urls]
        return watch(refs, Fetcher(state, project), interval, timeout, once)
    except (ValueError, RuntimeError, KeyError, forge.ForgeError) as error:
        print(f"watch-prs: {error}", file=sys.stderr)
        return 2
