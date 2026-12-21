"""End-to-end CLI tests for harness uninstall using temporary state and provider folders."""

from __future__ import annotations

import base64
import contextlib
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


def _parse_first_json(text: str) -> dict:
    decoder = json.JSONDecoder()
    obj, _ = decoder.raw_decode(text.lstrip())
    return obj


class UninstallCliTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="harness-uninstall-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.state = self.root / "state"
        self.home = self.root / "home"
        self.claude = self.home / ".claude"
        self.codex = self.home / ".codex"
        self.gemini = self.home / ".gemini"
        for folder in (self.claude, self.codex, self.gemini):
            folder.mkdir(parents=True)
        self.gitconfig = self.home / ".gitconfig"
        self.env = {
            **os.environ,
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "LOCALAPPDATA": str(self.home / "AppData" / "Local"),
            "CLAUDE_CONFIG_DIR": str(self.claude),
            "CODEX_HOME": str(self.codex),
            "GEMINI_HOME": str(self.gemini),
            "GIT_CONFIG_GLOBAL": str(self.gitconfig),
        }

    def _cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "harness.py"), "--state-dir", str(self.state), *args],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def _write_bindings(self, *, delivery: str = "link", guard: bool = True, routes: list[dict] | None = None) -> dict:
        if routes is None:
            routes = [
                {
                    "id": "claude-native",
                    "provider": "claude",
                    "instruction": str(self.claude / "CLAUDE.md"),
                    "skills": str(self.claude / "skills"),
                    "settings": str(self.claude / "settings.json"),
                    "skill_delivery": delivery,
                },
                {
                    "id": "codex-native",
                    "provider": "codex",
                    "instruction": str(self.codex / "AGENTS.md"),
                    "skills": str(self.home / ".agents" / "skills"),
                    "settings": str(self.codex / "config.toml"),
                    "skill_delivery": delivery,
                },
                {
                    "id": "antigravity-native",
                    "provider": "antigravity",
                    "instruction": str(self.gemini / "AGENTS.md"),
                    "skills": str(self.gemini / "config" / "skills"),
                    "tool_settings": str(self.gemini / "config" / "mcp_config.json"),
                    "skill_delivery": delivery,
                },
            ]
        config: dict = {"python": sys.executable, "routes": routes}
        if guard:
            config["merge_guard"] = {"git_config": str(self.gitconfig), "git_hook": "config"}
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "bindings.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        return config

    def _install(self) -> subprocess.CompletedProcess[str]:
        result = self._cli("install", "--checkout", str(ROOT), "--apply")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return result

    def test_preview_on_missing_state_dir_does_not_create_it(self):
        result = self._cli("uninstall")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Nothing to remove.", result.stdout)
        self.assertFalse(self.state.exists())

    def test_fresh_install_preview_and_uninstall_all_three_apps(self):
        (self.claude / "CLAUDE.md").write_text("# My Claude rules\n", encoding="utf-8")
        (self.claude / "settings.json").write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
        (self.codex / "config.toml").write_text('model = "my-model"\n', encoding="utf-8")
        self.gitconfig.write_text("[user]\n\tname = Example\n", encoding="utf-8")
        self._write_bindings(guard=True)
        forge_accounts = self.state / "forge-accounts.json"
        forge_accounts.write_text('{"projects": {}}\n', encoding="utf-8")

        self._install()
        self.assertTrue((self.codex / "AGENTS.md").is_file())
        self.assertTrue((self.gemini / "AGENTS.md").is_file())
        self.assertTrue((self.gemini / "config" / "mcp_config.json").is_file())
        self.assertTrue((self.claude / "agents" / "Explore.md").is_file())
        self.assertTrue((self.codex / "rules" / "agent-harness.rules").is_file())
        self.assertTrue((self.state / "active").exists() or tx.is_link(self.state / "active"))

        preview = self._cli("uninstall")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        report = _parse_first_json(preview.stdout)
        self.assertFalse(report["apply_requested"])
        self.assertTrue(report["planned_removals"])
        self.assertTrue(report["planned_updates"])
        self.assertTrue(report["planned_dirs"])
        kept_state_paths = {item["path"] for item in report["kept_state_files"]}
        self.assertIn(str(self.state / "bindings.json"), kept_state_paths)
        self.assertIn(str(forge_accounts), kept_state_paths)
        # Preview changed nothing.
        self.assertTrue((self.claude / "agents" / "Explore.md").is_file())
        self.assertTrue((self.state / "installation.json").is_file())

        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertIn('"applied": true', applied.stdout)
        self.assertIn("Kept user file:", applied.stdout)

        # Harness-created files and empty folders are gone.
        self.assertFalse((self.codex / "AGENTS.md").exists())
        self.assertFalse((self.gemini / "AGENTS.md").exists())
        self.assertFalse((self.gemini / "config" / "mcp_config.json").exists())
        self.assertFalse((self.gemini / "config" / "hooks.json").exists())
        self.assertFalse((self.claude / "agents" / "Explore.md").exists())
        self.assertFalse((self.codex / "rules" / "agent-harness.rules").exists())
        for empty_dir in (
            self.claude / "skills",
            self.claude / "agents",
            self.home / ".agents" / "skills",
            self.home / ".agents",
            self.gemini / "config" / "skills",
            self.gemini / "config",
            self.codex / "rules",
        ):
            self.assertFalse(empty_dir.exists(), f"expected {empty_dir} to be removed")

        # User files keep their content and have no harness blocks or empty containers.
        claude_md = (self.claude / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("# My Claude rules", claude_md)
        self.assertNotIn("agent-harness", claude_md)

        settings_raw = (self.claude / "settings.json").read_text(encoding="utf-8")
        self.assertEqual(json.loads(settings_raw), {"theme": "dark"})
        self.assertNotIn("\n,", settings_raw)

        codex_toml = (self.codex / "config.toml").read_text(encoding="utf-8")
        self.assertIn('model = "my-model"', codex_toml)
        self.assertNotIn("agent-harness", codex_toml)

        gitconfig = self.gitconfig.read_text(encoding="utf-8")
        self.assertIn("name = Example", gitconfig)
        self.assertNotIn("agent-harness", gitconfig)

        # Harness state items are gone; user state files stay.
        self.assertFalse(harness._tombstone(self.state).exists())
        for gone in ("releases", "active", "installation.json", "pending.json", "installer.lock", "installer-deps", "claude-plugins", "git-hooks"):
            self.assertFalse((self.state / gone).exists() or tx.is_link(self.state / gone), f"{gone} should be gone")
        self.assertTrue((self.state / "bindings.json").is_file())
        self.assertTrue(forge_accounts.is_file())

        # Second uninstall is a clean no-op and creates no lock file.
        second = self._cli("uninstall", "--apply")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("Nothing to remove.", second.stdout)
        self.assertFalse((self.state / "installer.lock").exists())

    def test_uninstall_without_user_state_files_deletes_state_dir(self):
        self._write_bindings(guard=False)
        self._install()
        (self.state / "bindings.json").unlink()

        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertFalse(self.state.exists())
        self.assertFalse(harness._tombstone(self.state).exists())

        second = self._cli("uninstall", "--apply")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("Nothing to remove.", second.stdout)
        self.assertFalse(self.state.exists())

    def test_preexisting_empty_containers_and_empty_files_stay(self):
        settings = self.claude / "settings.json"
        settings.write_text('{\n  "hooks": {}\n}\n', encoding="utf-8")
        codex_agents = self.codex / "AGENTS.md"
        codex_agents.write_text("", encoding="utf-8")
        self._write_bindings(guard=False)
        self._install()

        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"hooks": {}})
        self.assertTrue(codex_agents.is_file())
        self.assertEqual(codex_agents.read_text(encoding="utf-8"), "")

    def test_user_edits_are_kept_and_listed(self):
        claude_md = self.claude / "CLAUDE.md"
        settings = self.claude / "settings.json"
        claude_md.write_text("# Mine\n", encoding="utf-8")
        settings.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
        self._write_bindings(guard=True)
        self._install()

        # Edit inside harness block in CLAUDE.md.
        claude_md.write_text(claude_md.read_text(encoding="utf-8").replace(
            "<!-- END agent-harness personal policy -->",
            "My custom line inside block\n<!-- END agent-harness personal policy -->",
        ), encoding="utf-8")
        # Change harness value and hook entry in settings.json.
        data = json.loads(settings.read_text(encoding="utf-8"))
        data["pluginConfigs"]["cc-plugin-agents-md@builtin"]["options"]["instructionFiles"] = "custom"
        data["hooks"]["SessionStart"][0]["matcher"] = "startup"
        settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        # Edit whole file Explore.md.
        explore = self.claude / "agents" / "Explore.md"
        explore.write_text(explore.read_text(encoding="utf-8") + "\n# custom\n", encoding="utf-8")
        # Add content outside the harness block in created AGENTS.md.
        codex_agents = self.codex / "AGENTS.md"
        codex_agents.write_text("User note outside block.\n\n" + codex_agents.read_text(encoding="utf-8"), encoding="utf-8")
        # Edit a file inside state/claude-plugins.
        mcp_json = self.state / "claude-plugins" / "plugins" / "agent-harness-tools" / ".mcp.json"
        mcp_json.write_text(mcp_json.read_text(encoding="utf-8") + "\n", encoding="utf-8")

        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        report = _parse_first_json(applied.stdout)
        kept = report["kept"]
        self.assertIn("Kept because you changed it:", applied.stdout)

        def has_kept(path: Path, substr: str) -> bool:
            return any(item["path"] == str(path) and (substr in item["entry"] or substr in item["reason"]) for item in kept)

        self.assertTrue(has_kept(claude_md, "BEGIN agent-harness"), kept)
        self.assertTrue(has_kept(settings, "instructionFiles"), kept)
        self.assertTrue(has_kept(settings, "hooks.SessionStart"), kept)
        self.assertTrue(has_kept(explore, "file"), kept)
        self.assertTrue(has_kept(codex_agents, "file"), kept)
        self.assertTrue(has_kept(mcp_json, "file"), kept)

        # Edited contents survive intact.
        self.assertIn("My custom line inside block", claude_md.read_text(encoding="utf-8"))
        after_settings = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(after_settings["pluginConfigs"]["cc-plugin-agents-md@builtin"]["options"]["instructionFiles"], "custom")
        self.assertEqual(after_settings["hooks"]["SessionStart"][0]["matcher"], "startup")
        self.assertIn("# custom", explore.read_text(encoding="utf-8"))
        self.assertEqual(codex_agents.read_text(encoding="utf-8").strip(), "User note outside block.")
        self.assertTrue(mcp_json.is_file())
        # Empty containers unrelated to edits were removed.
        self.assertNotIn("extraKnownMarketplaces", after_settings)
        self.assertNotIn("enabledPlugins", after_settings)

    def test_released_value_and_block_stay_listed_after_reinstall(self):
        claude_md = self.claude / "CLAUDE.md"
        settings = self.claude / "settings.json"
        claude_md.write_text("# Mine\n", encoding="utf-8")
        settings.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
        self._write_bindings(guard=False)
        self._install()

        claude_md.write_text(claude_md.read_text(encoding="utf-8").replace(
            "<!-- END agent-harness personal policy -->",
            "User edit\n<!-- END agent-harness personal policy -->",
        ), encoding="utf-8")
        data = json.loads(settings.read_text(encoding="utf-8"))
        data["pluginConfigs"]["cc-plugin-agents-md@builtin"]["options"]["instructionFiles"] = "custom"
        data["hooks"]["SessionStart"][0]["matcher"] = "startup"
        settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

        self._install()
        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        report = _parse_first_json(applied.stdout)
        kept = report["kept"]
        self.assertTrue(any(item["path"] == str(claude_md) and "BEGIN agent-harness" in item["entry"] for item in kept), kept)
        self.assertTrue(any(item["path"] == str(settings) and "instructionFiles" in item["entry"] for item in kept), kept)
        self.assertTrue(any(item["path"] == str(settings) and "hooks.SessionStart" in item["entry"] for item in kept), kept)
        self.assertIn("User edit", claude_md.read_text(encoding="utf-8"))
        after_settings = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(after_settings["pluginConfigs"]["cc-plugin-agents-md@builtin"]["options"]["instructionFiles"], "custom")
        self.assertEqual(after_settings["hooks"]["SessionStart"][0]["matcher"], "startup")

    def test_killed_uninstall_after_commit_can_be_retried(self):
        self._write_bindings(guard=False)
        self._install()

        args = harness.argparse.Namespace(apply=True)
        with contextlib.redirect_stdout(io.StringIO()), \
             patch.object(harness, "_remove_state_via_tombstone", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                harness.do_uninstall(self.state, args)

        self.assertTrue((self.state / "installation.json").is_file())
        self.assertFalse((self.claude / "agents" / "Explore.md").exists())
        retry = self._cli("uninstall", "--apply")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertFalse((self.state / "installation.json").exists())
        self.assertFalse((self.state / "releases").exists())
        self.assertTrue((self.state / "bindings.json").is_file())

    def test_killed_uninstall_after_rename_blocks_install_and_finishes_on_retry(self):
        self._write_bindings(guard=False)
        self._install()
        tombstone = harness._tombstone(self.state)

        args = harness.argparse.Namespace(apply=True)
        with contextlib.redirect_stdout(io.StringIO()), \
             patch.object(harness, "_cleanup_state_dir", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                harness.do_uninstall(self.state, args)

        self.assertTrue(tombstone.is_dir())
        self.assertFalse(self.state.exists())

        blocked = self._cli("install", "--checkout", str(ROOT))
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("uninstall --apply", blocked.stderr)

        preview = self._cli("uninstall")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertTrue(_parse_first_json(preview.stdout)["interrupted_uninstall"])
        self.assertTrue(tombstone.is_dir())

        retry = self._cli("uninstall", "--apply")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertFalse(tombstone.exists())
        self.assertTrue((self.state / "bindings.json").is_file())
        self.assertFalse((self.state / "installation.json").exists())

    def test_interrupted_install_recovers_then_uninstalls(self):
        (self.claude / "CLAUDE.md").write_text("# Original\n", encoding="utf-8")
        self._write_bindings(guard=False)
        self._install()

        # Simulate a pending interrupted change before uninstall.
        installation = json.loads((self.state / "installation.json").read_text(encoding="utf-8"))
        claude_md = self.claude / "CLAUDE.md"
        before_bytes = claude_md.read_bytes()
        claude_md.write_bytes(before_bytes + b"\n# partial\n")
        tx.save_json(self.state / "pending.json", {
            "tx_id": "deadbeef1234",
            "changes": {
                str(claude_md): {
                    "before": {
                        "kind": "file",
                        "data": base64.b64encode(before_bytes).decode("ascii"),
                        "mode": 0o644,
                    },
                    "current": tx.snapshot(claude_md),
                    "routes": ["claude-native"],
                },
            },
            "result": {**installation, "tx_id": "other0000000"},
        })

        preview = self._cli("uninstall")
        self.assertNotEqual(preview.returncode, 0)
        self.assertIn("interrupted change is pending", preview.stderr)

        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertIn("Recovered an interrupted installation.", applied.stdout)
        self.assertEqual(claude_md.read_text(encoding="utf-8"), "# Original\n")
        self.assertFalse((self.state / "installation.json").exists())

    def test_copy_delivery_uninstall_removes_copied_skills_and_empty_dirs(self):
        self._write_bindings(delivery="copy", guard=False)
        self._install()
        self.assertTrue((self.claude / "skills" / "poteto-mode" / "SKILL.md").is_file())
        self.assertFalse(tx.is_link(self.claude / "skills" / "poteto-mode"))

        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertFalse((self.claude / "skills").exists())
        self.assertFalse((self.home / ".agents").exists())
        self.assertFalse((self.gemini / "config" / "skills").exists())

    @unittest.skipUnless(os.name == "nt", "Windows directory junction test")
    def test_windows_junction_removed_without_touching_target(self):
        import _winapi

        target = self.root / "external-target"
        target.mkdir()
        sentinel = target / "keep.txt"
        sentinel.write_text("do not delete\n", encoding="utf-8")
        junction = self.claude / "skills" / "custom-junction"
        junction.parent.mkdir(parents=True)
        _winapi.CreateJunction(str(target), str(junction))
        self.state.mkdir(parents=True, exist_ok=True)
        snap = tx.snapshot(junction)
        tx.save_json(self.state / "installation.json", {
            "checkout": str(ROOT),
            "revision": "0" * 40,
            "root": str(self.state / "releases" / ("0" * 40)),
            "routes": {},
            "owned": {
                str(junction): {
                    "before": {"kind": "missing"},
                    "current": snap,
                    "routes": ["claude-native"],
                },
            },
            "created_dirs": [str(junction.parent)],
        })

        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertFalse(junction.exists() or tx.is_link(junction))
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "do not delete\n")

    def test_remove_entry_on_windows_junction_uses_rmdir_not_unlink(self):
        target = self.root / "external-target"
        target.mkdir()
        sentinel = target / "keep.txt"
        sentinel.write_text("do not delete\n", encoding="utf-8")
        junction = self.root / "junction"
        junction.mkdir()
        with patch.object(tx.os, "name", "nt"), patch.object(Path, "is_junction", return_value=True):
            tx._remove_entry(junction)
        self.assertFalse(junction.exists())
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "do not delete\n")

    def test_uninstall_then_install_again_works(self):
        (self.claude / "CLAUDE.md").write_text("# My Claude rules\n", encoding="utf-8")
        (self.claude / "settings.json").write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
        (self.codex / "config.toml").write_text('model = "my-model"\n', encoding="utf-8")
        self.gitconfig.write_text("[user]\n\tname = Example\n", encoding="utf-8")
        self._write_bindings(guard=True)

        self._install()
        verify1 = self._cli("verify")
        self.assertEqual(verify1.returncode, 0, verify1.stdout + verify1.stderr)
        self.assertEqual(verify1.stdout.strip().splitlines()[-1], "OK")

        uninstalled = self._cli("uninstall", "--apply")
        self.assertEqual(uninstalled.returncode, 0, uninstalled.stderr)
        self.assertFalse((self.state / "installation.json").exists())
        self.assertTrue((self.state / "bindings.json").is_file())

        self._install()
        verify2 = self._cli("verify")
        self.assertEqual(verify2.returncode, 0, verify2.stdout + verify2.stderr)
        self.assertEqual(verify2.stdout.strip().splitlines()[-1], "OK")

    def test_jsonc_comment_in_empty_container_is_kept(self):
        jsonc = self.claude / "settings.jsonc"
        jsonc.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
        self._write_bindings(guard=False, routes=[
            {"id": "claude-native", "provider": "claude", "settings": str(jsonc), "helper_agents": False},
        ])
        self._install()
        # Add a comment inside a harness-created container before uninstalling.
        text = jsonc.read_text(encoding="utf-8")
        self.assertIn("enabledPlugins", text)
        text = text.replace(
            '"enabledPlugins": {\n',
            '"enabledPlugins": {\n    // user comment\n',
        )
        jsonc.write_text(text, encoding="utf-8")

        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        after = jsonc.read_text(encoding="utf-8")
        self.assertIn("// user comment", after)
        self.assertIn('"theme": "dark"', after)
        self.assertNotIn("agent-harness-tools", after)


if __name__ == "__main__":
    unittest.main()
