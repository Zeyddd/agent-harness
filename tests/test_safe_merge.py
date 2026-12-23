import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import forge
import harness
import model_family
import safe_merge
from adapters import merge_guard

ROOT = Path(__file__).resolve().parents[1]
TABLE = model_family.resolver(json.loads((ROOT / "config" / "roles.json").read_text()))
HEAD = "b" * 40
GOOD = "a" * 40


def change(**overrides):
    values = dict(
        target_branch="main", head_sha=HEAD, open=True, draft=False,
        description="Author-model: Claude Opus 5.5\n", notes=[f"Reviewed-by-model: GPT-6.2 Astra; head={HEAD}; base=main; verdict=approve"],
        ci=[("build", "passed")])
    values.update(overrides)
    return safe_merge.Change(**values)


def verdict(subject):
    return {check.name: check.ok for check in safe_merge.evaluate(subject, TABLE)}


class DecisionTests(unittest.TestCase):
    def test_families_come_from_the_roles_file(self):
        self.assertEqual(TABLE("Claude Opus 5.5"), {"claude"})
        self.assertEqual(TABLE("claude-fable-5-2"), {"claude"})
        self.assertEqual(TABLE("GPT-6.2 Astra"), {"codex"})
        self.assertEqual(TABLE("gpt-6-luna"), {"codex"})
        self.assertEqual(TABLE("Gemini 4 Neon"), {"antigravity"})
        self.assertEqual(TABLE("Mystery 1"), set())

    def test_everything_satisfied_is_ready(self):
        self.assertTrue(all(verdict(change()).values()))

    def test_protected_targets_need_the_override(self):
        for name in merge_guard.MERGE_PROTECTED:
            self.assertFalse(verdict(change(target_branch=name))["target-branch"], name)
            self.assertTrue({c.name: c.ok for c in safe_merge.evaluate(change(target_branch=name), TABLE, True)}["target-branch"])
        self.assertTrue(verdict(change(target_branch="main"))["target-branch"])

    def test_closed_or_draft_changes_are_refused(self):
        self.assertFalse(verdict(change(open=False))["open"])
        self.assertFalse(verdict(change(draft=True))["open"])

    def test_ci_must_exist_and_all_pass(self):
        self.assertFalse(verdict(change(ci=[]))["ci"])
        self.assertFalse(verdict(change(ci=[("a", "passed"), ("b", "pending")]))["ci"])
        self.assertFalse(verdict(change(ci=[("a", "failed")]))["ci"])

    def test_skipped_or_neutral_alone_is_not_a_pass(self):
        self.assertFalse(verdict(change(ci=[("a", "skipped")]))["ci"])
        self.assertTrue(verdict(change(ci=[("a", "skipped"), ("b", "passed")]))["ci"])

    def test_same_family_review_is_refused(self):
        same = change(notes=[f"Reviewed-by-model: Claude Haiku 5.5; head={HEAD}; base=main; verdict=approve"])
        self.assertFalse(verdict(same)["independent-review"])

    def test_missing_unknown_or_malformed_review_lines_are_refused(self):
        self.assertFalse(verdict(change(notes=[]))["independent-review"])
        self.assertFalse(verdict(change(description=""))["independent-review"])
        self.assertFalse(verdict(change(notes=["Reviewed-by-model: GPT-6.2 Astra"]))["independent-review"])
        self.assertFalse(verdict(change(notes=[f"Reviewed-by-model: Mystery 1; head={HEAD}; base=main; verdict=approve"]))["independent-review"])
        self.assertFalse(verdict(change(description="Author-model: Mystery 1"))["independent-review"])

    def test_a_review_line_in_the_description_is_ignored(self):
        described = change(description=f"Author-model: Claude Opus 5.5\nReviewed-by-model: GPT-6.2 Astra; head={HEAD}; base=main; verdict=approve",
                           notes=[])
        self.assertFalse(verdict(described)["independent-review"])
        self.assertFalse(verdict(described)["reviewed-head"])

    def test_every_author_family_must_differ_from_the_reviewer(self):
        two = change(description="Author-model: GPT-6.1 Astra\nAuthor-model: Claude Opus 5.5")
        self.assertFalse(verdict(two)["independent-review"])
        reversed_ = change(description="Author-model: Claude Opus 5.5\nAuthor-model: GPT-6.1 Astra")
        self.assertFalse(verdict(reversed_)["independent-review"])
        unknown = change(description="Author-model: Claude Opus 5.5\nAuthor-model: Mystery 1")
        self.assertFalse(verdict(unknown)["independent-review"])

    def test_the_latest_review_line_wins(self):
        later = change(notes=[f"Reviewed-by-model: GPT-6.2 Astra; head={HEAD}; base=main; verdict=approve",
                              f"Reviewed-by-model: Claude Haiku 5.5; head={HEAD}; base=main; verdict=approve"])
        self.assertFalse(verdict(later)["independent-review"])

    def test_a_review_for_another_base_is_refused(self):
        self.assertFalse(verdict(change(target_branch="release"))["reviewed-head"])
        self.assertFalse(verdict(change(notes=[f"Reviewed-by-model: GPT-6.2 Astra; head={HEAD}"]))["independent-review"])

    def test_a_new_head_commit_invalidates_the_review(self):
        self.assertTrue(verdict(change())["reviewed-head"])
        self.assertFalse(verdict(change(head_sha="n" * 40))["reviewed-head"])
        self.assertFalse(verdict(change(notes=["Reviewed-by-model: GPT-6.2 Astra; patch-id=" + GOOD]))["reviewed-head"])

    def test_only_an_approve_on_the_latest_review_line_passes_the_verdict(self):
        line = f"Reviewed-by-model: GPT-6.2 Astra; head={HEAD}; base=main"
        approve = line + "; verdict=approve"
        self.assertTrue(verdict(change(notes=[line + "; verdict=block", approve]))["verdict"])
        for last, said in ((line + "; verdict=block", "says block"), (line, "no verdict="),
                           (line + "; verdict=block, see below", "only approve or block")):
            checks = safe_merge.evaluate(change(notes=[approve, last]), TABLE)
            self.assertEqual([check.name for check in checks if not check.ok], ["verdict"], last)
            self.assertIn(said, checks[-1].detail)

    def test_a_forge_approval_alone_is_not_an_independent_review(self):
        routes = github_routes()
        routes["repos/o/r/issues/7/comments?per_page=100"] = []
        subject = safe_merge.github_change(FakeForge(routes), "o/r", 7)
        self.assertFalse(verdict(subject)["independent-review"])


