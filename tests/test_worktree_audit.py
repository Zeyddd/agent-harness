import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "poteto-mode" / "scripts" / "worktree-audit.sh"


def git(cwd, *arguments):
    subprocess.run(["git", "-C", str(cwd), *arguments], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@e"})


@unittest.skipIf(os.name == "nt", "worktree-audit.sh needs bash")
class WorktreeAuditTests(unittest.TestCase):
    def test_path_with_a_space_is_audited_whole(self):
        with tempfile.TemporaryDirectory() as root:
            repo = Path(root) / "repo"
            repo.mkdir()
            git(repo, "init", "-q", "-b", "main")
            git(repo, "commit", "-q", "--allow-empty", "-m", "first")
            spaced = Path(root) / "My App"
            git(repo, "worktree", "add", "-q", "-b", "feature", str(spaced))
            done = subprocess.run(["bash", str(SCRIPT), "-b", "main", str(repo)], capture_output=True, text=True,
                                  check=False, env={**os.environ, "HOME": root})
            self.assertEqual(done.returncode, 0, done.stderr)
            rows = [line.split("\t") for line in done.stdout.splitlines() if not line.startswith("#")][1:]
            self.assertEqual([row[-1] for row in rows], [str(spaced.resolve())])
            self.assertEqual(rows[0][3], "clean")
            self.assertEqual(rows[0][6], "-")
            own = Path(root) / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(spaced.resolve()))
            own.mkdir(parents=True)
            (own / "c.jsonl").write_text(f'{{"cwd": "{spaced.resolve()}/src"}}\n')
            done = subprocess.run(["bash", str(SCRIPT), "-b", "main", str(repo)], capture_output=True, text=True,
                                  check=False, env={**os.environ, "HOME": root})
            rows = [line.split("\t") for line in done.stdout.splitlines() if not line.startswith("#")][1:]
            self.assertNotEqual(rows[0][6], "-")

    def test_only_this_repositorys_transcript_folders_are_searched(self):
        with tempfile.TemporaryDirectory() as root:
            repo = Path(root) / "repo"
            repo.mkdir()
            git(repo, "init", "-q", "-b", "main")
            git(repo, "commit", "-q", "--allow-empty", "-m", "first")
            tree = Path(root) / "tree"
            git(repo, "worktree", "add", "-q", "-b", "feature", str(tree))
            projects = Path(root) / ".claude" / "projects"
            other = projects / "-unrelated-project"
            other.mkdir(parents=True)
            (other / "a.jsonl").write_text(f'{{"cwd": "{tree.resolve()}/src"}}\n')
            run = lambda: subprocess.run(["bash", str(SCRIPT), "-b", "main", str(repo)], capture_output=True,
                                         text=True, check=False, env={**os.environ, "HOME": root}).stdout
            row = [line.split("\t") for line in run().splitlines() if not line.startswith("#")][1]
            self.assertEqual(row[6], "-")
            own = projects / re.sub(r"[^A-Za-z0-9]", "-", str(tree.resolve()))
            own.mkdir()
            (own / "b.jsonl").write_text(f'{{"cwd": "{tree.resolve()}/src"}}\n')
            row = [line.split("\t") for line in run().splitlines() if not line.startswith("#")][1]
            self.assertNotEqual(row[6], "-")


if __name__ == "__main__":
    unittest.main()
