import contextlib
import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import watch_prs

GREEN = {"state": "open", "ci": "passed", "failed": [], "review": "approved", "threads": 0, "comments": 0, "conflict": False,
         "draft": False, "merge_unknown": False, "ci_detail": ""}


def info(**changes):
    return {**GREEN, **changes}


def check(node_type="CheckRun", **node):
    return {"__typename": node_type, **node}


def graphql(contexts, **pr):
    base = {"state": "OPEN", "reviewDecision": None, "mergeable": "MERGEABLE",
            "reviewThreads": {"nodes": []}, "comments": {"nodes": []}, "reviews": {"nodes": []},
            "commits": {"nodes": [{"commit": {"oid": "a" * 40, "committedDate": "2026-01-01T00:00:00Z", "statusCheckRollup": {"contexts": {"nodes": contexts}}}}]}}
    return {"viewer": {"login": "me"}, "repository": {"pullRequest": {**base, **pr}}}


class DecideTests(unittest.TestCase):
    def test_each_case(self):
        cases = [
            (info(ci="failed", failed=["lint"]), "action", "CI failed (lint): fix and push"),
            (info(review="changes_requested"), "action", "changes requested: address the review"),
            (info(threads=2), "action", "2 unresolved thread(s), 0 new comment(s): reply and fix"),
            (info(comments=1), "action", "0 unresolved thread(s), 1 new comment(s): reply and fix"),
            (info(conflict=True), "action", "merge conflict: report the branch that needs a rebase"),
            (info(state="closed"), "action", "closed without merge: tell the owner"),
            (info(state="merged"), "done", "merged"),
            (info(ci="pending"), "wait", "waiting"),
            (info(review="required"), "wait", "waiting for review"),
            (info(draft=True), "wait", "waiting: still a draft"),
            (info(merge_unknown=True), "wait", "waiting: merge status not computed yet"),
            (info(ci="unconfirmed", ci_detail="no pipeline or checks reported for the head commit"), "wait",
             "waiting: no pipeline or checks reported for the head commit"),
            (info(), "done", "green: ready for safe-merge"),
            (info(review=""), "done", "green: ready for safe-merge"),
        ]
        for value, status, step in cases:
            self.assertEqual(watch_prs.decide(value), (status, step))


class ParseTests(unittest.TestCase):
    def test_urls(self):
        self.assertEqual(watch_prs.parse("https://github.com/o/r/pull/5"), watch_prs.Ref("https://github.com/o/r/pull/5", "gh", "github.com", "o/r", 5))
        ref = watch_prs.parse("https://gitlab.example.com/g/sub/p/-/merge_requests/7")
        self.assertEqual((ref.client, ref.repo, ref.number), ("glab", "g/sub/p", 7))
        with self.assertRaises(ValueError):
            watch_prs.parse("https://github.com/o/r/issues/5")