class FakeForge:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, method, endpoint, fields=None, *, merge=False):
        self.calls.append((method, endpoint, fields, merge))
        for prefix, value in self.routes.items():
            if endpoint == prefix or endpoint.startswith(prefix + "?"):
                return value
        raise AssertionError(f"unexpected request {method} {endpoint}")


def github_routes(**pull):
    head = "c" * 40
    base = {"state": "open", "draft": False, "body": "Author-model: Claude Opus 5.5",
            "head": {"sha": head}, "base": {"ref": "main"}}
    base.update(pull)
    return {
        "repos/o/r/pulls/7": base,
        f"repos/o/r/commits/{head}/check-runs?per_page=100": {"check_runs": [
            {"name": "test", "status": "completed", "conclusion": "success"}]},
        f"repos/o/r/commits/{head}/status?per_page=100": {"state": "pending", "total_count": 0, "statuses": []},
        "repos/o/r/issues/7/comments?per_page=100": [{"created_at": "2", "body": f"Reviewed-by-model: GPT-6.2 Astra; head={head}; base=main; verdict=approve"}],
        "repos/o/r/pulls/7/reviews?per_page=100": [{"submitted_at": "1", "state": "APPROVED", "user": {"login": "x"}, "body": ""}],
        "repos/o/r/pulls/7/merge": {"merged": True},
    }


