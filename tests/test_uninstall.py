"""End-to-end tests for harness uninstall using temporary state and provider folders."""

import contextlib
import hashlib
import io
import json
import os
import shutil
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
from adapters.bindings import plan, with_migrated_origins  # noqa: E402


def snap_tree(root: Path, *, ignore_dir: Path | None = None) -> dict[str, str]:
    result: dict[str, str] = {}
    ignored = ignore_dir.resolve() if ignore_dir else None
    for current, dirs, files in os.walk(root):
        cur = Path(current)
        if ignored is not None:
            dirs[:] = [d for d in dirs if (cur / d).resolve() != ignored]
        kept_dirs = []
        for name in dirs:
            path = cur / name
            rel = path.relative_to(root).as_posix()
            if tx.is_link(path):
                result[rel] = f"link:{os.readlink(path)}"
            else:
                result[rel] = "dir"
                kept_dirs.append(name)
        dirs[:] = kept_dirs
        for name in files:
            path = cur / name
            rel = path.relative_to(root).as_posix()
            if tx.is_link(path):
                result[rel] = f"link:{os.readlink(path)}"
            elif path.is_file():
                result[rel] = f"file:{hashlib.sha256(path.read_bytes()).hexdigest()}"
    return result


def make_fixture_repo(repo: Path, policy_text: str = "# Policy\nRule one.\n") -> str:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "LICENSE").write_text("MIT\n", encoding="utf-8")
    (repo / "THIRD_PARTY_NOTICES.md").write_text("# Notices\n", encoding="utf-8")
    (repo / "adapters").mkdir(parents=True, exist_ok=True)
    (repo / "adapters" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "scripts").mkdir(parents=True, exist_ok=True)
    (repo / "scripts" / "harness.py").write_text("# stub\n", encoding="utf-8")
    (repo / "policy").mkdir(parents=True, exist_ok=True)
    (repo / "policy" / "personal-policy.md").write_text(policy_text, encoding="utf-8")
    (repo / "config").mkdir(exist_ok=True)
    (repo / "config" / "tool-servers.json").write_text(
        json.dumps({"servers": {"context7": {"apps": ["claude", "codex", "antigravity"], "url": "https://example.test/mcp"}}}),
        encoding="utf-8",
    )
    (repo / "config" / "roles.json").write_text('{"roles": {}}\n', encoding="utf-8")
    selected = []
    for skill in ("alpha", "beta"):
        skill_dir = repo / "skills" / skill
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(f"---\nname: {skill}\n---\nSkill {skill}.\n", encoding="utf-8")
        selected.append({
            "id": skill,
            "name": skill,
            "description": skill,
            "routing_policy": "automatic_on_demand",
            "routine_advertisement": True,
        })
    (repo / "catalogue").mkdir(exist_ok=True)
    (repo / "catalogue" / "selected-skills.json").write_text(
        json.dumps({
            "counts": {"total_selected": len(selected)},
            "commonly_advertised": [item["name"] for item in selected],
            "task_selected": selected,
            "intent_selected_modes": [],
            "manual_only": [],
        }),
        encoding="utf-8",
    )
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
        if not live.exists():
            live.parent.mkdir(parents=True, exist_ok=True)
            with tx.staging_dir(self.state, "stage-") as tmp:
                staged = harness.extract_revision(self.repo, rev, tmp)
                staged.replace(live)
        (self.state / "bindings.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        installation = tx.load_json(self.state / "installation.json", {})
        previous = installation.get("owned", {})
        plan_previous = with_migrated_origins(installation)
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.claude)}):
            mutations = plan(
                live, config, self.state, plan_previous,
                live_root=live, retired_origins=installation.get("retired_origins"),
            )
        changes = tx.differences(mutations, previous)
        routes = {route["id"]: {"revision": rev, "root": str(live)} for route in config["routes"]}
        result = tx.history(
            installation, changes, checkout=str(self.repo), revision=rev, root=live,
            routes=routes, mutations=mutations,
        )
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
        self.assertTrue(tx.is_link(self.claude / "skills" / "alpha"))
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
        self.assertFalse(tx.is_link(skill_file))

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
        self._install(config, revision=self.revision)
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
        self.assertTrue(tx.is_link(self.claude / "skills" / "alpha"))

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
        tx.write(alpha, {"kind": "missing"})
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

    def test_edit_inside_linked_skill_keeps_state_folder_and_reports_path(self):
        self._install(self._base_config(delivery="link"))
        linked_skill = self.claude / "skills" / "alpha" / "SKILL.md"
        edited = linked_skill.read_text(encoding="utf-8") + "\nMy personal edit.\n"
        linked_skill.write_text(edited, encoding="utf-8")
        release_skill = self.state / "releases" / self.revision / "skills" / "alpha" / "SKILL.md"

        code, out, err = self._run_harness("uninstall")
        self.assertEqual(code, 0, err)
        preview = json.loads(out)
        self.assertIsNone(preview["remove_state_dir"])
        self.assertIn(str(release_skill), {entry["path"] for entry in preview["kept"]})

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertIsNone(report["remove_state_dir"])
        self.assertTrue(self.state.exists())
        self.assertEqual(release_skill.read_text(encoding="utf-8"), edited)

    def test_edit_outside_managed_block_in_state_instruction_keeps_state_folder(self):
        t3_instruction = self.state / "instructions" / "claude-t3.md"
        config = self._base_config(delivery="link")
        config["routes"].append({
            "id": "claude-t3",
            "provider": "claude",
            "t3_delegation": True,
            "instruction": str(t3_instruction),
        })
        self._install(config)
        t3_instruction.write_text(
            t3_instruction.read_text(encoding="utf-8") + "\nMy personal note outside the block.\n",
            encoding="utf-8",
        )

        code, out, err = self._run_harness("uninstall")
        self.assertEqual(code, 0, err)
        preview = json.loads(out)
        self.assertIsNone(preview["remove_state_dir"])
        self.assertIn(str(t3_instruction), {entry["path"] for entry in preview["kept"]})

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertIsNone(report["remove_state_dir"])
        self.assertTrue(self.state.exists())
        self.assertIn("My personal note outside the block.", t3_instruction.read_text(encoding="utf-8"))

    def test_second_install_preserves_original_empty_containers_and_no_trailing_newline(self):
        t3_settings = self.home / ".t3" / "userdata" / "settings.json"
        t3_settings.parent.mkdir(parents=True)
        t3_settings.write_bytes(b"{}")
        claude_settings = self.claude / "settings.json"
        claude_settings.write_bytes(b'{"permissions": {"deny": []}}\n')
        claude_md = self.claude / "CLAUDE.md"
        claude_md.write_bytes(b"# My rules")
        gitconfig = self.home / ".gitconfig"
        before = snap_tree(self.home)

        config = self._base_config(delivery="link")
        config["routes"].append({"id": "t3-defaults", "provider": "claude", "t3_settings": str(t3_settings)})
        self._install(config, revision=self.revision)

        config["merge_guard"] = {"git_config": str(gitconfig), "git_hook": "config"}
        rev2 = make_fixture_repo(self.repo, "# Policy\nRule two.\n")
        with patch("adapters.merge_guard.git_version", return_value=(2, 54)):
            self._install(config, revision=rev2)

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertFalse(self.state.exists())
        self.assertTrue(t3_settings.exists())
        self.assertEqual(t3_settings.read_bytes(), b"{}")
        self.assertTrue(claude_settings.exists())
        self.assertEqual(claude_settings.read_bytes(), b'{"permissions": {"deny": []}}\n')
        self.assertTrue(claude_md.exists())
        self.assertEqual(claude_md.read_bytes(), b"# My rules")
        self.assertEqual(snap_tree(self.home), before)

    def test_second_install_with_user_edit_keeps_preexisting_empty_container(self):
        claude_settings = self.claude / "settings.json"
        claude_settings.write_text('{\n  "theme": "dark",\n  "permissions": {\n    "deny": []\n  }\n}\n', encoding="utf-8")
        config = self._base_config(delivery="link")
        self._install(config, revision=self.revision)
        config["merge_guard"] = {"git_config": str(self.home / ".gitconfig"), "git_hook": "config"}
        rev2 = make_fixture_repo(self.repo, "# Policy\nRule two.\n")
        with patch("adapters.merge_guard.git_version", return_value=(2, 54)):
            self._install(config, revision=rev2)
        data = json.loads(claude_settings.read_text(encoding="utf-8"))
        data["theme"] = "light"
        claude_settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertFalse(self.state.exists())
        after = json.loads(claude_settings.read_text(encoding="utf-8"))
        self.assertEqual(after, {"theme": "light", "permissions": {"deny": []}})

    def test_preexisting_enforced_deny_rule_is_preserved_on_uninstall(self):
        rule = "Bash(git push *--force*)"
        settings = self.claude / "settings.json"
        settings.write_text(
            json.dumps({"theme": "dark", "permissions": {"deny": [rule]}}, indent=2) + "\n",
            encoding="utf-8",
        )
        config = self._base_config(
            delivery="link",
            merge_guard={"git_config": str(self.home / ".gitconfig"), "git_hook": "config"},
        )
        with patch("adapters.merge_guard.git_version", return_value=(2, 54)):
            self._install(config)

        data = json.loads(settings.read_text(encoding="utf-8"))
        data["theme"] = "light"
        settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertFalse(self.state.exists())
        after = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(after["theme"], "light")
        self.assertEqual(after.get("permissions", {}).get("deny"), [rule])

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0, "POSIX non-root chmod test")
    def test_failed_state_cleanup_keeps_recovery_record_and_is_retryable(self):
        deps = self.state / "installer-deps"
        deps.mkdir()
        (deps / "marker.txt").write_text("dep\n", encoding="utf-8")
        self._install(self._base_config(delivery="link"))
        deps.chmod(0o500)
        self.addCleanup(lambda: deps.chmod(0o700) if deps.exists() else None)

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 1)
        self.assertTrue(self.state.exists())
        self.assertTrue((self.state / "installation.json").exists())
        self.assertTrue((self.state / "bindings.json").exists())
        self.assertTrue((self.state / "pending.json").exists())

        # Concurrent install is blocked while cleanup is pending.
        install_code, _, install_err = self._run_harness("install", "--checkout", str(self.repo), "--apply")
        self.assertEqual(install_code, 1)
        self.assertIn("uninstall", install_err.lower())

        deps.chmod(0o700)
        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertFalse(self.state.exists())

    def test_interrupted_state_cleanup_recovers_and_completes(self):
        before = snap_tree(self.home)
        self._install(self._base_config(delivery="link"))
        # First remove owned entries cleanly, then simulate a crash mid state cleanup.
        tx.save_json(self.state / "pending.json", {"phase": "cleanup"})
        partial = self.state / "releases" / self.revision / "LICENSE"
        if partial.exists():
            partial.unlink()

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertFalse(self.state.exists())
        self.assertEqual(snap_tree(self.home), before)

    def test_state_cleanup_holds_installer_lock(self):
        self._install(self._base_config(delivery="link"))
        real_rmtree = shutil.rmtree
        lock_busy = []

        def checking_rmtree(path, *args, **kwargs):
            try:
                with tx.locked(self.state):
                    lock_busy.append(False)
            except OSError:
                lock_busy.append(True)
            return real_rmtree(path, *args, **kwargs)

        with patch("uninstall.shutil.rmtree", side_effect=checking_rmtree):
            code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertTrue(lock_busy, "expected state cleanup to remove directories via rmtree")
        self.assertTrue(all(lock_busy), "installer lock was released before state cleanup finished")
        self.assertFalse(self.state.exists())

    def test_directory_cleanup_removes_only_harness_created_dirs(self):
        user_agents = self.claude / "agents"
        user_agents.mkdir()
        before = snap_tree(self.home)
        self._install(self._base_config(delivery="link"))
        self.assertTrue((self.claude / "skills").is_dir())
        self.assertTrue(self.agents_skills.is_dir())
        self.assertTrue((self.gemini / "config" / "skills").is_dir())

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertFalse(self.state.exists())
        self.assertTrue(user_agents.is_dir())
        self.assertFalse((self.claude / "skills").exists())
        self.assertFalse(self.agents_skills.exists())
        self.assertFalse((self.gemini / "config" / "skills").exists())
        self.assertEqual(snap_tree(self.home), before)

    def test_edited_array_entry_is_kept_and_reported(self):
        settings = self.claude / "settings.json"
        settings.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
        self._install(self._base_config(delivery="link"))
        data = json.loads(settings.read_text(encoding="utf-8"))
        data["hooks"]["PreToolUse"][0]["matcher"] = "Bash"
        settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

        code, out, err = self._run_harness("uninstall")
        self.assertEqual(code, 0, err)
        preview = json.loads(out)
        self.assertTrue(
            any(entry["path"] == str(settings) and "hooks.PreToolUse" in entry["reason"] for entry in preview["kept"]),
            preview["kept"],
        )

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertTrue(
            any(entry["path"] == str(settings) and "hooks.PreToolUse" in entry["reason"] for entry in report["kept"]),
            report["kept"],
        )
        after = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(after["hooks"]["PreToolUse"][0]["matcher"], "Bash")

    def test_older_record_lacking_metadata_is_conservative(self):
        rule = "Bash(git push *--force*)"
        settings = self.claude / "settings.json"
        settings.write_text(json.dumps({"permissions": {"deny": [rule]}}, indent=2) + "\n", encoding="utf-8")
        user_agents = self.claude / "agents"
        user_agents.mkdir()
        t3_settings = self.home / ".t3" / "userdata" / "settings.json"
        t3_settings.parent.mkdir(parents=True)
        t3_settings.write_text("{}\n", encoding="utf-8")
        config = self._base_config(
            delivery="link",
            merge_guard={"git_config": str(self.home / ".gitconfig"), "git_hook": "config"},
        )
        config["routes"].append({"id": "t3-defaults", "provider": "claude", "t3_settings": str(t3_settings)})
        with patch("adapters.merge_guard.git_version", return_value=(2, 54)):
            self._install(config)

        # Strip new metadata to simulate an older installation.json.
        record_path = self.state / "installation.json"
        installation = tx.load_json(record_path)
        installation.pop("created_dirs", None)
        installation["previous"] = None
        for entry in installation["owned"].values():
            entry.pop("origin", None)
            if "claims" in entry:
                entry["claims"].pop("preexisting", None)
        tx.save_json(record_path, installation)

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertTrue(user_agents.is_dir())
        self.assertTrue(t3_settings.exists())
        after = json.loads(settings.read_text(encoding="utf-8"))
        self.assertIn(rule, after.get("permissions", {}).get("deny", []))
        self.assertTrue(report["kept"])

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0, "POSIX non-root chmod test")
    def test_finding1_resuming_cleanup_keeps_new_state_file_and_edited_release_skill(self):
        deps = self.state / "installer-deps"
        deps.mkdir()
        (deps / "marker.txt").write_text("dep\n", encoding="utf-8")
        self._install(self._base_config(delivery="link"))
        deps.chmod(0o500)
        self.addCleanup(lambda: deps.chmod(0o700) if deps.exists() else None)

        code, _, _ = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 1)
        deps.chmod(0o700)

        # User adds a personal file inside state between retry attempts.
        personal = self.state / "personal-notes.txt"
        personal.write_text("keep me\n", encoding="utf-8")
        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertIsNone(report["remove_state_dir"])
        self.assertIn(str(personal), {entry["path"] for entry in report["kept"]})
        self.assertTrue(personal.exists())
        self.assertEqual(personal.read_text(encoding="utf-8"), "keep me\n")

        # Remove personal file, edit an installed release SKILL.md, and retry.
        personal.unlink()
        release_skill = self.state / "releases" / self.revision / "skills" / "alpha" / "SKILL.md"
        edited_skill = release_skill.read_text(encoding="utf-8") + "\nuser edit\n"
        release_skill.write_text(edited_skill, encoding="utf-8")
        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertIsNone(report["remove_state_dir"])
        self.assertIn(str(release_skill), {entry["path"] for entry in report["kept"]})
        self.assertEqual(release_skill.read_text(encoding="utf-8"), edited_skill)

    def test_finding2_upgrade_from_old_record_preserves_preexisting_deny_rule(self):
        rule = "Bash(git push *--force*)"
        settings = self.claude / "settings.json"
        settings.write_text(
            json.dumps({"theme": "dark", "permissions": {"deny": [rule]}}, indent=2) + "\n",
            encoding="utf-8",
        )
        config = self._base_config(
            delivery="link",
            merge_guard={"git_config": str(self.home / ".gitconfig"), "git_hook": "config"},
        )
        with patch("adapters.merge_guard.git_version", return_value=(2, 54)):
            self._install(config, revision=self.revision)

        # Simulate an installation written by the older origin/main installer (no origin/preexisting/created_dirs).
        record_path = self.state / "installation.json"
        installation = tx.load_json(record_path)
        installation.pop("created_dirs", None)
        installation["previous"] = None
        for entry in installation["owned"].values():
            entry.pop("origin", None)
            if "claims" in entry:
                entry["claims"].pop("preexisting", None)
        tx.save_json(record_path, installation)

        # Upgrade with the new installer, then uninstall.
        rev2 = make_fixture_repo(self.repo, "# Policy\nRule two.\n")
        with patch("adapters.merge_guard.git_version", return_value=(2, 54)):
            self._install(config, revision=rev2)

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        after = json.loads(settings.read_text(encoding="utf-8"))
        self.assertIn(rule, after.get("permissions", {}).get("deny", []))

    def test_finding3_jsonc_comment_in_harness_created_file_is_kept_and_reported(self):
        mcp_jsonc = self.gemini / "config" / "mcp_config.jsonc"
        config = self._base_config(delivery="link")
        config["routes"][2]["tool_settings"] = str(mcp_jsonc)
        self._install(config)
        self.assertTrue(mcp_jsonc.exists())

        commented = mcp_jsonc.read_text(encoding="utf-8").replace(
            "{\n", "{\n  // my personal comment\n", 1
        )
        mcp_jsonc.write_text(commented, encoding="utf-8")

        code, out, err = self._run_harness("uninstall")
        self.assertEqual(code, 0, err)
        preview = json.loads(out)
        self.assertIn(str(mcp_jsonc), {entry["path"] for entry in preview["kept"]})

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertIn(str(mcp_jsonc), {entry["path"] for entry in report["kept"]})
        self.assertTrue(mcp_jsonc.exists())
        self.assertIn("// my personal comment", mcp_jsonc.read_text(encoding="utf-8"))
        self.assertNotIn("context7", mcp_jsonc.read_text(encoding="utf-8"))

    def test_finding3_trailing_jsonc_comment_is_kept_when_last_key_removed(self):
        mcp_jsonc = self.gemini / "config" / "mcp_config.jsonc"
        config = self._base_config(delivery="link")
        config["routes"][2]["tool_settings"] = str(mcp_jsonc)
        self._install(config)
        text = mcp_jsonc.read_text(encoding="utf-8")
        # Add a trailing inline comment after the only top-level key's value.
        idx = text.rfind("}")
        commented = text[:idx] + " // keep trailing\n" + text[idx:]
        mcp_jsonc.write_text(commented, encoding="utf-8")

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertIn(str(mcp_jsonc), {entry["path"] for entry in report["kept"]})
        self.assertTrue(mcp_jsonc.exists())
        self.assertIn("// keep trailing", mcp_jsonc.read_text(encoding="utf-8"))
        self.assertNotIn("context7", mcp_jsonc.read_text(encoding="utf-8"))

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0, "POSIX non-root chmod test")
    def test_finding4a_readonly_state_parent_keeps_recovery_records_for_retry(self):
        state_parent = self.root / "state-parent"
        state_parent.mkdir()
        self.state = state_parent / "state"
        self.state.mkdir()
        self._install(self._base_config(delivery="link"))
        state_parent.chmod(0o500)
        self.addCleanup(lambda: state_parent.chmod(0o700) if state_parent.exists() else None)

        code, _, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 1)
        self.assertTrue(err.strip())
        self.assertTrue(self.state.exists())
        self.assertTrue((self.state / "installation.json").exists())
        self.assertTrue((self.state / "bindings.json").exists())
        self.assertTrue((self.state / "pending.json").exists())

        state_parent.chmod(0o700)
        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertFalse(self.state.exists())

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0, "POSIX non-root chmod test")
    def test_finding4b_readonly_skills_parent_fails_and_keeps_state_for_retry(self):
        skills_parent = self.home / "skills-parent"
        skills_parent.mkdir()
        skills_dir = skills_parent / "skills"
        config = self._base_config(delivery="link")
        config["routes"][0]["skills"] = str(skills_dir)
        self._install(config)
        self.assertTrue(skills_dir.is_dir())
        skills_parent.chmod(0o500)
        self.addCleanup(lambda: skills_parent.chmod(0o700) if skills_parent.exists() else None)

        code, _, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 1)
        self.assertTrue(err.strip())
        self.assertTrue(self.state.exists())
        self.assertTrue((self.state / "installation.json").exists())

        skills_parent.chmod(0o700)
        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertFalse(skills_dir.exists())
        self.assertFalse(self.state.exists())

    def test_finding5_preexisting_antigravity_guard_entry_is_restored(self):
        hooks = self.gemini / "config" / "hooks.json"
        hooks.parent.mkdir(parents=True, exist_ok=True)
        original = json.dumps({"agent-harness-guard": {"PreToolUse": []}}, indent=2) + "\n"
        hooks.write_text(original, encoding="utf-8")
        config = self._base_config(
            delivery="link",
            merge_guard={"git_config": str(self.home / ".gitconfig"), "git_hook": "config"},
        )
        with patch("adapters.merge_guard.git_version", return_value=(2, 54)):
            self._install(config)
        self.assertNotEqual(hooks.read_text(encoding="utf-8"), original)

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertTrue(hooks.exists())
        self.assertEqual(hooks.read_text(encoding="utf-8"), original)

    def test_finding6_reinstall_still_reports_edited_claude_hook_on_uninstall(self):
        settings = self.claude / "settings.json"
        settings.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
        config = self._base_config(delivery="link")
        self._install(config, revision=self.revision)
        data = json.loads(settings.read_text(encoding="utf-8"))
        data["hooks"]["PreToolUse"][0]["matcher"] = "Bash"
        settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

        # Reinstall re-adds the guard hook alongside the edited Bash hook.
        rev2 = make_fixture_repo(self.repo, "# Policy\nRule two.\n")
        self._install(config, revision=rev2)

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertTrue(
            any(entry["path"] == str(settings) and "hooks.PreToolUse" in entry["reason"] for entry in report["kept"]),
            report["kept"],
        )
        after = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(after["hooks"]["PreToolUse"][0]["matcher"], "Bash")

    def test_finding7a_zero_byte_preexisting_settings_json_restores_exactly(self):
        settings = self.claude / "settings.json"
        settings.write_bytes(b"")
        self._install(self._base_config(delivery="link"))
        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertTrue(settings.exists())
        self.assertEqual(settings.read_bytes(), b"")

    def test_finding7b_claude_md_ending_in_two_newlines_restores_exactly(self):
        claude_md = self.claude / "CLAUDE.md"
        original = b"# My rules\n\n"
        claude_md.write_bytes(original)
        self._install(self._base_config(delivery="link"))
        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertTrue(claude_md.exists())
        self.assertEqual(claude_md.read_bytes(), original)

    def test_finding7c_disable_merge_guard_reinstall_uninstall_removes_empty_deny(self):
        before = snap_tree(self.home)
        config = self._base_config(
            delivery="link",
            merge_guard={"git_config": str(self.home / ".gitconfig"), "git_hook": "config"},
        )
        with patch("adapters.merge_guard.git_version", return_value=(2, 54)):
            self._install(config, revision=self.revision)
        config_no_guard = self._base_config(delivery="link")
        rev2 = make_fixture_repo(self.repo, "# Policy\nRule two.\n")
        self._install(config_no_guard, revision=rev2)

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertFalse((self.claude / "settings.json").exists())
        self.assertEqual(snap_tree(self.home), before)

    def test_finding7d_remove_provider_reinstall_uninstall_leaves_no_residue(self):
        before = snap_tree(self.home)
        full_config = self._base_config(delivery="link")
        self._install(full_config, revision=self.revision)

        without_claude = self._base_config(delivery="link")
        without_claude["routes"] = [r for r in without_claude["routes"] if r["provider"] != "claude"]
        rev2 = make_fixture_repo(self.repo, "# Policy\nRule two.\n")
        self._install(without_claude, revision=rev2)

        # Re-add Claude, reinstall, then uninstall.
        rev3 = make_fixture_repo(self.repo, "# Policy\nRule three.\n")
        self._install(full_config, revision=rev3)

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertFalse((self.claude / "CLAUDE.md").exists())
        self.assertFalse((self.claude / "settings.json").exists())
        self.assertEqual(snap_tree(self.home), before)

    def test_finding7d_remove_provider_then_uninstall_directly_leaves_no_residue(self):
        before = snap_tree(self.home)
        full_config = self._base_config(delivery="link")
        self._install(full_config, revision=self.revision)

        without_claude = self._base_config(delivery="link")
        without_claude["routes"] = [r for r in without_claude["routes"] if r["provider"] != "claude"]
        rev2 = make_fixture_repo(self.repo, "# Policy\nRule two.\n")
        self._install(without_claude, revision=rev2)

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertFalse((self.claude / "CLAUDE.md").exists())
        self.assertFalse((self.claude / "settings.json").exists())
        self.assertEqual(snap_tree(self.home), before)

    def test_finding8_redirected_state_link_is_kept_and_not_deleted(self):
        self._install(self._base_config(delivery="link"))
        external = self.root / "external-target"
        external.mkdir()
        active = self.state / "active"
        active.unlink()
        active.symlink_to(external)

        code, out, err = self._run_harness("uninstall")
        self.assertEqual(code, 0, err)
        preview = json.loads(out)
        self.assertIsNone(preview["remove_state_dir"])
        self.assertIn(str(active), {entry["path"] for entry in preview["kept"]})

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertIsNone(report["remove_state_dir"])
        self.assertTrue(tx.is_link(active))
        self.assertEqual(tx.snapshot(active), {"kind": "link", "target": str(external)})
        self.assertTrue(self.state.exists())
        self.assertTrue(external.is_dir())

    def test_r3_finding1_upgrade_migrates_origin_and_preexisting_from_previous_changes(self):
        hooks = self.gemini / "config" / "hooks.json"
        hooks.parent.mkdir(parents=True, exist_ok=True)
        hooks_original = b'{"agent-harness-guard":{"PreToolUse":[]}}'
        hooks.write_bytes(hooks_original)

        claude_md = self.claude / "CLAUDE.md"
        claude_md_original = b"# My rules\n\n"
        claude_md.write_bytes(claude_md_original)

        codex_md = self.codex / "AGENTS.md"
        codex_md_original = b"# No newline"
        codex_md.write_bytes(codex_md_original)

        settings = self.claude / "settings.json"
        config = self._base_config(
            delivery="link",
            merge_guard={"git_config": str(self.home / ".gitconfig"), "git_hook": "config"},
        )
        with patch("adapters.merge_guard.git_version", return_value=(2, 54)):
            self._install(config, revision=self.revision)

        # Simulate an installation written by origin/main: no origin/preexisting/created_dirs,
        # while previous.owned is {} and previous.changes carries the exact pre-install snapshots.
        record_path = self.state / "installation.json"
        installation = tx.load_json(record_path)
        installation.pop("created_dirs", None)
        installation.pop("retired_origins", None)
        for entry in installation["owned"].values():
            entry.pop("origin", None)
            if "claims" in entry:
                entry["claims"].pop("preexisting", None)
        prev = installation["previous"]
        prev.pop("created_dirs", None)
        prev.pop("retired_origins", None)
        for entry in prev.get("owned", {}).values():
            entry.pop("origin", None)
        tx.save_json(record_path, installation)

        rev2 = make_fixture_repo(self.repo, "# Policy\nRule two.\n")
        with patch("adapters.merge_guard.git_version", return_value=(2, 54)):
            self._install(config, revision=rev2)

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertEqual(hooks.read_bytes(), hooks_original)
        self.assertEqual(claude_md.read_bytes(), claude_md_original)
        self.assertEqual(codex_md.read_bytes(), codex_md_original)
        self.assertFalse(settings.exists(), f"settings.json left behind: {settings.read_text() if settings.exists() else ''}")

    def test_r3_finding1_direct_uninstall_uses_previous_changes_evidence(self):
        hooks = self.gemini / "config" / "hooks.json"
        hooks.parent.mkdir(parents=True, exist_ok=True)
        hooks_original = b'{"agent-harness-guard":{"PreToolUse":[]}}'
        hooks.write_bytes(hooks_original)

        claude_md = self.claude / "CLAUDE.md"
        claude_md_original = b"# No newline"
        claude_md.write_bytes(claude_md_original)

        settings = self.claude / "settings.json"
        config = self._base_config(
            delivery="link",
            merge_guard={"git_config": str(self.home / ".gitconfig"), "git_hook": "config"},
        )
        with patch("adapters.merge_guard.git_version", return_value=(2, 54)):
            self._install(config, revision=self.revision)

        record_path = self.state / "installation.json"
        installation = tx.load_json(record_path)
        installation.pop("created_dirs", None)
        installation.pop("retired_origins", None)
        for entry in installation["owned"].values():
            entry.pop("origin", None)
            if "claims" in entry:
                entry["claims"].pop("preexisting", None)
        tx.save_json(record_path, installation)

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertEqual(hooks.read_bytes(), hooks_original)
        self.assertEqual(claude_md.read_bytes(), claude_md_original)
        self.assertFalse(settings.exists())

    def test_r3_finding2_changing_antigravity_grants_on_upgrade_keeps_user_rule(self):
        ag_settings = self.gemini / "settings.json"
        ag_settings.write_text(
            json.dumps({"permissions": {"allow": ["mcp(local/search)"]}}, indent=2) + "\n",
            encoding="utf-8",
        )
        config = self._base_config(delivery="link")
        config["routes"][2]["settings"] = str(ag_settings)
        config["routes"][2]["permission"] = {"mode": "auto", "allow_tools": ["local/search"]}
        self._install(config, revision=self.revision)

        # Simulate an older record with unknown historical ownership (no origin/preexisting/previous).
        record_path = self.state / "installation.json"
        installation = tx.load_json(record_path)
        installation.pop("created_dirs", None)
        installation["previous"] = None
        for entry in installation["owned"].values():
            entry.pop("origin", None)
            if "claims" in entry:
                entry["claims"].pop("preexisting", None)
        tx.save_json(record_path, installation)

        updated = self._base_config(delivery="link")
        updated["routes"][2]["settings"] = str(ag_settings)
        updated["routes"][2]["permission"] = {"mode": "auto", "allow_tools": []}
        rev2 = make_fixture_repo(self.repo, "# Policy\nRule two.\n")
        self._install(updated, revision=rev2)

        after_upgrade = json.loads(ag_settings.read_text(encoding="utf-8"))
        self.assertIn("mcp(local/search)", after_upgrade.get("permissions", {}).get("allow", []))

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        after_uninstall = json.loads(ag_settings.read_text(encoding="utf-8"))
        self.assertIn("mcp(local/search)", after_uninstall.get("permissions", {}).get("allow", []))

    def test_r3_finding3_jsonc_inline_and_before_comments_survive_uninstall(self):
        mcp_jsonc = self.gemini / "config" / "mcp_config.jsonc"
        config = self._base_config(delivery="link")
        config["routes"][2]["tool_settings"] = str(mcp_jsonc)
        self._install(config)

        # Inline comment after generated serverUrl value.
        text = mcp_jsonc.read_text(encoding="utf-8")
        commented = text.replace(
            '"https://example.test/mcp"',
            '"https://example.test/mcp" // keep inline',
        )
        mcp_jsonc.write_text(commented, encoding="utf-8")

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertTrue(mcp_jsonc.exists())
        after = mcp_jsonc.read_text(encoding="utf-8")
        self.assertIn("// keep inline", after)
        self.assertNotIn("context7", after)

    def test_r3_finding3_jsonc_comment_before_managed_entry_survives_uninstall(self):
        mcp_jsonc = self.gemini / "config" / "mcp_config.jsonc"
        mcp_jsonc.parent.mkdir(parents=True, exist_ok=True)
        mcp_jsonc.write_text('{\n  "mcpServers": {\n    "user": {}\n  }\n}\n', encoding="utf-8")
        config = self._base_config(delivery="link")
        config["routes"][2]["tool_settings"] = str(mcp_jsonc)
        self._install(config)

        text = mcp_jsonc.read_text(encoding="utf-8")
        commented = text.replace('"context7":', '// comment before context7\n    "context7":', 1)
        mcp_jsonc.write_text(commented, encoding="utf-8")

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        after = mcp_jsonc.read_text(encoding="utf-8")
        self.assertIn("// comment before context7", after)
        self.assertNotIn('"context7"', after)
        self.assertIn('"user": {}', after)

    def test_r3_finding3_jsonc_comment_before_middle_managed_entry_stays_valid(self):
        mcp_jsonc = self.gemini / "config" / "mcp_config.jsonc"
        mcp_jsonc.parent.mkdir(parents=True, exist_ok=True)
        mcp_jsonc.write_text('{\n  "mcpServers": {\n    "first": {}\n  }\n}\n', encoding="utf-8")
        config = self._base_config(delivery="link")
        config["routes"][2]["tool_settings"] = str(mcp_jsonc)
        self._install(config)

        text = mcp_jsonc.read_text(encoding="utf-8")
        text = text.replace('"context7":', '// comment before middle\n    "context7":', 1)
        text = text.replace('\n  }\n}', ',\n    "last": {}\n  }\n}', 1)
        mcp_jsonc.write_text(text, encoding="utf-8")

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        after = mcp_jsonc.read_text(encoding="utf-8")
        self.assertIn("// comment before middle", after)
        self.assertNotIn('"context7"', after)
        self.assertIn('"first": {}', after)
        self.assertIn('"last": {}', after)

    def test_r3_finding3_preexisting_compact_jsonc_restores_byte_for_byte(self):
        mcp_jsonc = self.gemini / "config" / "mcp_config.jsonc"
        mcp_jsonc.parent.mkdir(parents=True, exist_ok=True)
        original = b'{"mcpServers":{"user":{}}}'
        mcp_jsonc.write_bytes(original)
        config = self._base_config(delivery="link")
        config["routes"][2]["tool_settings"] = str(mcp_jsonc)
        self._install(config)

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertTrue(mcp_jsonc.exists())
        self.assertEqual(mcp_jsonc.read_bytes(), original)

    def test_r3_finding4_killed_before_lock_remove_dir_is_still_retryable(self):
        self._install(self._base_config(delivery="link"))

        with patch.object(tx._StateLock, "remove_dir", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self._run_harness("uninstall", "--apply")

        self.assertEqual([p.name for p in self.state.iterdir()], ["installer.lock"])

        # Preview recognizes interrupted cleanup instead of reporting no installation.
        code, _, err = self._run_harness("uninstall")
        self.assertEqual(code, 1)
        self.assertIn("interrupted uninstall", err.lower())

        # Retry completes cleanup and removes state directory.
        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        self.assertFalse(self.state.exists())

    def test_r3_finding4_marked_cleanup_refuses_to_delete_unexpected_file(self):
        self._install(self._base_config(delivery="link"))
        with patch.object(tx._StateLock, "remove_dir", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self._run_harness("uninstall", "--apply")
        extra = self.state / "keep-me.txt"
        extra.write_text("user data\n", encoding="utf-8")

        code, _, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 1)
        self.assertIn("unexpected", err.lower())
        self.assertTrue(extra.exists())
        self.assertEqual(extra.read_text(encoding="utf-8"), "user data\n")

    def test_r3_finding5_personal_edit_plus_noop_reinstall_preserves_rollback_record(self):
        settings = self.claude / "settings.json"
        claude_md = self.claude / "CLAUDE.md"
        config_no_guard = {
            "python": sys.executable,
            "routes": [self._base_config(delivery="link")["routes"][0]],
        }
        config_with_guard = {
            **config_no_guard,
            "merge_guard": {"git_config": str(self.home / ".gitconfig"), "git_hook": "config"},
        }
        with patch("adapters.merge_guard.git_version", return_value=(2, 54)):
            self._install(config_no_guard, revision=self.revision)
            self._install(config_with_guard, revision=self.revision)
        self.assertTrue(json.loads(settings.read_text(encoding="utf-8")).get("permissions", {}).get("deny"))

        # Append personal notes outside managed block in CLAUDE.md.
        claude_md.write_text(claude_md.read_text(encoding="utf-8") + "\n# My personal note\nKeep me.\n", encoding="utf-8")

        # Reinstall without changing bindings via apply_revision (same path as CLI).
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.claude)}), \
                patch("adapters.merge_guard.git_version", return_value=(2, 54)), \
                patch.object(harness, "ROOT", self.repo), \
                patch.object(harness, "prune_releases"):
            code, out, err = self._run_harness("install", "--apply")
        self.assertEqual(code, 0, err)
        plan_json = json.loads(out.split("\n{", 1)[0])
        self.assertNotIn(str(claude_md), plan_json["planned_paths"])

        # Restore must still roll back the merge guard while keeping personal notes.
        with patch("adapters.merge_guard.git_version", return_value=(2, 54)):
            code, out, err = self._run_harness("restore", "--apply")
        self.assertEqual(code, 0, err)
        if settings.exists():
            self.assertFalse(json.loads(settings.read_text(encoding="utf-8")).get("permissions", {}).get("deny"))
        self.assertIn("# My personal note\nKeep me.\n", claude_md.read_text(encoding="utf-8"))

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0, "POSIX non-root chmod test")
    def test_r3_finding6a_restore_keeps_cleanup_info_when_prune_dirs_fails(self):
        skills_parent = self.home / "skills-parent"
        skills_parent.mkdir()
        skills_dir = skills_parent / "skills"
        config_v1 = {"python": sys.executable, "routes": [self._base_config(delivery="link")["routes"][1]]}
        config_v2 = self._base_config(delivery="link")
        config_v2["routes"][0]["skills"] = str(skills_dir)

        self._install(config_v1, revision=self.revision)
        rev2 = make_fixture_repo(self.repo, "# Policy\nRule two.\n")
        self._install(config_v2, revision=rev2)
        self.assertTrue(skills_dir.is_dir())

        skills_parent.chmod(0o500)
        self.addCleanup(lambda: skills_parent.chmod(0o700) if skills_parent.exists() else None)
        code, _, err = self._run_harness("restore", "--apply")
        self.assertEqual(code, 1)
        self.assertTrue(err.strip())
        self.assertTrue((self.state / "pending.json").exists())

        skills_parent.chmod(0o700)
        code, _, err = self._run_harness("restore", "--apply")
        self.assertEqual(code, 0, err)
        self.assertFalse(skills_dir.exists())
        self.assertFalse((self.state / "pending.json").exists())

    def test_r3_finding6b_interrupted_restore_finishes_pruning_dirs_on_recovery(self):
        config_v1 = {"python": sys.executable, "routes": [self._base_config(delivery="link")["routes"][1]]}
        config_v2 = self._base_config(delivery="link")
        self._install(config_v1, revision=self.revision)
        rev2 = make_fixture_repo(self.repo, "# Policy\nRule two.\n")
        self._install(config_v2, revision=rev2)
        claude_agents = self.claude / "agents"
        claude_skills = self.claude / "skills"
        self.assertTrue(claude_agents.is_dir())
        self.assertTrue(claude_skills.is_dir())

        with patch.object(tx, "prune_dirs", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self._run_harness("restore", "--apply")

        self.assertTrue((self.state / "pending.json").exists())
        code, _, err = self._run_harness("restore", "--apply")
        self.assertEqual(code, 0, err)
        self.assertFalse(claude_agents.exists())
        self.assertFalse(claude_skills.exists())
        self.assertFalse((self.state / "pending.json").exists())

    def test_r3_finding7a_edited_session_start_hook_is_reported_after_reinstall(self):
        settings = self.claude / "settings.json"
        settings.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
        config = self._base_config(delivery="link")
        self._install(config, revision=self.revision)

        data = json.loads(settings.read_text(encoding="utf-8"))
        data["hooks"]["SessionStart"][0]["matcher"] = "startup"
        settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

        rev2 = make_fixture_repo(self.repo, "# Policy\nRule two.\n")
        self._install(config, revision=rev2)

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertTrue(
            any(entry["path"] == str(settings) and "hooks.SessionStart" in entry["reason"] for entry in report["kept"]),
            report["kept"],
        )
        after = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(after["hooks"]["SessionStart"][0]["matcher"], "startup")

    def test_r3_finding7b_edited_pretooluse_hook_reported_after_hooks_disabled(self):
        settings = self.claude / "settings.json"
        settings.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
        config = self._base_config(delivery="link")
        self._install(config, revision=self.revision)

        data = json.loads(settings.read_text(encoding="utf-8"))
        data["hooks"]["PreToolUse"][0]["matcher"] = "Bash"
        settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

        disabled = self._base_config(delivery="link")
        disabled["routes"][0]["hooks"] = False
        rev2 = make_fixture_repo(self.repo, "# Policy\nRule two.\n")
        self._install(disabled, revision=rev2)

        code, out, err = self._run_harness("uninstall", "--apply")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertTrue(
            any(entry["path"] == str(settings) and "hooks.PreToolUse" in entry["reason"] for entry in report["kept"]),
            report["kept"],
        )
        after = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(after["hooks"]["PreToolUse"][0]["matcher"], "Bash")


if __name__ == "__main__":
    unittest.main()
