import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import harness
import transactions as tx

LIVE_COPY = ("scripts/harness.py", "scripts/transactions.py")


def git(cwd: Path, *args: str) -> str:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    ).stdout.strip()


def _normalize_state(data: bytes, state: Path) -> bytes:
    raw = str(state).encode("utf-8")
    escaped = json.dumps(str(state))[1:-1].encode("utf-8")
    return data.replace(escaped, b"<STATE>").replace(raw, b"<STATE>")


def snapshot_tree(root: Path, state: Path) -> dict[str, str]:
    out = {}
    for directory, names, files in os.walk(root):
        keep = []
        for name in names:
            path = Path(directory) / name
            if path == state:
                continue
            if tx.is_link(path):
                rel = path.relative_to(root).as_posix()
                target = os.readlink(path).removeprefix("\\\\?\\")
                out[rel] = "link:" + _normalize_state(target.encode("utf-8"), state).decode("utf-8")
                continue
            keep.append(name)
        names[:] = keep
        for name in files:
            path = Path(directory) / name
            rel = path.relative_to(root).as_posix()
            if tx.is_link(path):
                target = os.readlink(path).removeprefix("\\\\?\\")
                out[rel] = "link:" + _normalize_state(target.encode("utf-8"), state).decode("utf-8")
            elif path.is_file():
                digest = hashlib.sha256(_normalize_state(path.read_bytes(), state)).hexdigest()
                out[rel] = f"file:{digest}"
    return out