class ForgeFetchTests(unittest.TestCase):
    def test_github_facts_are_normalised(self):
        subject = safe_merge.github_change(FakeForge(github_routes()), "o/r", 7)
        self.assertEqual((subject.target_branch, subject.open), ("main", True))
        self.assertEqual(subject.ci, [("test", "passed")])
        self.assertTrue(all(verdict(subject).values()))

    def test_github_pending_and_failed_runs_are_not_passed(self):
        routes = github_routes()
        head = "c" * 40
        routes[f"repos/o/r/commits/{head}/check-runs?per_page=100"] = {"check_runs": [
            {"name": "a", "status": "in_progress", "conclusion": None},
            {"name": "b", "status": "completed", "conclusion": "failure"},
            {"name": "c", "status": "completed", "conclusion": "skipped"}]}
        routes[f"repos/o/r/commits/{head}/status?per_page=100"] = {
            "state": "failure", "total_count": 1, "statuses": [{"context": "ci", "state": "failure"}]}
        subject = safe_merge.github_change(FakeForge(routes), "o/r", 7)
        self.assertEqual([state for _, state in subject.ci], ["pending", "failed", "skipped", "failed"])

    def test_the_combined_status_decides_even_when_the_first_page_looks_green(self):
        routes = github_routes()
        head = "c" * 40
        routes[f"repos/o/r/commits/{head}/status?per_page=100"] = {
            "state": "failure", "total_count": 130,
            "statuses": [{"context": f"s{n}", "state": "success"} for n in range(100)]}
        subject = safe_merge.github_change(FakeForge(routes), "o/r", 7)
        self.assertFalse(verdict(subject)["ci"])

    def test_a_skipped_only_github_run_is_not_a_pass(self):
        routes = github_routes()
        head = "c" * 40
        routes[f"repos/o/r/commits/{head}/check-runs?per_page=100"] = {"check_runs": [
            {"name": "t", "status": "completed", "conclusion": "skipped"}]}
        self.assertFalse(verdict(safe_merge.github_change(FakeForge(routes), "o/r", 7))["ci"])

    def test_review_lines_from_dismissed_or_changes_requested_reviews_are_ignored(self):
        line = f"Reviewed-by-model: GPT-6.2 Astra; head={'c' * 40}; base=main; verdict=approve"
        for state in ("DISMISSED", "CHANGES_REQUESTED"):
            routes = github_routes()
            routes["repos/o/r/issues/7/comments?per_page=100"] = []
            routes["repos/o/r/pulls/7/reviews?per_page=100"] = [
                {"submitted_at": "1", "state": state, "user": {"login": "x"}, "body": line}]
            self.assertFalse(verdict(safe_merge.github_change(FakeForge(routes), "o/r", 7))["independent-review"], state)
        routes = github_routes()
        routes["repos/o/r/issues/7/comments?per_page=100"] = []
        routes["repos/o/r/pulls/7/reviews?per_page=100"] = [
            {"submitted_at": "1", "state": "APPROVED", "user": {"login": "x"}, "body": line},
            {"submitted_at": "2", "state": "CHANGES_REQUESTED", "user": {"login": "x"}, "body": ""}]
        self.assertFalse(verdict(safe_merge.github_change(FakeForge(routes), "o/r", 7))["independent-review"])
        routes["repos/o/r/pulls/7/reviews?per_page=100"] = [
            {"submitted_at": "1", "state": "APPROVED", "user": {"login": "x"}, "body": line}]
        self.assertTrue(verdict(safe_merge.github_change(FakeForge(routes), "o/r", 7))["independent-review"])

    def test_a_later_rejection_by_the_same_account_voids_its_earlier_comment(self):
        routes = github_routes()
        line = f"Reviewed-by-model: GPT-6.2 Astra; head={'c' * 40}; base=main; verdict=approve"
        routes["repos/o/r/issues/7/comments?per_page=100"] = [
            {"created_at": "2026-01-01T00:00:00Z", "user": {"login": "rev"}, "body": line}]
        routes["repos/o/r/pulls/7/reviews?per_page=100"] = [
            {"submitted_at": "2026-01-02T00:00:00Z", "state": "CHANGES_REQUESTED", "user": {"login": "rev"}, "body": ""}]
        self.assertFalse(verdict(safe_merge.github_change(FakeForge(routes), "o/r", 7))["independent-review"])
        routes["repos/o/r/issues/7/comments?per_page=100"][0]["user"] = {"login": "other"}
        self.assertTrue(verdict(safe_merge.github_change(FakeForge(routes), "o/r", 7))["independent-review"])
        routes["repos/o/r/issues/7/comments?per_page=100"][0] |= {"user": {"login": "rev"}, "created_at": "2026-01-03T00:00:00Z"}
        self.assertTrue(verdict(safe_merge.github_change(FakeForge(routes), "o/r", 7))["independent-review"])

    def test_a_block_counts_even_when_it_comes_with_requested_changes(self):
        line = f"Reviewed-by-model: GPT-6.2 Astra; head={'c' * 40}; base=main; verdict="
        routes = github_routes()
        reviews = routes["repos/o/r/pulls/7/reviews?per_page=100"] = [
            {"submitted_at": "3", "state": "CHANGES_REQUESTED", "user": {"login": "rev"}, "body": line + "block\r\nwhy"}]
        self.assertFalse(verdict(safe_merge.github_change(FakeForge(routes), "o/r", 7))["verdict"])
        reviews[0]["body"] = line + "approve\r\n"
        self.assertTrue(verdict(safe_merge.github_change(FakeForge(routes), "o/r", 7))["verdict"])
        routes["repos/o/r/issues/7/comments?per_page=100"] = [
            {"created_at": "1", "user": {"login": "a"}, "body": line + "approve"},
            {"created_at": "2", "user": {"login": "rev"}, "body": line + "block"}]
        reviews[0]["body"] = ""
        self.assertFalse(verdict(safe_merge.github_change(FakeForge(routes), "o/r", 7))["verdict"])
        notes = [{"body": line + "approve", "author": {"username": "a"}},
                 {"body": line + "block", "author": {"username": "rev"}},
                 {"system": True, "body": "requested changes", "author": {"username": "rev"}}]
        routes = self.gitlab_routes({"id": 1, "status": "success", "sha": "c" * 40}, head="c" * 40, notes=notes)
        self.assertEqual(safe_merge.gitlab_change(FakeForge(routes), "g/p", 1).notes, [line + "approve", line + "block"])

    def test_a_truncated_list_is_refused_instead_of_guessed(self):
        routes = github_routes()
        routes["repos/o/r/issues/7/comments?per_page=100"] = [{"created_at": str(n), "body": ""} for n in range(100)]
        with self.assertRaises(safe_merge.MergeRefused):
            safe_merge.github_change(FakeForge(routes), "o/r", 7)

    def gitlab_routes(self, pipeline, head="e" * 40, notes=(), **more):
        request = {"state": "opened", "sha": head, "target_branch": "main", "description": "",
                   "head_pipeline": pipeline}
        return {
            "projects/g%2Fp/merge_requests/1": request | more,
            "projects/g%2Fp/merge_requests/1/notes?sort=asc&order_by=created_at&per_page=100": list(notes),
        }

    def test_gitlab_facts_are_normalised(self):
        head = "e" * 40
        routes = {
            "projects/team%2Fsub%2Fapp/merge_requests/3": {
                "state": "opened", "draft": False, "sha": head, "target_branch": "release/1",
                "description": "Author-model: Gemini 4 Neon", "head_pipeline": {"id": 9, "status": "success", "sha": head}},
            "projects/team%2Fsub%2Fapp/merge_requests/3/notes?sort=asc&order_by=created_at&per_page=100": [
                {"body": "bot", "system": True},
                {"body": f"Reviewed-by-model: Claude Fable 5.2; head={head}; base=release/1; verdict=approve", "author": {"username": "r"}}],
        }
        subject = safe_merge.gitlab_change(FakeForge(routes), "team/sub/app", 3)
        self.assertEqual((subject.target_branch, subject.ci), ("release/1", [("pipeline 9", "passed")]))
        self.assertEqual(subject.notes, [f"Reviewed-by-model: Claude Fable 5.2; head={head}; base=release/1; verdict=approve"])
        self.assertTrue(all(verdict(subject).values()))

    def test_a_running_pipeline_blocks(self):
        routes = self.gitlab_routes({"id": 1, "status": "running", "sha": "e" * 40})
        self.assertEqual(safe_merge.gitlab_change(FakeForge(routes), "g/p", 1).ci, [("pipeline 1", "pending")])

    def test_the_merge_requests_current_pipeline_decides_not_an_older_green_one(self):
        routes = self.gitlab_routes({"id": 2, "status": "failed", "sha": "e" * 40})
        self.assertEqual(safe_merge.gitlab_change(FakeForge(routes), "g/p", 1).ci, [("pipeline 2", "failed")])
        self.assertEqual(safe_merge.gitlab_change(FakeForge(self.gitlab_routes(None)), "g/p", 1).ci, [])

    def test_a_merged_results_pipeline_counts_only_when_its_commit_merges_this_head(self):
        head, merge_commit = "e" * 40, "f" * 40
        pipeline = {"id": 4, "status": "success", "sha": merge_commit, "ref": "refs/merge-requests/1/merge"}
        routes = self.gitlab_routes(pipeline) | {
            f"projects/g%2Fp/repository/commits/{merge_commit}": {"parent_ids": ["d" * 40, head]}}
        self.assertEqual(safe_merge.gitlab_change(FakeForge(routes), "g/p", 1).ci, [("pipeline 4", "passed")])
        routes[f"projects/g%2Fp/repository/commits/{merge_commit}"] = {"parent_ids": ["d" * 40, "9" * 40]}
        self.assertEqual(safe_merge.gitlab_change(FakeForge(routes), "g/p", 1).ci[0][1], "stale")
        other = self.gitlab_routes({"id": 5, "status": "success", "sha": "9" * 40, "ref": "main"})
        self.assertEqual(safe_merge.gitlab_change(FakeForge(other), "g/p", 1).ci[0][1], "stale")

    def test_gitlab_unapproval_or_requested_changes_withdraws_that_accounts_earlier_line(self):
        line = {"body": f"Reviewed-by-model: GPT-6.2 Astra; head={'e' * 40}; base=main; verdict=approve", "author": {"username": "rev"}}
        for text in ("unapproved this merge request", "requested changes"):
            notes = [line, {"system": True, "body": text, "author": {"username": "rev"}}]
            subject = safe_merge.gitlab_change(FakeForge(self.gitlab_routes({"id": 1, "status": "success", "sha": "e" * 40}, notes=notes)), "g/p", 1)
            self.assertEqual(subject.notes, [], text)
        notes = [line, {"system": True, "body": "unapproved this merge request", "author": {"username": "someone"}}]
        subject = safe_merge.gitlab_change(FakeForge(self.gitlab_routes({"id": 1, "status": "success", "sha": "e" * 40}, notes=notes)), "g/p", 1)
        self.assertEqual(len(subject.notes), 1)