class GithubInfoTests(unittest.TestCase):
    def test_failed_and_pending(self):
        data = graphql([check(name="lint", status="COMPLETED", conclusion="FAILURE"),
                        check(name="test", status="IN_PROGRESS", conclusion=None),
                        check("StatusContext", context="ci/x", state="SUCCESS")])
        result = watch_prs.github_info(data)
        self.assertEqual((result["ci"], result["failed"]), ("failed", ["lint"]))

    def test_pending_only(self):
        data = graphql([check(name="test", status="QUEUED", conclusion=None)])
        self.assertEqual(watch_prs.github_info(data)["ci"], "pending")

    def test_comments_after_head_commit_ignore_viewer_and_old(self):
        comments = [{"createdAt": "2026-01-02T00:00:00Z", "author": {"login": "bot"}},
                    {"createdAt": "2026-01-01T12:00:00Z", "author": {"login": "me"}},
                    {"createdAt": "2025-12-31T00:00:00Z", "author": {"login": "bot"}}]
        data = graphql([], comments={"nodes": comments}, reviewThreads={"nodes": [{"isResolved": False}, {"isResolved": True}]},
                       mergeable="CONFLICTING", reviewDecision="CHANGES_REQUESTED")
        result = watch_prs.github_info(data)
        self.assertEqual((result["comments"], result["threads"], result["conflict"], result["review"]),
                         (1, 1, True, "changes_requested"))

    def test_comment_between_runs_counts_until_viewer_replies(self):
        theirs = {"createdAt": "2026-01-05T00:00:00Z", "author": {"login": "bot"}}
        mine = {"createdAt": "2026-01-06T00:00:00Z", "author": {"login": "me"}}
        later = {"createdAt": "2026-01-07T00:00:00Z", "author": {"login": "bot"}}
        self.assertEqual(watch_prs.github_info(graphql([], comments={"nodes": [theirs]}))["comments"], 1)
        self.assertEqual(watch_prs.github_info(graphql([], comments={"nodes": [theirs, mine]}))["comments"], 0)
        self.assertEqual(watch_prs.github_info(graphql([], comments={"nodes": [theirs, mine, later]}))["comments"], 1)

    def test_review_body_counts(self):
        review = {"submittedAt": "2026-01-05T00:00:00Z", "body": "please rename", "author": {"login": "bot"}}
        empty = {"submittedAt": "2026-01-05T00:00:00Z", "body": "  ", "author": {"login": "bot"}}
        own = {"submittedAt": "2026-01-05T00:00:00Z", "body": "done", "author": {"login": "me"}}
        old = {"submittedAt": "2025-12-01T00:00:00Z", "body": "old", "author": {"login": "bot"}}
        self.assertEqual(watch_prs.github_info(graphql([], reviews={"nodes": [review, empty, own, old]}))["comments"], 0)
        self.assertEqual(watch_prs.github_info(graphql([], reviews={"nodes": [review, empty, old]}))["comments"], 1)
        own["submittedAt"] = "2026-01-04T00:00:00Z"
        self.assertEqual(watch_prs.github_info(graphql([], reviews={"nodes": [review, empty, own, old]}))["comments"], 1)

    def test_no_checks_is_not_green(self):
        data = graphql([])
        data["repository"]["pullRequest"]["commits"]["nodes"][0]["commit"]["statusCheckRollup"] = None
        result = watch_prs.github_info(data)
        self.assertEqual(result["ci"], "unconfirmed")
        self.assertEqual(watch_prs.decide(result)[0], "wait")

    def test_only_skipped_checks_is_not_green(self):
        data = graphql([check(name="a", status="COMPLETED", conclusion="SKIPPED"),
                        check(name="b", status="COMPLETED", conclusion="NEUTRAL")])
        result = watch_prs.github_info(data)
        self.assertEqual(result["ci"], "unconfirmed")
        self.assertEqual(watch_prs.decide({**result, "review": ""})[0], "wait")

    def test_passed_with_a_skipped_check_is_green(self):
        data = graphql([check(name="a", status="COMPLETED", conclusion="SUCCESS"),
                        check(name="b", status="COMPLETED", conclusion="SKIPPED")])
        result = watch_prs.github_info(data)
        self.assertEqual(result["ci"], "passed")
        self.assertEqual(watch_prs.decide(result), ("done", "green: ready for safe-merge"))

    def test_draft_and_unknown_merge_status_wait(self):
        draft = watch_prs.github_info(graphql([check(name="a", status="COMPLETED", conclusion="SUCCESS")], isDraft=True))
        self.assertEqual(watch_prs.decide(draft), ("wait", "waiting: still a draft"))
        unknown = watch_prs.github_info(graphql([check(name="a", status="COMPLETED", conclusion="SUCCESS")], mergeable="UNKNOWN"))
        self.assertEqual(watch_prs.decide(unknown), ("wait", "waiting: merge status not computed yet"))
        detailed = watch_prs.github_info(graphql([check(name="a", status="COMPLETED", conclusion="SUCCESS")], mergeStateStatus="UNKNOWN"))
        self.assertEqual(watch_prs.decide(detailed)[0], "wait")


HEAD = "c" * 40


def gitlab(mr=None, approvals=None, jobs=None, notes=None, committed="2026-01-01T00:00:00+00:00"):
    responses = {
        "approvals": approvals or {"approved": True, "approvals_left": 0},
        "discussions": [{"notes": notes or [{"resolvable": True, "resolved": False, "created_at": "2026-02-01T00:00:00.000Z",
                                              "author": {"username": "x"}}]}],
        "user": {"username": "me"},
        "repository/commits": {"committed_date": committed},
        "jobs": jobs or [],
        "merge_requests/3": {"state": "opened", "has_conflicts": False, "sha": HEAD, **(mr or {})},
    }

    def api(method, endpoint):
        return next(value for key, value in responses.items() if key in endpoint)
    return watch_prs.gitlab_info(api, watch_prs.Ref("u", "glab", "gitlab.example.com", "g/p", 3))


