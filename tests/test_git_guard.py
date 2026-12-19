import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapters import merge_guard

SUPPORTED = (merge_guard.git_version() or (0, 0)) >= merge_guard.CONFIG_HOOK_MIN_GIT


class ConfigHookGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not SUPPORTED:
            return
        cls.shared = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.shared.cleanup)
        cls.base = Path(cls.shared.name).resolve() / "state dir" / "git-hooks"
        for path, content, mode in merge_guard.guard_files(cls.base):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            path.chmod(mode)

    def setUp(self):
        if not SUPPORTED:
            self.skipTest("this git does not support config-based hooks")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name).resolve()
        base = self.base
        self.config = self.tmp / "gitconfig"
        self.config.write_text(f'[user]\n\tname = T\n\temail = t@example.org\n[include]\n\tpath = "{(base / "gitconfig").as_posix()}"\n')
        self.env = {**os.environ, "GIT_CONFIG_GLOBAL": str(self.config), "GIT_CONFIG_NOSYSTEM": "1",
                    "HOME": str(self.tmp), "GIT_TERMINAL_PROMPT": "0"}
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"):
            self.env.pop(name, None)
        self.remote = self.tmp / "remote.git"
        self.git(self.tmp, "init", "-q", "--bare", "-b", "work", str(self.remote))
        self.work = self.tmp / "work"
        self.git(self.tmp, "init", "-q", "-b", "work", str(self.work))
        self.commit("one")
        self.git(self.work, "remote", "add", "origin", str(self.remote))

    def git(self, cwd, *args, check=True):
        result = subprocess.run(["git", *args], cwd=cwd, env=self.env, capture_output=True, text=True)
        if check and result.returncode:
            raise AssertionError(f"git {' '.join(args)} failed: {result.stderr}")
        return result

    def commit(self, name, cwd=None):
        cwd = cwd or self.work
        (cwd / f"{name}.txt").write_text(name)
        self.git(cwd, "add", ".")
        self.git(cwd, "commit", "-q", "-m", name)

    def push(self, *args):
        return self.git(self.work, "push", "-q", *args, check=False)

    def repo_hook(self, name, body, directory=None):
        hooks = directory or self.work / ".git" / "hooks"
        hooks.mkdir(parents=True, exist_ok=True)
        path = hooks / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def test_ordinary_pushes_pass(self):
        self.assertEqual(self.push("origin", "work").returncode, 0)
        self.commit("two")
        self.assertEqual(self.push("origin", "work").returncode, 0)
        self.assertEqual(self.push("origin", "work:feature").returncode, 0)

    def test_force_push_is_blocked(self):
        self.push("origin", "work")
        self.git(self.work, "commit", "-q", "--amend", "-m", "rewritten")
        for flag in ("--force", "--force-with-lease"):
            result = self.push(flag, "origin", "work")
            self.assertNotEqual(result.returncode, 0, flag)
            self.assertIn("fast-forward", result.stderr)
        self.assertNotEqual(self.push("origin", "+work").returncode, 0)

    def test_deleting_a_remote_branch_is_blocked_but_tags_can_go(self):
        self.push("origin", "work", "work:feature")
        result = self.push("origin", "--delete", "feature")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("deleting the remote branch", result.stderr)
        self.assertNotEqual(self.push("origin", ":feature").returncode, 0)
        self.git(self.work, "tag", "v1")
        self.push("origin", "v1")
        self.assertEqual(self.push("origin", "--delete", "v1").returncode, 0)

    def test_protected_branches_are_never_pushed_to(self):
        for name in merge_guard.PUSH_PROTECTED:
            for refspec in (f"work:{name}", f"work:refs/heads/{name}"):
                result = self.push("origin", refspec)
                self.assertNotEqual(result.returncode, 0, refspec)
                self.assertIn(f"pushing to {name} is blocked", result.stderr)
        self.assertEqual(self.push("origin", "work:developer").returncode, 0)
        self.assertEqual(self.push("origin", "work:feature/dev").returncode, 0)

    def test_the_repo_s_own_pre_push_hook_still_runs_and_can_veto(self):
        marker = self.tmp / "ran"
        self.repo_hook("pre-push", f'echo "$@" > "{marker}"; cat > /dev/null')
        self.assertEqual(self.push("origin", "work").returncode, 0)
        self.assertTrue(marker.read_text().strip().endswith(str(self.remote)))
        self.repo_hook("pre-push", "exit 1")
        self.commit("two")
        result = self.push("origin", "work")
        self.assertNotEqual(result.returncode, 0)

    def test_the_repo_pre_push_hook_receives_the_push_lines(self):
        seen = self.tmp / "stdin"
        self.repo_hook("pre-push", f'cat > "{seen}"')
        self.push("origin", "work:feature")
        self.assertIn("refs/heads/feature", seen.read_text())

    def test_other_repo_hooks_keep_working(self):
        marker = self.tmp / "committed"
        self.repo_hook("pre-commit", f'echo yes > "{marker}"')
        self.commit("two")
        self.assertEqual(marker.read_text().strip(), "yes")
        self.repo_hook("commit-msg", "exit 1")
        (self.work / "x.txt").write_text("x")
        self.git(self.work, "add", ".")
        self.assertNotEqual(self.git(self.work, "commit", "-q", "-m", "x", check=False).returncode, 0)

    def test_linked_worktrees_use_the_main_repository_hooks(self):
        marker = self.tmp / "worktree-ran"
        self.repo_hook("pre-push", f'echo ran > "{marker}"; cat > /dev/null')
        tree = self.tmp / "tree"
        self.git(self.work, "worktree", "add", "-q", "-b", "side", str(tree))
        self.commit("side", cwd=tree)
        self.assertEqual(self.git(tree, "push", "-q", "origin", "side", check=False).returncode, 0)
        self.assertEqual(marker.read_text().strip(), "ran")
        self.assertNotEqual(self.git(tree, "push", "-q", "origin", "side:dev", check=False).returncode, 0)

    def test_a_repo_with_its_own_core_hooks_path_runs_those_hooks(self):
        marker = self.tmp / "husky"
        husky = self.work / ".husky"
        self.repo_hook("pre-push", f'echo ran > "{marker}"; cat > /dev/null', husky)
        self.git(self.work, "config", "core.hooksPath", ".husky")
        self.git(self.work, "push", "-q", "origin", "work")
        self.assertEqual(marker.read_text().strip(), "ran")
        self.assertNotEqual(self.push("origin", "work:dev").returncode, 0)