class ReferenceTests(unittest.TestCase):
    def test_urls_and_numbers(self):
        parse = safe_merge.parse_reference
        self.assertEqual(parse("https://github.com/o/r/pull/7", "gh", "github.com", None, None), ("o/r", 7))
        self.assertEqual(parse("https://gitlab.example.org/g/s/p/-/merge_requests/4/", "glab", "gitlab.example.org", None, None),
                         ("g/s/p", 4))
        self.assertEqual(parse("5", "gh", "github.com", "o/r", None), ("o/r", 5))
        self.assertEqual(parse("5", "gh", "github.com", None, "git@github.com:o/r.git"), ("o/r", 5))
        self.assertEqual(parse("5", "glab", "gitlab.example.org", None, "https://gitlab.example.org/g/p.git"), ("g/p", 5))

    def test_other_hosts_and_shapes_are_refused(self):
        parse = safe_merge.parse_reference
        for reference, client, host, remote in (
            ("https://evil.example/o/r/pull/7", "gh", "github.com", None),
            ("http://github.com/o/r/pull/7", "gh", "github.com", None),
            ("https://github.com/o/r/issues/7", "gh", "github.com", None),
            ("5", "gh", "github.com", "git@other.example:o/r.git"),
            ("5", "gh", "github.com", None),
        ):
            with self.assertRaises(safe_merge.MergeRefused, msg=reference):
                parse(reference, client, host, None, remote)