def make_checkout_repo(dest: Path) -> tuple[str, str, str]:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(
        ["git", "clone", "-q", str(ROOT), str(dest)],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    git(dest, "config", "user.email", "test@example.com")
    git(dest, "config", "user.name", "Test")
    changed = False
    for rel in LIVE_COPY:
        src = ROOT / rel
        dst = dest / rel
        if src.read_bytes() != dst.read_bytes():
            shutil.copy2(src, dst)
            changed = True
    if changed:
        git(dest, "add", *LIVE_COPY)
        git(dest, "commit", "-q", "-m", "revision A (working tree)")
    rev_a = git(dest, "rev-parse", "HEAD")

    policy = dest / "policy" / "personal-policy.md"
    policy.write_text(policy.read_text(encoding="utf-8") + "\nRevision B rule.\n", encoding="utf-8", newline="\n")
    git(dest, "add", "policy/personal-policy.md")
    git(dest, "commit", "-q", "-m", "revision B")
    rev_b = git(dest, "rev-parse", "HEAD")

    policy.write_text(policy.read_text(encoding="utf-8") + "Revision C rule.\n", encoding="utf-8", newline="\n")
    git(dest, "add", "policy/personal-policy.md")
    git(dest, "commit", "-q", "-m", "revision C")
    rev_c = git(dest, "rev-parse", "HEAD")
    return rev_a, rev_b, rev_c


class RestoreCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo_tmp = tempfile.TemporaryDirectory(prefix="harness-restore-repo-")
        cls.repo = Path(cls._repo_tmp.name).resolve() / "checkout"
        cls.rev_a, cls.rev_b, cls.rev_c = make_checkout_repo(cls.repo)

    @classmethod
    def tearDownClass(cls):
        cls._repo_tmp.cleanup()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="harness-restore-home-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo_copy = self.tmp / "checkout"
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(["git", "clone", "-q", str(self.repo), str(self.repo_copy)], check=True, env=env)
        git(self.repo_copy, "config", "user.email", "test@example.com")
        git(self.repo_copy, "config", "user.name", "Test")

    def setup_home(self, name: str) -> tuple[Path, Path]:
        home = self.tmp / name
        state = home / "state"
        claude = home / ".claude"
        claude.mkdir(parents=True)
        state.mkdir(parents=True)
        (claude / "CLAUDE.md").write_text("Personal instructions.\n", encoding="utf-8", newline="\n")
        (claude / "settings.json").write_text('{"theme": "dark"}\n', encoding="utf-8", newline="\n")
        bindings = {
            "routes": [
                {
                    "id": "claude-native",
                    "provider": "claude",
                    "instruction": str(claude / "CLAUDE.md"),
                    "skills": str(claude / "skills"),
                    "settings": str(claude / "settings.json"),
                }
            ]
        }
        (state / "bindings.json").write_text(json.dumps(bindings, indent=2) + "\n", encoding="utf-8", newline="\n")
        return home, state

    def run_cli(self, home: Path, state: Path, *args: str) -> subprocess.CompletedProcess:
        env = {
            **os.environ,
            "HOME": str(home),
            "USERPROFILE": str(home),
            "LOCALAPPDATA": str(home / "AppData" / "Local"),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        return subprocess.run(
            [sys.executable, str(self.repo_copy / "scripts" / "harness.py"), "--state-dir", str(state), *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            check=False,
        )

    def test_restore_preview_and_apply_matches_fresh_install_of_a_over_b(self):
        home1, state1 = self.setup_home("home1")
        home2, state2 = self.setup_home("home2")

        git(self.repo_copy, "checkout", "-q", self.rev_a)
        self.assertEqual(self.run_cli(home1, state1, "install", "--apply").returncode, 0)
        self.assertEqual(self.run_cli(home2, state2, "install", "--apply").returncode, 0)

        git(self.repo_copy, "checkout", "-q", self.rev_b)
        self.assertEqual(self.run_cli(home1, state1, "install", "--apply").returncode, 0)
        self.assertEqual(self.run_cli(home2, state2, "install", "--apply").returncode, 0)

        before_preview = snapshot_tree(home1, state1)
        preview = self.run_cli(home1, state1, "restore")
        self.assertEqual(preview.returncode, 0, msg=preview.stderr)
        preview_data = json.loads(preview.stdout)
        self.assertEqual(preview_data["revision"], self.rev_a)
        self.assertFalse(preview_data["apply_requested"])
        self.assertEqual(snapshot_tree(home1, state1), before_preview)

        restored = self.run_cli(home1, state1, "restore", "--apply")
        self.assertEqual(restored.returncode, 0, msg=restored.stderr)

        git(self.repo_copy, "checkout", "-q", self.rev_a)
        reinstalled = self.run_cli(home2, state2, "install", "--apply")
        self.assertEqual(reinstalled.returncode, 0, msg=reinstalled.stderr)

        self.assertEqual(snapshot_tree(home1, state1), snapshot_tree(home2, state2))
        record = json.loads((state1 / "installation.json").read_text(encoding="utf-8"))
        self.assertEqual(record["revision"], self.rev_a)
        self.assertIsNone(record["previous_revision"])
        self.assertNotIn("previous", record)
        self.assertTrue((state1 / "releases" / self.rev_a).is_dir())
        self.assertFalse((state1 / "releases" / self.rev_b).exists())
        verify = self.run_cli(home1, state1, "verify")
        self.assertEqual(verify.returncode, 0, msg=verify.stdout + verify.stderr)
        self.assertEqual(verify.stdout.strip().splitlines()[-1], "OK")

    def test_restore_twice_is_safe(self):
        home, state = self.setup_home("twice")
        git(self.repo_copy, "checkout", "-q", self.rev_a)
        self.assertEqual(self.run_cli(home, state, "install", "--apply").returncode, 0)
        git(self.repo_copy, "checkout", "-q", self.rev_b)
        self.assertEqual(self.run_cli(home, state, "install", "--apply").returncode, 0)

        first = self.run_cli(home, state, "restore", "--apply")
        self.assertEqual(first.returncode, 0, msg=first.stderr)
        after_first = snapshot_tree(home, state)
        record_first = (state / "installation.json").read_text(encoding="utf-8")

        second = self.run_cli(home, state, "restore", "--apply")
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("git checkout", second.stderr)
        self.assertIn("install --apply", second.stderr)
        self.assertEqual(snapshot_tree(home, state), after_first)
        self.assertEqual((state / "installation.json").read_text(encoding="utf-8"), record_first)

    def test_restore_keeps_user_edit_made_after_b(self):
        home, state = self.setup_home("user-edit")
        git(self.repo_copy, "checkout", "-q", self.rev_a)
        self.assertEqual(self.run_cli(home, state, "install", "--apply").returncode, 0)
        git(self.repo_copy, "checkout", "-q", self.rev_b)
        self.assertEqual(self.run_cli(home, state, "install", "--apply").returncode, 0)

        claude_md = home / ".claude" / "CLAUDE.md"
        edited = claude_md.read_text(encoding="utf-8").replace("Revision B rule.", "My custom rule.")
        claude_md.write_text(edited, encoding="utf-8", newline="\n")

        restored = self.run_cli(home, state, "restore", "--apply")
        self.assertEqual(restored.returncode, 0, msg=restored.stderr)
        self.assertEqual(claude_md.read_text(encoding="utf-8"), edited)
        record = json.loads((state / "installation.json").read_text(encoding="utf-8"))
        self.assertEqual(record["revision"], self.rev_a)
        self.assertIn("My custom rule.", claude_md.read_text(encoding="utf-8"))

    def test_restore_without_previous_or_missing_commit_fails_with_hint(self):
        home, state = self.setup_home("hints")
        git(self.repo_copy, "checkout", "-q", self.rev_a)
        self.assertEqual(self.run_cli(home, state, "install", "--apply").returncode, 0)

        for cmd in (("restore",), ("restore", "--apply")):
            res = self.run_cli(home, state, *cmd)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("git checkout <sha>", res.stderr)
            self.assertIn("install --apply", res.stderr)

        record_path = state / "installation.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        missing_sha = "f" * 40
        record["previous_revision"] = missing_sha
        record_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")

        for cmd in (("restore",), ("restore", "--apply")):
            res = self.run_cli(home, state, *cmd)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn(missing_sha, res.stderr)
            self.assertIn(f"git checkout {missing_sha}", res.stderr)
            self.assertIn("install --apply", res.stderr)

    def test_legacy_origin_main_record_converts_on_install_and_restore(self):
        for mode in ("install", "restore"):
            with self.subTest(mode=mode):
                home, state = self.setup_home(f"legacy-{mode}")
                git(self.repo_copy, "checkout", "-q", self.rev_a)
                self.assertEqual(self.run_cli(home, state, "install", "--apply").returncode, 0)
                record_a = json.loads((state / "installation.json").read_text(encoding="utf-8"))

                git(self.repo_copy, "checkout", "-q", self.rev_b)
                self.assertEqual(self.run_cli(home, state, "install", "--apply").returncode, 0)
                record_b = json.loads((state / "installation.json").read_text(encoding="utf-8"))

                # Rewrite installation.json into origin/main's format (previous object, no previous_revision).
                legacy = {key: value for key, value in record_b.items() if key != "previous_revision"}
                legacy["previous"] = {
                    "checkout": record_a["checkout"],
                    "revision": self.rev_a,
                    "root": record_a["root"],
                    "routes": record_a["routes"],
                    "owned": record_a["owned"],
                    "changes": {
                        str(home / ".claude" / "CLAUDE.md"): {
                            "before": {"kind": "missing"},
                            "current": {"kind": "missing"},
                            "routes": ["claude-native"],
                        }
                    },
                }
                (state / "installation.json").write_text(json.dumps(legacy, indent=2) + "\n", encoding="utf-8")

                if mode == "install":
                    res = self.run_cli(home, state, "install", "--apply")
                    self.assertEqual(res.returncode, 0, msg=res.stderr)
                    converted = json.loads((state / "installation.json").read_text(encoding="utf-8"))
                    self.assertNotIn("previous", converted)
                    self.assertEqual(converted["revision"], self.rev_b)
                    self.assertEqual(converted["previous_revision"], self.rev_a)
                else:
                    res = self.run_cli(home, state, "restore", "--apply")
                    self.assertEqual(res.returncode, 0, msg=res.stderr)
                    converted = json.loads((state / "installation.json").read_text(encoding="utf-8"))
                    self.assertNotIn("previous", converted)
                    self.assertEqual(converted["revision"], self.rev_a)
                    self.assertIsNone(converted["previous_revision"])
                    verify = self.run_cli(home, state, "verify")
                    self.assertEqual(verify.returncode, 0, msg=verify.stdout + verify.stderr)

    def test_prune_keeps_previous_revision_release_and_drops_older(self):
        home, state = self.setup_home("prune")
        git(self.repo_copy, "checkout", "-q", self.rev_a)
        self.assertEqual(self.run_cli(home, state, "install", "--apply").returncode, 0)
        git(self.repo_copy, "checkout", "-q", self.rev_b)
        self.assertEqual(self.run_cli(home, state, "install", "--apply").returncode, 0)
        git(self.repo_copy, "checkout", "-q", self.rev_c)
        self.assertEqual(self.run_cli(home, state, "install", "--apply").returncode, 0)

        releases = state / "releases"
        self.assertFalse((releases / self.rev_a).exists())
        self.assertTrue((releases / self.rev_b).is_dir())
        self.assertTrue((releases / self.rev_c).is_dir())

    def test_pending_json_recovery_still_works_independently(self):
        home, state = self.setup_home("pending")
        git(self.repo_copy, "checkout", "-q", self.rev_a)
        self.assertEqual(self.run_cli(home, state, "install", "--apply").returncode, 0)

        target = home / ".claude" / "pending-target.txt"
        target.write_bytes(b"new")
        before = harness.load_json(state / "installation.json")
        tx.save_json(
            state / "pending.json",
            {
                "changes": {
                    str(target): {
                        "before": {"kind": "file", "data": "b2xk", "mode": 0o644},
                        "current": {"kind": "file", "data": "bmV3", "mode": 0o644},
                        "routes": ["claude-native"],
                    }
                },
                "result": {"revision": "interrupted"},
            },
        )

        preview = self.run_cli(home, state, "restore")
        self.assertEqual(preview.returncode, 0, msg=preview.stderr)
        self.assertTrue(json.loads(preview.stdout)["interrupted_update"])
        self.assertEqual(target.read_bytes(), b"new")
        self.assertTrue((state / "pending.json").exists())

        recovered = self.run_cli(home, state, "restore", "--apply")
        self.assertEqual(recovered.returncode, 0, msg=recovered.stderr)
        self.assertEqual(target.read_bytes(), b"old")
        self.assertFalse((state / "pending.json").exists())
        self.assertEqual(harness.load_json(state / "installation.json"), before)


if __name__ == "__main__":
    unittest.main()