def pipeline(status, sha=HEAD):
    return {"id": 9, "status": status, "sha": sha}


class GitlabInfoTests(unittest.TestCase):
    def test_failed_pipeline_lists_jobs(self):
        result = gitlab({"head_pipeline": pipeline("failed")},
                        jobs=[{"name": "lint", "allow_failure": False}, {"name": "flaky", "allow_failure": True}])
        self.assertEqual((result["ci"], result["failed"], result["review"], result["threads"], result["comments"]),
                         ("failed", ["lint"], "approved", 1, 1))

    def test_passed_pipeline_is_green(self):
        result = gitlab({"head_pipeline": pipeline("success")})
        self.assertEqual(result["ci"], "passed")
        self.assertEqual(watch_prs.decide({**result, "threads": 0, "comments": 0}), ("done", "green: ready for safe-merge"))

    def test_no_pipeline_is_not_green(self):
        result = gitlab({"head_pipeline": None})
        self.assertEqual(result["ci"], "unconfirmed")
        self.assertEqual(watch_prs.decide({**result, "threads": 0, "comments": 0})[0], "wait")

    def test_skipped_pipeline_is_not_green(self):
        result = gitlab({"head_pipeline": pipeline("skipped")})
        self.assertEqual(result["ci"], "unconfirmed")

    def test_pipeline_for_an_earlier_head_waits(self):
        result = gitlab({"head_pipeline": pipeline("success", sha="d" * 40)})
        self.assertEqual(result["ci"], "pending")
        self.assertEqual(watch_prs.decide({**result, "threads": 0, "comments": 0}), ("wait", "waiting"))

    def test_outstanding_approval_waits(self):
        result = gitlab({"head_pipeline": pipeline("success")}, approvals={"approved": False, "approvals_left": 1})
        self.assertEqual(result["review"], "required")
        self.assertEqual(watch_prs.decide({**result, "threads": 0, "comments": 0}), ("wait", "waiting for review"))

    def test_comment_between_runs_counts_until_viewer_replies(self):
        def note(when, who):
            return {"created_at": when, "author": {"username": who}, "body": "text"}
        theirs, mine = note("2026-01-05T00:00:00.000Z", "x"), note("2026-01-06T00:00:00.000Z", "me")
        head = {"head_pipeline": pipeline("success")}
        self.assertEqual(gitlab(head, notes=[theirs])["comments"], 1)
        self.assertEqual(gitlab(head, notes=[theirs, mine])["comments"], 0)
        self.assertEqual(gitlab(head, notes=[theirs], committed="2026-01-09T00:00:00+00:00")["comments"], 0)

    def test_merge_status_not_computed_yet_waits(self):
        for status in ("checking", "unchecked", "preparing", "approvals_syncing"):
            result = gitlab({"head_pipeline": pipeline("success"), "detailed_merge_status": status})
            self.assertEqual(watch_prs.decide({**result, "threads": 0, "comments": 0}),
                             ("wait", "waiting: merge status not computed yet"))
        result = gitlab({"head_pipeline": pipeline("success"), "detailed_merge_status": "mergeable"})
        self.assertFalse(result["merge_unknown"])

    def test_draft_waits(self):
        result = gitlab({"head_pipeline": pipeline("success"), "draft": True})
        self.assertEqual(watch_prs.decide({**result, "threads": 0, "comments": 0}), ("wait", "waiting: still a draft"))