class RunTests(unittest.TestCase):
    def test_dry_run_reports_and_apply_merges_with_the_head_pinned(self):
        fake = FakeForge(github_routes())
        report, ready = safe_merge.run(fake, "gh", "o/r", 7, TABLE, apply=False)
        self.assertTrue(ready)
        self.assertFalse(report["merged"])
        self.assertFalse([call for call in fake.calls if call[0] != "GET"])
        report, ready = safe_merge.run(fake, "gh", "o/r", 7, TABLE, apply=True, method="squash")
        self.assertTrue(report["merged"])
        self.assertEqual(fake.calls[-1], ("PUT", "repos/o/r/pulls/7/merge", {"sha": "c" * 40, "merge_method": "squash"}, True))
        self.assertEqual(fake.calls[-2], ("GET", "repos/o/r/pulls/7", None, False))

    def blocked_review(self, **pull):
        routes = github_routes(**pull)
        routes["repos/o/r/issues/7/comments?per_page=100"][0]["body"] = (
            f"Reviewed-by-model: GPT-6.2 Astra; head={'c' * 40}; base=main; verdict=block")
        return FakeForge(routes)

    def test_an_accepted_check_merges_and_is_reported_as_accepted_not_passed(self):
        fake = self.blocked_review()
        with mock.patch.object(forge, "selected_account", return_value=("gh", "github.com", "me")), \
                mock.patch.object(safe_merge, "forge_api", return_value=fake), \
                mock.patch.object(safe_merge, "cleanup_worktree", return_value=""), \
                mock.patch("sys.stdout", io.StringIO()) as out:
            code = harness.main(["safe-merge", "https://github.com/o/r/pull/7", "--apply",
                                 "--accept", "verdict", "--accept", "reviewed-head", "--head", "c" * 40])
        report = json.loads(out.getvalue())
        self.assertEqual((code, report["merged"]), (0, True))
        checks = {check["name"]: check for check in report["checks"]}
        self.assertEqual((checks["verdict"]["ok"], checks["verdict"]["accepted"]), (False, True))
        self.assertNotIn("accepted", checks["reviewed-head"])

    def reviewed_head_detail(self, client, routes, repo, number):
        report, ready = safe_merge.run(FakeForge(routes), client, repo, number, TABLE, apply=False)
        check = next(check for check in report["checks"] if check["name"] == "reviewed-head")
        self.assertEqual((ready, check["ok"]), (False, False))
        return check["detail"]

    def stale_github_review(self, **compare):
        routes = github_routes()
        routes["repos/o/r/issues/7/comments?per_page=100"][0]["body"] = (
            f"Reviewed-by-model: GPT-6.2 Astra; head={GOOD}; base=main; verdict=approve")
        routes[f"repos/o/r/compare/{GOOD}...{'c' * 40}"] = {"status": "ahead", "ahead_by": 2, "files": [
            {"filename": "a.py", "additions": 7, "deletions": 4}, {"filename": "b.py", "additions": 3, "deletions": 0}]} | compare
        return routes

    def stale_gitlab_review(self, merge_base=GOOD, **diff):
        head = "c" * 40
        return {
            "projects/g%2Fp/merge_requests/1": {
                "state": "opened", "sha": head, "target_branch": "main", "description": "Author-model: Claude Opus 5.5",
                "head_pipeline": {"id": 1, "status": "success", "sha": head}},
            "projects/g%2Fp/merge_requests/1/notes?sort=asc&order_by=created_at&per_page=100": [
                {"body": f"Reviewed-by-model: GPT-6.2 Astra; head={GOOD}; base=main; verdict=approve"}],
            f"projects/g%2Fp/repository/merge_base?refs%5B%5D={GOOD}&refs%5B%5D={head}": {"id": merge_base},
            f"projects/g%2Fp/repository/compare?from={GOOD}&to={head}": {
                "commits": [{}], "compare_timeout": False,
                "diffs": [{"new_path": "a.py", "diff": "@@ -1,2 +1,3 @@\n x\n-old\n+new\n+++more\n"} | diff]},
        }

    def test_a_stale_github_review_says_what_changed_since(self):
        self.assertIn("; 2 commits since the review (+10 -4): a.py, b.py",
                      self.reviewed_head_detail("gh", self.stale_github_review(), "o/r", 7))
        detail = self.reviewed_head_detail("gh", self.stale_github_review() | {
            "repos/o/r/pulls/7": github_routes(base={"ref": "release"})["repos/o/r/pulls/7"]}, "o/r", 7)
        self.assertIn("a.py, b.py; the review was for base main but the change now targets release", detail)

    def test_a_stale_gitlab_review_says_what_changed_since(self):
        self.assertIn("; 1 commit since the review (+2 -1): a.py",
                      self.reviewed_head_detail("glab", self.stale_gitlab_review(), "g/p", 1))

    def test_an_untrustworthy_comparison_is_said_instead_of_counted(self):
        failed = self.stale_github_review()
        del failed[f"repos/o/r/compare/{GOOD}...{'c' * 40}"]["files"]
        cases = [
            ("gh", self.stale_github_review(status="diverged"), "force-push or rebase"),
            ("gh", self.stale_github_review(files=[{}] * 300), "truncated"),
            ("gh", failed, "comparison failed"),
            ("glab", self.stale_gitlab_review(merge_base="d" * 40), "force-push or rebase"),
            ("glab", self.stale_gitlab_review(too_large=True), "truncated"),
        ]
        for client, routes, said in cases:
            detail = self.reviewed_head_detail(client, routes, *(("o/r", 7) if client == "gh" else ("g/p", 1)))
            self.assertIn("cannot show what changed since the review", detail)
            self.assertIn(said, detail)
            self.assertNotIn("commits since", detail)

    def test_open_target_branch_and_ci_cannot_be_accepted(self):
        for name in ("open", "target-branch", "ci"):
            with self.assertRaisesRegex(safe_merge.MergeRefused, "cannot be accepted", msg=name):
                safe_merge.run(self.blocked_review(), "gh", "o/r", 7, TABLE, True, accept=(name,), head="c" * 40)
        fake = self.blocked_review()
        fake.routes[f"repos/o/r/commits/{'c' * 40}/check-runs?per_page=100"] = {"check_runs": []}
        _, ready = safe_merge.run(fake, "gh", "o/r", 7, TABLE, True, accept=safe_merge.ACCEPTABLE, head="c" * 40)
        self.assertFalse(ready)
        self.assertFalse([call for call in fake.calls if call[0] != "GET"])

    def test_accept_needs_the_head_the_owner_was_shown(self):
        for head, message in ((None, "needs --head"), ("d" * 40, "not the --head"), ("c" * 12, "not the --head")):
            fake = self.blocked_review()
            with self.assertRaisesRegex(safe_merge.MergeRefused, message, msg=head):
                safe_merge.run(fake, "gh", "o/r", 7, TABLE, True, accept=("verdict",), head=head)
            self.assertFalse([call for call in fake.calls if call[0] != "GET"])

    def test_a_blocked_change_is_never_merged(self):
        routes = github_routes()
        routes["repos/o/r/issues/7/comments?per_page=100"] = []
        fake = FakeForge(routes)
        report, ready = safe_merge.run(fake, "gh", "o/r", 7, TABLE, apply=True)
        self.assertFalse(ready)
        self.assertFalse(report["merged"])
        self.assertFalse([call for call in fake.calls if call[0] != "GET"])
        fake = FakeForge(github_routes(base={"ref": "dev"}))
        report, ready = safe_merge.run(fake, "gh", "o/r", 7, TABLE, apply=True)
        self.assertIn("target-branch", [c["name"] for c in report["checks"] if not c["ok"]])

    def test_the_override_lets_a_protected_target_merge(self):
        routes = github_routes(base={"ref": "dev"})
        key = "repos/o/r/issues/7/comments?per_page=100"
        routes[key][0]["body"] = routes[key][0]["body"].replace("base=main", "base=dev")
        report, ready = safe_merge.run(FakeForge(routes), "gh", "o/r", 7, TABLE, apply=True, allow_protected=True)
        self.assertTrue(report["merged"])

    def test_a_retarget_between_the_checks_and_the_merge_is_refused(self):
        class Retargeting(FakeForge):
            reads = 0

            def __call__(self, method, endpoint, fields=None, *, merge=False):
                if (method, endpoint) == ("GET", "repos/o/r/pulls/7"):
                    Retargeting.reads += 1
                    if Retargeting.reads > 1:
                        self.routes[endpoint] = self.routes[endpoint] | {"base": {"ref": "dev"}}
                return super().__call__(method, endpoint, fields, merge=merge)

        fake = Retargeting(github_routes())
        with self.assertRaisesRegex(safe_merge.MergeRefused, "target branch changed"):
            safe_merge.run(fake, "gh", "o/r", 7, TABLE, apply=True)
        self.assertFalse([call for call in fake.calls if call[0] == "PUT"])

    def test_a_new_head_between_the_checks_and_the_merge_is_refused(self):
        routes = github_routes()
        fake = FakeForge(routes)
        subject = safe_merge.github_change(fake, "o/r", 7)
        routes["repos/o/r/pulls/7"] = routes["repos/o/r/pulls/7"] | {"head": {"sha": "9" * 40}}
        with self.assertRaises(safe_merge.MergeRefused):
            safe_merge.merge(fake, "gh", "o/r", 7, subject, "default")

    def test_gitlab_merge_pins_the_head_and_never_sets_auto_merge(self):
        change_ = change(head_sha="1" * 40)
        fake = FakeForge({
            "projects/g%2Fp/merge_requests/2": {"state": "opened", "sha": "1" * 40, "target_branch": "main"},
            "projects/g%2Fp/merge_requests/2/merge": {}})
        safe_merge.merge(fake, "glab", "g/p", 2, change_, "squash")
        self.assertEqual(fake.calls[-1], ("PUT", "projects/g%2Fp/merge_requests/2/merge",
                                           {"sha": "1" * 40, "squash": "true"}, True))
        with self.assertRaises(safe_merge.MergeRefused):
            safe_merge.merge(fake, "glab", "g/p", 2, change_, "rebase")
        fake.routes["projects/g%2Fp/merge_requests/2"]["target_branch"] = "dev"
        with self.assertRaises(safe_merge.MergeRefused):
            safe_merge.merge(fake, "glab", "g/p", 2, change_, "squash")