class GuardScriptCase(unittest.TestCase):
    def test_hook_mode_is_chosen_from_the_git_version_unless_set(self):
        self.assertEqual(merge_guard.hook_mode("config"), "config")
        with self.assertRaises(Exception):
            merge_guard.hook_mode("both")
        from unittest.mock import patch

        with patch.object(merge_guard, "git_version", return_value=(2, 43)):
            self.assertEqual(merge_guard.hook_mode(None), "off")
        with patch.object(merge_guard, "git_version", return_value=(2, 54)):
            self.assertEqual(merge_guard.hook_mode("auto"), "config")
        with patch.object(merge_guard, "git_version", return_value=None):
            self.assertEqual(merge_guard.hook_mode(None), "off")

    def test_a_path_that_would_break_git_config_quoting_is_refused(self):
        with self.assertRaises(Exception):
            merge_guard.included_config('/tmp/it"s/guard')



class ClaudeColonRules(unittest.TestCase):
    def test_no_claude_rule_ends_in_the_old_prefix_form(self):
        rules = merge_guard.claude_rules()
        self.assertFalse([r for r in rules if r.endswith(":*)")], "Claude Code reads a trailing :* as prefix syntax")
        self.assertIn("Bash(git push * :**)", rules)
        self.assertIn("git push * :*", merge_guard.shell_patterns())


if __name__ == "__main__":
    unittest.main()
