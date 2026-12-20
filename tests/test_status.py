import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import harness


def run(cwd, *args):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True, env=env).stdout.strip()


class BehindMain(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        run(root, "init", "-q", "--bare", "-b", "main", "remote.git")
        self.work = root / "work"
        run(root, "clone", "-q", "remote.git", "work")
        run(self.work, "config", "user.email", "t@example.com")
        run(self.work, "config", "user.name", "t")
        self.commit("one")
        self.installed = run(self.work, "rev-parse", "HEAD")
        for name in ("two", "three"):
            self.commit(name)
        run(self.work, "push", "-q", "origin", "main")

    def commit(self, name):
        run(self.work, "commit", "-q", "--allow-empty", "-m", name)

    def test_reports_commits_behind(self):
        note = harness.behind_note({"checkout": str(self.work), "revision": self.installed})
        self.assertIn(f"installed {self.installed[:7]}", note)
        self.assertIn("2 commits behind", note)
        self.assertIn(f"git pull --ff-only in {self.work}", note)
        self.assertIn(f"python3 {self.work}/scripts/harness.py install --apply", note)
        self.assertNotIn("run update", note)

    def test_silent_when_up_to_date(self):
        head = run(self.work, "rev-parse", "HEAD")
        self.assertIsNone(harness.behind_note({"checkout": str(self.work), "revision": head}))

    def test_says_so_when_fetch_fails_and_nothing_newer_is_known(self):
        head = run(self.work, "rev-parse", "HEAD")
        run(self.work, "remote", "set-url", "origin", str(self.work / "missing.git"))
        note = harness.behind_note({"checkout": str(self.work), "revision": head})
        self.assertIn("couldn't reach GitHub", note)

    def test_status_keeps_stdout_json(self):
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as state, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            (Path(state) / "installation.json").write_text(json.dumps({"checkout": str(self.work), "revision": self.installed}))
            harness.status(Path(state))
        json.loads(out.getvalue())
        self.assertIn("commits behind", err.getvalue())
        self.assertIn("git pull --ff-only", err.getvalue())
        self.assertIn("python3 ", err.getvalue())
        self.assertIn("scripts/harness.py install --apply", err.getvalue())

    def test_update_subcommand_is_removed(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as caught:
            harness.main(["update"])
        self.assertNotEqual(caught.exception.code, 0)
        self.assertIn("invalid choice: 'update'", err.getvalue())


if __name__ == "__main__":
    unittest.main()