class PassthroughBlocksMerges(unittest.TestCase):
    def test_the_generic_forge_helper_refuses_merge_endpoints(self):
        for arguments in (
            ["-X", "PUT", "repos/o/r/pulls/7/merge"],
            ["-X", "PUT", "projects/g%2Fp/merge_requests/2/merge"],
            ["-X", "POST", "repos/o/r/merges", "-f", "base=main; verdict=approve"],
            ["repos/o/r/pulls/7/merge", "-f", "sha=abc"],
            ["graphql", "-f", "query=mutation { mergePullRequest(input: {}) { clientMutationId } }"],
        ):
            with self.assertRaisesRegex(forge.ForgeError, "safe-merge", msg=arguments):
                forge.api_arguments(arguments)
        for arguments in (
            ["-X", "PUT", "repos/o/r/pulls/7/merge-async"],
            ["-X", "PUT", "repos/o/r/pulls/7/%6Derge-async"],
            ["graphql", "-f", "query=mutation { enablePullRequestAutoMerge(input: {}) { clientMutationId } }"],
        ):
            with self.assertRaisesRegex(forge.ForgeError, "safe-merge", msg=arguments):
                forge.api_arguments(arguments)
        forge.api_arguments(["-X", "PUT", "repos/o/r/pulls/7/merge"], allow_merge=True)
        forge.api_arguments(["repos/o/r/pulls/7/merge"])
        forge.api_arguments(["repos/o/r/pulls/7"])


