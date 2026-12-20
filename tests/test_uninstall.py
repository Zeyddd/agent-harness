"""End-to-end tests for harness uninstall using temporary state and provider folders."""

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import harness  # noqa: E402
import transactions as tx  # noqa: E402
from adapters.bindings import plan  # noqa: E402


def snap_tree(root: Path, *, ignore_dir: Path | None = None) -> dict[str, str]:
    result: dict[str, str] = {}
    ignored = ignore_dir.resolve() if ignore_dir else None
    for current, dirs, files in os.walk(root):
        cur = Path(current)
        if ignored is not None:
            dirs[:] = [d for d in dirs if (cur / d).resolve() != ignored]
        for name in dirs + files:
            path = cur / name
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                result[rel] = f"link:{os.readlink(path)}"
            elif path.is_file():
                result[rel] = f"file:{hashlib.sha256(path.read_bytes()).hexdigest()}"
    return result


def make_fixture_repo(repo: Path, policy_text: str = "# Policy\nRule one.\n") -> str:
    (repo / "policy").mkdir(parents=True, exist_ok=True)
    (repo / "policy" / "personal-policy.md").write_text(policy_text, encoding="utf-8")
    (repo / "config").mkdir(exist_ok=True)
    (repo / "config" / "tool-servers.json").write_text(
        json.dumps({"servers": {"context7": {"apps": ["claude", "codex", "antigravity"], "url": "https://example.test/mcp"}}}),
        encoding="utf-8",
    )
    (repo / "config" / "roles.json").write_text('{"roles": {}}\n', encoding="utf-8")
    for skill in ("alpha", "beta"):
        skill_dir = repo / "skills" / skill
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(f"---\nname: {skill}\n---\nSkill {skill}.\n", encoding="utf-8")
    if not (repo / ".git").exists():
        subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "fixture"],
        check=True,
    )
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, stdout=subprocess.PIPE, text=True
    ).stdout.strip()


class UninstallTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.repo = self.root / "repo"
        self.state = self.root / "state"
        self.home = self.root / "home"
        self.claude = self.home / ".claude"
        self.codex = self.home / ".codex"
        self.agents_skills = self.home / ".agents" / "skills"
        self.gemini = self.home / ".gemini"
        for folder in (self.claude, self.codex, self.gemini):
            folder.mkdir(parents=True)
        self.revision = make_fixture_repo(self.repo)
        self.state.mkdir()

    def _run_harness(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = harness.main(["--state-dir", str(self.state), *args])
        return code, out.getvalue(), err.getvalue()

    def _install(self, config: dict, revision: str | None = None, *, live_root: Path | None = None) -> dict:
        rev = revision or self.revision
        live = live_root or (self.state / "releases" / rev)
        (live / "policy").mkdir(parents=True, exist_ok=True)
        if not (live / "skills").exists():
            # Stage the fixture directly into live_root for fast isolated tests.
            import shutil

            shutil.copytree(self.repo / "policy", live / "policy", dirs_exist_ok=True)
            shutil.copytree(self.repo / "config", live / "config", dirs_exist_ok=True)
            shutil.copytree(self.repo / "skills", live / "skills", dirs_exist_ok=True)
        (self.state / "bindings.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        installation = tx.load_json(self.state / "installation.json", {})
        previous = installation.get("owned", {})
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.claude)}):
            mutations = plan(live, config, self.state, previous, live_root=live)
        changes = tx.differences(mutations, previous)
        routes = {route["id"]: {"revision": rev, "root": str(live)} for route in config["routes"]}
        result = tx.history(installation, changes, checkout=str(self.repo), revision=rev, root=live, routes=routes)
        tx.commit(self.state, changes, result)
        return result

    def _base_config(self, *, delivery: str = "link", merge_guard: dict | None = None) -> dict:
        config = {
            "python": sys.executable,
            "routes": [
                {
                    "id": "claude-native",
                    "provider": "claude",
                    "instruction": str(self.claude / "CLAUDE.md"),
                    "skills": str(self.claude / "skills"),
                    "settings": str(self.claude / "settings.json"),
                    "tool_servers": True,
                    "hooks": True,
                    "helper_agents": True,
                    "skill_delivery": delivery,
                },
                {
                    "id": "codex-native",
                    "provider": "codex",
                    "instruction": str(self.codex / "AGENTS.md"),
                    "skills": str(self.agents_skills),
                    "settings": str(self.codex / "config.toml"),
                    "permission": {"workspace": "profile", "reviewer": "auto_review"},
                    "tool_servers": True,
                    "hooks": True,
                    "shell_env_filter": True,
                    "skill_delivery": delivery,
                },
                {
                    "id": "antigravity-native",
                    "provider": "antigravity",
                    "instruction": str(self.gemini / "AGENTS.md"),
                    "skills": str(self.gemini / "config" / "skills"),
                    "tool_settings": str(self.gemini / "config" / "mcp_config.json"),
                    "tool_servers": True,
                    "skill_delivery": delivery,
                },
            ],
        }
        if merge_guard is not None:
            config["merge_guard"] = merge_guard
        return config

    def test_link_install_preview_and_uninstall_restore_exact_preinstall_state(self):
        # Pre-existing user files including single-line JSON and compact array.
        claude_md = self.claude / "CLAUDE.md"
        claude_md.write_bytes(b"# My rules\nKeep it simple.\n")
        settings = self.claude / "settings.json"
        settings.write_bytes(b'{"theme": "dark", "permissions": {"deny": ["Read(/secrets)"]}}\n')
        codex_toml = self.codex / "config.toml"
        codex_toml.write_bytes(b'model = "sol"\n')
        gitconfig = self.home / ".gitconfig"
        gitconfig.write_bytes(b"[user]\n\tname = Example\n")
        before = snap_tree(self.home)
        before_bytes = {p: p.read_bytes() for p in (claude_md, settings, codex_toml, gitconfig)}

        config = self._base_config(
            delivery="link",
            merge_guard={"git_config": str(gitconfig), "git_hook": "config"},
        )
        with patch("adapters.merge_guard.git_version", return_value=(2, 54)):
            self._install(config)
        self.assertTrue((self.claude / "skills" / "alpha").is_symlink())
        self.assertTrue((self.claude / "agents" / "Explore.md").is_file())
        self.assertTrue((self.codex / "rules" / "agent-harness.rules").is_file())
        after_install = snap_tree(self.home)
        self.assertNotEqual(after_install, before)

        # Preview changes nothing.
        state_before_preview = snap_tree(self.state)
        code, out, err = self._run_harness("uninstall")
        self.assertEqual(code, 0, err)
        preview = json.loads(out)
        self.assertFalse(preview["applied"])
        self.assertEqual(preview["remove_state_dir"], str(self.state))
        self.assertTrue(preview["remove"])
        self.assertTrue(preview["restore"])
        self.assertEqual(snap_tree(self.home), after_install)
        self.assertEqual(snap_tree(self.state), state_before_preview)

        # Apply returns provider folders to exact byte-identical pre-install state and removes state dir.
        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertTrue(report["applied"])
        self.assertEqual(report["kept"], [])
        self.assertFalse(self.state.exists())
        self.assertEqual(snap_tree(self.home), before)
        for path, original in before_bytes.items():
            self.assertEqual(path.read_bytes(), original)

    def test_copy_delivery_uninstall_removes_copied_skills_and_empty_dirs(self):
        (self.claude / "CLAUDE.md").write_bytes(b"My note\n")
        before = snap_tree(self.home)
        self._install(self._base_config(delivery="copy"))
        skill_file = self.claude / "skills" / "alpha" / "SKILL.md"
        self.assertTrue(skill_file.is_file())
        self.assertFalse(skill_file.is_symlink())

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertFalse(self.state.exists())
        self.assertEqual(snap_tree(self.home), before)
        self.assertFalse((self.claude / "skills" / "alpha").exists())
        self.assertFalse((self.claude / "skills" / "beta").exists())
        self.assertFalse((self.agents_skills / "alpha").exists())
        self.assertFalse((self.gemini / "config" / "skills" / "alpha").exists())

    def test_multi_install_uninstall_retires_claims_and_keeps_user_edits(self):
        settings = self.claude / "settings.json"
        settings.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
        codex_toml = self.codex / "config.toml"
        codex_toml.write_text('model = "sol"\n', encoding="utf-8")
        config = self._base_config(delivery="link")
        self._install(config, revision="a" * 40)
        # Second install so previous.owned is non-empty (forces claim-based retirement).
        rev2 = make_fixture_repo(self.repo, "# Policy\nRule two.\n")
        self._install(config, revision=rev2)
        # User edits settings outside harness claims.
        data = json.loads(settings.read_text(encoding="utf-8"))
        data["theme"] = "light"
        settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertFalse(self.state.exists())
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"theme": "light"})
        self.assertEqual(codex_toml.read_text(encoding="utf-8"), 'model = "sol"\n')
        self.assertFalse((self.claude / "CLAUDE.md").exists())
        self.assertFalse((self.codex / "AGENTS.md").exists())
        self.assertFalse((self.gemini / "AGENTS.md").exists())
        self.assertFalse((self.gemini / "config" / "mcp_config.json").exists())

    def test_edited_owned_file_and_claim_are_kept_and_reported(self):
        settings = self.claude / "settings.json"
        settings.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
        claude_md = self.claude / "CLAUDE.md"
        claude_md.write_text("Personal rules.\n", encoding="utf-8")
        config = self._base_config(delivery="copy")
        self._install(config)

        # Edit an owned whole file, a copied skill file, and a managed instruction block.
        explore = self.claude / "agents" / "Explore.md"
        explore.write_text("my custom explore\n", encoding="utf-8")
        copied_skill = self.claude / "skills" / "alpha" / "SKILL.md"
        copied_skill.write_text("my custom alpha\n", encoding="utf-8")
        edited_md = claude_md.read_text(encoding="utf-8").replace("Rule one.", "My edited rule.")
        claude_md.write_text(edited_md, encoding="utf-8")
        # Edit a claimed JSON value.
        data = json.loads(settings.read_text(encoding="utf-8"))
        data["enabledPlugins"]["agent-harness-tools@agent-harness-local"] = False
        settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        kept_paths = {entry["path"] for entry in report["kept"]}
        self.assertIn(str(explore), kept_paths)
        self.assertIn(str(copied_skill), kept_paths)
        self.assertIn(str(claude_md), kept_paths)
        self.assertIn(str(settings), kept_paths)
        self.assertEqual(explore.read_text(encoding="utf-8"), "my custom explore\n")
        self.assertEqual(copied_skill.read_text(encoding="utf-8"), "my custom alpha\n")
        self.assertEqual(claude_md.read_text(encoding="utf-8"), edited_md)
        self.assertEqual(
            json.loads(settings.read_text(encoding="utf-8"))["enabledPlugins"]["agent-harness-tools@agent-harness-local"],
            False,
        )
        # Unedited owned files were still removed.
        self.assertFalse((self.claude / "skills" / "beta" / "SKILL.md").exists())
        # State folder is removed because no kept edited file lives inside state.
        self.assertFalse(self.state.exists())

    def test_edited_file_inside_state_keeps_state_folder(self):
        config = self._base_config(delivery="link")
        config["merge_guard"] = {"git_config": str(self.home / ".gitconfig"), "git_hook": "config"}
        with patch("adapters.merge_guard.git_version", return_value=(2, 54)):
            self._install(config)
        hook_file = self.state / "git-hooks" / "agent-harness-pre-push-guard"
        hook_file.write_text("#!/bin/sh\n# local edit\n", encoding="utf-8")

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertIsNone(report["remove_state_dir"])
        self.assertTrue(self.state.exists())
        self.assertEqual(hook_file.read_text(encoding="utf-8"), "#!/bin/sh\n# local edit\n")
        # Running uninstall again still preserves the edited file and state folder.
        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertTrue(hook_file.exists())
        self.assertTrue(self.state.exists())

    def test_failure_keeps_state_folder_and_reports_reason(self):
        settings = self.claude / "settings.json"
        settings.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
        self._install(self._base_config(delivery="link"))
        settings.write_text("{not valid json", encoding="utf-8")

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 1)
        self.assertTrue(err.strip())
        self.assertTrue(self.state.exists())
        # Existing owned files were not partially removed because planning stopped first.
        self.assertTrue((self.claude / "skills" / "alpha").is_symlink())

    def test_interrupted_uninstall_recovers_and_completes(self):
        before = snap_tree(self.home)
        self._install(self._base_config(delivery="link"))
        installed = snap_tree(self.home)
        alpha = self.claude / "skills" / "alpha"
        beta = self.claude / "skills" / "beta"
        # Simulate a pending uninstall journal after alpha was already removed.
        changes = {
            str(alpha): {"before": tx.snapshot(alpha), "current": {"kind": "missing"}, "routes": ["claude-native"]},
            str(beta): {"before": tx.snapshot(beta), "current": {"kind": "missing"}, "routes": ["claude-native"]},
        }
        alpha.unlink()
        tx.save_json(self.state / "pending.json", {"changes": changes, "result": {"owned": {}}})

        # Preview refuses while interrupted change is pending and touches nothing.
        code, out, err = self._run_harness("uninstall")
        self.assertEqual(code, 1)
        self.assertIn("interrupted", err.lower())
        self.assertFalse(alpha.exists())
        self.assertTrue((self.state / "pending.json").exists())

        # Apply recovers to clean installed state, then completes the uninstall.
        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertTrue(any("recovered" in note.lower() for note in report["notes"]))
        self.assertFalse(self.state.exists())
        self.assertEqual(snap_tree(self.home), before)
        self.assertNotEqual(installed, before)

    def test_uninstall_without_installation_fails_without_removing_state(self):
        marker = self.state / "bindings.json"
        marker.write_text('{"routes": []}\n', encoding="utf-8")
        code, out, err = self._run_harness("uninstall")
        self.assertEqual(code, 1)
        self.assertTrue(marker.exists())
        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 1)
        self.assertTrue(marker.exists())

    def test_preview_on_missing_state_dir_does_not_create_it(self):
        missing = self.root / "never-created"
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = harness.main(["--state-dir", str(missing), "uninstall"])
        self.assertEqual(code, 1)
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