class WatchTests(unittest.TestCase):
    def refs(self, count):
        return [watch_prs.Ref(f"u{i}", "gh", "github.com", "o/r", i) for i in range(1, count + 1)]

    def run_watch(self, infos, **options):
        calls = iter([item for round_ in infos for item in round_])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = watch_prs.watch(self.refs(len(infos[0])), lambda ref: next(calls), 1, options.get("timeout"),
                                   options.get("once", False), sleep=lambda _: None, clock=options.get("clock", lambda: 0))
        return code, out.getvalue()

    def test_one_needs_action(self):
        code, text = self.run_watch([[info(), info(ci="failed", failed=["lint"])]])
        self.assertEqual(code, 1)
        self.assertEqual(text.splitlines(), ["#1 o/r: open - green: ready for safe-merge", "#2 o/r: open - CI failed (lint): fix and push"])

    def test_all_done(self):
        code, _ = self.run_watch([[info(state="merged"), info()]])
        self.assertEqual(code, 0)

    def test_waits_then_wakes(self):
        code, text = self.run_watch([[info(ci="pending")], [info(ci="pending")], [info(conflict=True)]])
        self.assertEqual(code, 1)
        self.assertEqual(len(text.splitlines()), 2)

    def test_once_prints_waiting(self):
        code, text = self.run_watch([[info(ci="pending")]], once=True)
        self.assertEqual((code, text), (0, "#1 o/r: open - waiting\n"))

    def test_sleep_is_capped_at_the_remaining_time(self):
        now, slept = [0], []

        def sleep(seconds):
            slept.append(seconds)
            now[0] += seconds
        calls = iter([info(ci="pending")] * 5)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = watch_prs.watch(self.refs(1), lambda ref: next(calls), 300, 1, False, sleep=sleep, clock=lambda: now[0])
        self.assertEqual((code, slept), (2, [60]))

    def test_timeout(self):
        times = iter([0, 61, 61])
        code, _ = self.run_watch([[info(ci="pending")]] * 3, timeout=1, clock=lambda: next(times))
        self.assertEqual(code, 2)


class BindingTests(unittest.TestCase):
    def state(self, projects):
        import json
        import tempfile
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        (Path(directory.name) / "forge-accounts.json").write_text(json.dumps({"projects": projects}), encoding="utf-8")
        return Path(directory.name)

    def ref(self, repo="o/r", client="gh", host="github.com"):
        return watch_prs.Ref("u", client, host, repo, 1)

    def test_selects_the_binding_named_after_the_repository(self):
        state = self.state({"other": {"client": "gh", "host": "github.com", "account": "wrong"},
                            "r": {"client": "gh", "host": "github.com", "account": "right"}})
        self.assertEqual(watch_prs.Fetcher(state).binding(self.ref()), ("r", "gh", "github.com", "right"))

    def test_full_path_label_wins_and_explicit_project_is_used(self):
        state = self.state({"o/r": {"client": "gh", "host": "github.com", "account": "full"},
                            "r": {"client": "gh", "host": "github.com", "account": "short"},
                            "mine": {"client": "gh", "host": "github.com", "account": "chosen"}})
        self.assertEqual(watch_prs.Fetcher(state).binding(self.ref())[3], "full")
        self.assertEqual(watch_prs.Fetcher(state, "mine").binding(self.ref())[3], "chosen")

    def test_no_matching_binding_is_an_error_without_native_fallback(self):
        state = self.state({"other": {"client": "gh", "host": "github.com", "account": "wrong"},
                            "r": {"client": "glab", "host": "github.com", "account": "x"}})
        with self.assertRaisesRegex(RuntimeError, "no forge binding for o/r on github.com"):
            watch_prs.Fetcher(state).api_for(self.ref())
        with self.assertRaisesRegex(RuntimeError, "no forge binding"):
            watch_prs.Fetcher(self.state({})).api_for(self.ref())

    def test_failing_binding_names_repo_and_binding(self):
        state = self.state({"r": {"client": "gh", "host": "github.com", "account": "right"}})
        call = watch_prs.Fetcher(state).api_for(self.ref())
        original = watch_prs.forge.run_request
        watch_prs.forge.run_request = lambda *args: 1
        self.addCleanup(setattr, watch_prs.forge, "run_request", original)
        with self.assertRaisesRegex(RuntimeError, "forge binding 'r' for o/r failed"):
            call("GET", "repos/o/r")

    def test_run_exits_2_when_unbound(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code = watch_prs.run(["https://github.com/o/r/pull/1"], self.state({}), 1, None, True)
        self.assertEqual(code, 2)
        self.assertIn("no forge binding for o/r", err.getvalue())


if __name__ == "__main__":
    unittest.main()