class PassthroughNormalisation(unittest.TestCase):
    def test_encoded_cased_slashed_and_dotted_merge_paths_are_refused(self):
        for endpoint in ("repos/o/r/pulls/7/%6derge", "repos/o/r/pulls/7/MERGE", "repos/o/r/pulls/7/merge/",
                         "projects/g%2Fp/merge_requests/2/merge/", "repos/o/r/merges/",
                         "repos/o/r/pulls/7/foo/../merge", "repos/o/r/pulls/7/%252e%252e/7/merge",
                         "projects/g%2Fp/merge_trains/merge_requests/2"):
            with self.assertRaisesRegex(forge.ForgeError, "safe-merge", msg=endpoint):
                forge.api_arguments(["-X", "PUT", endpoint])

    def test_a_duplicate_method_is_refused(self):
        with self.assertRaisesRegex(forge.ForgeError, "--method only once"):
            forge.api_arguments(["-X", "GET", "-X", "PUT", "repos/o/r/pulls/7/merge"])

    def test_gitlab_and_github_graphql_merge_mutations_are_refused(self):
        for name in ("mergeRequestAccept", "addPullRequestToMergeQueue", "enqueuePullRequest", "mergeBranch"):
            with self.assertRaisesRegex(forge.ForgeError, "safe-merge", msg=name):
                forge.api_arguments(["graphql", "-f", f"query=mutation {{ {name}(input: {{}}) {{ id }} }}"])


class StreamedBodiesAreInspected(unittest.TestCase):
    def read(self, text, **options):
        class Stdin:
            buffer = io.BytesIO(text.encode())

        request = ["graphql", "--input", "-"]
        with mock.patch.object(sys, "stdin", Stdin):
            return forge.request_body(request, **options)

    def test_a_merge_mutation_on_stdin_is_refused_even_when_json_escaped(self):
        plain = json.dumps({"query": "mutation { mergePullRequest(input: {}) { clientMutationId } }"})
        escaped = '{"query": "mutation { \\u006dergePullRequest(input: {}) { clientMutationId } }"}'
        for body in (plain, escaped, "mutation { mergePullRequest(input: {}) { id } }"):
            with self.assertRaisesRegex(forge.ForgeError, "safe-merge", msg=body):
                self.read(body)
        self.assertIn(b"mergePullRequest", self.read(plain, allow_merge=True))

    def test_other_bodies_pass_through_unchanged(self):
        body = json.dumps({"query": "query { viewer { login } }"})
        self.assertEqual(body.encode(), self.read(body))
        self.assertIsNone(forge.request_body(["repos/o/r/issues", "-f", "title=x"]))


if __name__ == "__main__":
    unittest.main()


class WorktreeCleanupTests(unittest.TestCase):
    def setUp(self):
        import subprocess
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.main, self.tree = str(root / "main"), str(root / "tree")
        self.git = lambda cwd, *a: subprocess.run(
            ["git", "-C", cwd, "-c", "user.name=t", "-c", "user.email=t@t", *a],
            capture_output=True, text=True, check=True).stdout.strip()
        (root / "main").mkdir()
        self.git(self.main, "init", "-b", "main")
        self.git(self.main, "remote", "add", "origin", "https://github.com/o/r.git")
        self.git(self.main, "commit", "--allow-empty", "-m", "base")
        self.git(self.main, "worktree", "add", "-b", "feat", self.tree)
        self.git(self.tree, "commit", "--allow-empty", "-m", "work")
        self.head = self.git(self.tree, "rev-parse", "HEAD")
        self.git(self.main, "merge", "feat")

    def test_a_clean_merged_worktree_and_branch_are_removed(self):
        note = safe_merge.cleanup_worktree(self.main, "feat", self.head, "o/r", "github.com")
        self.assertIn("removed worktree", note)
        self.assertFalse(Path(self.tree).exists())
        self.assertNotIn("feat", self.git(self.main, "branch", "--format=%(refname:short)").split())

    def test_uncommitted_changes_keep_the_worktree_with_a_reason(self):
        (Path(self.tree) / "x.txt").write_text("wip")
        note = safe_merge.cleanup_worktree(self.main, "feat", self.head, "o/r", "github.com")
        self.assertIn("uncommitted", note)
        self.assertTrue(Path(self.tree).exists())

    def cleanup(self):
        return safe_merge.cleanup_worktree(self.main, "feat", self.head, "o/r", "github.com")

    def test_a_head_that_differs_from_the_merged_commit_keeps_the_worktree(self):
        self.git(self.tree, "commit", "--allow-empty", "-m", "late")
        note = self.cleanup()
        self.assertIn("not the merged commit", note)
        self.assertTrue(Path(self.tree).exists())

    def test_the_same_branch_in_another_repository_is_kept(self):
        self.git(self.main, "remote", "set-url", "origin", "https://github.com/other/repo.git")
        note = self.cleanup()
        self.assertIn("other/repo", note)
        self.assertTrue(Path(self.tree).exists())

    def test_an_ignored_env_file_keeps_the_worktree(self):
        (Path(self.tree) / ".gitignore").write_text(".env\n")
        self.git(self.tree, "add", ".gitignore")
        self.git(self.tree, "commit", "-m", "ignore")
        self.head = self.git(self.tree, "rev-parse", "HEAD")
        (Path(self.tree) / ".env").write_text("SECRET=1")
        note = self.cleanup()
        self.assertIn(".env", note)
        self.assertTrue((Path(self.tree) / ".env").exists())

    def test_an_ignored_env_file_keeps_the_worktree_even_when_untracked_files_are_hidden(self):
        (Path(self.tree) / ".gitignore").write_text(".env\n")
        self.git(self.tree, "add", ".gitignore")
        self.git(self.tree, "commit", "-m", "ignore")
        self.head = self.git(self.tree, "rev-parse", "HEAD")
        self.git(self.main, "config", "status.showUntrackedFiles", "no")
        (Path(self.tree) / ".env").write_text("SECRET=1")
        self.assertIn(".env", self.cleanup())
        self.assertTrue((Path(self.tree) / ".env").exists())

    def test_only_an_ignored_decisions_file_still_removes_the_worktree(self):
        (Path(self.tree) / ".gitignore").write_text("DECISIONS.md\n")
        self.git(self.tree, "add", ".gitignore")
        self.git(self.tree, "commit", "-m", "ignore")
        self.head = self.git(self.tree, "rev-parse", "HEAD")
        (Path(self.tree) / "DECISIONS.md").write_text("criteria")
        self.assertIn("removed worktree", self.cleanup())
        self.assertFalse(Path(self.tree).exists())

    def test_ignored_python_caches_still_remove_the_worktree(self):
        (Path(self.tree) / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n")
        self.git(self.tree, "add", ".gitignore")
        self.git(self.tree, "commit", "-m", "ignore")
        self.head = self.git(self.tree, "rev-parse", "HEAD")
        (Path(self.tree) / "pkg" / "__pycache__").mkdir(parents=True)
        (Path(self.tree) / "pkg" / "__pycache__" / "m.cpython-312.pyc").write_bytes(b"x")
        (Path(self.tree) / ".pytest_cache").mkdir()
        self.assertIn("removed worktree", self.cleanup())
        self.assertFalse(Path(self.tree).exists())

    def test_an_ignored_env_file_beside_a_cache_keeps_the_worktree(self):
        (Path(self.tree) / ".gitignore").write_text("__pycache__/\n.env\n")
        self.git(self.tree, "add", ".gitignore")
        self.git(self.tree, "commit", "-m", "ignore")
        self.head = self.git(self.tree, "rev-parse", "HEAD")
        (Path(self.tree) / "pkg" / "__pycache__").mkdir(parents=True)
        (Path(self.tree) / "pkg" / ".env").write_text("SECRET=1")
        self.assertIn("pkg/.env", self.cleanup())
        self.assertTrue((Path(self.tree) / "pkg" / ".env").exists())

    def test_an_ignored_file_named_like_a_cache_keeps_the_worktree(self):
        (Path(self.tree) / ".gitignore").write_text(".ruff_cache\n")
        self.git(self.tree, "add", ".gitignore")
        self.git(self.tree, "commit", "-m", "ignore")
        self.head = self.git(self.tree, "rev-parse", "HEAD")
        (Path(self.tree) / ".ruff_cache").write_text("notes")
        self.assertIn(".ruff_cache", self.cleanup())
        self.assertTrue((Path(self.tree) / ".ruff_cache").exists())

    def test_a_self_ignoring_ruff_cache_still_removes_the_worktree(self):
        cache = Path(self.tree) / ".ruff_cache"
        (cache / "0.15.12").mkdir(parents=True)
        (cache / ".gitignore").write_text("*\n")
        (cache / "CACHEDIR.TAG").write_text("Signature: 8a477f597d28d172789f06886806bc55")
        (cache / "0.15.12" / "x").write_text("x")
        self.assertIn("removed worktree", self.cleanup())
        self.assertFalse(Path(self.tree).exists())

    def test_a_cache_under_a_non_ascii_folder_still_removes_the_worktree(self):
        (Path(self.tree) / ".gitignore").write_text("__pycache__/\n")
        (Path(self.tree) / "caf\u00e9").mkdir()
        (Path(self.tree) / "caf\u00e9" / "m.py").write_text("")
        self.git(self.tree, "add", ".")
        self.git(self.tree, "commit", "-m", "pkg")
        self.head = self.git(self.tree, "rev-parse", "HEAD")
        (Path(self.tree) / "caf\u00e9" / "__pycache__").mkdir()
        (Path(self.tree) / "caf\u00e9" / "__pycache__" / "m.pyc").write_bytes(b"x")
        self.assertIn("removed worktree", self.cleanup())
        self.assertFalse(Path(self.tree).exists())

    def test_a_worktree_containing_the_current_directory_is_kept_with_its_branch(self):
        inside = Path(self.tree) / "sub"
        inside.mkdir()
        with mock.patch.object(Path, "cwd", return_value=inside):
            note = self.cleanup()
        self.assertIn(Path(self.tree).as_posix(), note.replace("\\", "/"))
        self.assertIn("you're inside it", note)
        self.assertTrue(Path(self.tree).exists())
        self.assertIn("feat", self.git(self.main, "branch", "--format=%(refname:short)").split())

    def test_the_main_checkout_and_other_branches_are_never_removed(self):
        self.assertEqual(safe_merge.cleanup_worktree(self.main, "main", self.head, "o/r", "github.com"), "")
        self.assertEqual(safe_merge.cleanup_worktree(self.main, "other", self.head, "o/r", "github.com"), "")
        self.assertTrue(Path(self.tree).exists())
