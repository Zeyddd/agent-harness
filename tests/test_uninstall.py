"""End-to-end CLI tests for harness uninstall using temporary state and provider folders."""

from __future__ import annotations

import base64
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
        for gone in ("releases", "active", "installation.json", "pending.json", "installer.lock", "claude-plugins", "git-hooks"):
            self.assertFalse((self.state / gone).exists() or tx.is_link(self.state / gone), f"{gone} should be gone")
        self.assertTrue((self.state / "installer-deps").is_dir() or not (self.state / "installer-deps").exists())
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

        second = self._cli("uninstall", "--apply")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("Nothing to remove.", second.stdout)
        self.assertFalse(self.state.exists())

    def test_unrecognized_state_entries_stay_and_are_listed(self):
        self._write_bindings(guard=False)
        self._install()
        backup_file = self.state / "backups" / "old.json"
        backup_file.parent.mkdir()
        backup_file.write_text("{}\n", encoding="utf-8")
        review_file = self.state / "review" / "notes.md"
        review_file.parent.mkdir()
        review_file.write_text("notes\n", encoding="utf-8")
        bak = self.state / "bindings.json.bak-123"
        bak.write_text("{}\n", encoding="utf-8")

        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        kept_state_paths = {item["path"] for item in _parse_first_json(applied.stdout)["kept_state_files"]}
        self.assertIn(str(self.state / "backups"), kept_state_paths)
        self.assertIn(str(self.state / "review"), kept_state_paths)
        self.assertIn(str(bak), kept_state_paths)
        self.assertTrue(backup_file.is_file())
        self.assertTrue(review_file.is_file())
        self.assertTrue(bak.is_file())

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

    def test_killed_uninstall_after_commit_preserves_kept_report_and_blocks_install_restore(self):
        import time

        claude_md = self.claude / "CLAUDE.md"
        claude_md.write_text("# Mine\n", encoding="utf-8")
        self._write_bindings(guard=False)
        self._install()
        claude_md.write_text(claude_md.read_text(encoding="utf-8").replace(
            "<!-- END agent-harness personal policy -->",
            "My kept edit\n<!-- END agent-harness personal policy -->",
        ), encoding="utf-8")
        inst_path = self.state / "installation.json"
        original_inst = inst_path.read_bytes()

        # Run a real uninstall subprocess and SIGKILL it as soon as installation.json changes.
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts" / "harness.py"), "--state-dir", str(self.state),
             "uninstall", "--apply"],
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        killed = False
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and proc.poll() is None:
            try:
                if inst_path.exists() and inst_path.read_bytes() != original_inst:
                    proc.kill()
                    killed = True
                    break
            except OSError:
                pass
        proc.wait(timeout=5)
        if not killed or not inst_path.exists():
            # Process finished too quickly; simulate the exact post-commit state if already gone.
            self.skipTest("real uninstall finished before poll observed commit replacement")

        inst_data = json.loads(inst_path.read_text(encoding="utf-8"))
        self.assertIn("uninstall", inst_data)
        self.assertEqual(inst_data.get("owned"), {})

        blocked_install = self._cli("install", "--checkout", str(ROOT))
        self.assertNotEqual(blocked_install.returncode, 0)
        self.assertIn("uninstall --apply", blocked_install.stderr)

        blocked_restore = self._cli("restore")
        self.assertNotEqual(blocked_restore.returncode, 0)
        self.assertIn("uninstall --apply", blocked_restore.stderr)

        preview = self._cli("uninstall")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        preview_report = _parse_first_json(preview.stdout)
        self.assertTrue(preview_report["interrupted_uninstall"])
        self.assertTrue(
            any(item["path"] == str(claude_md) and "BEGIN agent-harness" in item["entry"] for item in preview_report["kept"]),
            preview_report["kept"],
        )

        retry = self._cli("uninstall", "--apply")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertFalse(inst_path.exists())
        self.assertFalse((self.state / "releases").exists())
        self.assertFalse((self.state / "installer.lock").exists())
        self.assertTrue((self.state / "bindings.json").is_file())
        self.assertIn("My kept edit", claude_md.read_text(encoding="utf-8"))
        self.assertIn("Kept because you changed it:", retry.stdout)
        self.assertIn(str(claude_md), retry.stdout)

    def test_interrupted_uninstall_record_blocks_install_and_restore_and_finishes_on_retry(self):
        claude_md = self.claude / "CLAUDE.md"
        claude_md.write_text("# Mine\n", encoding="utf-8")
        self._write_bindings(guard=False)
        self._install()
        claude_md.write_text(claude_md.read_text(encoding="utf-8").replace(
            "<!-- END agent-harness personal policy -->",
            "My kept edit\n<!-- END agent-harness personal policy -->",
        ), encoding="utf-8")
        inst_path = self.state / "installation.json"
        inst = json.loads(inst_path.read_text(encoding="utf-8"))
        inst["owned"] = {}
        inst["routes"] = {}
        inst["uninstall"] = {
            "planned_dirs": [],
            "kept": [{"path": str(claude_md), "entry": "<!-- BEGIN agent-harness personal policy -->", "reason": "block edited"}],
            "kept_state_files": [{"path": str(self.state / "bindings.json"), "reason": "user host configuration", "how_to_delete": "rm"}],
            "next_steps": [],
            "notes": [],
            "remove_active": True,
            "active_expected": tx.snapshot(self.state / "active"),
        }
        inst_path.write_text(json.dumps(inst, indent=2) + "\n", encoding="utf-8")

        blocked_install = self._cli("install", "--checkout", str(ROOT))
        self.assertNotEqual(blocked_install.returncode, 0)
        self.assertIn("uninstall --apply", blocked_install.stderr)

        blocked_restore = self._cli("restore")
        self.assertNotEqual(blocked_restore.returncode, 0)
        self.assertIn("uninstall --apply", blocked_restore.stderr)

        retry = self._cli("uninstall", "--apply")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertFalse(inst_path.exists())
        self.assertFalse((self.state / "releases").exists())
        self.assertFalse((self.state / "active").exists() or tx.is_link(self.state / "active"))
        self.assertFalse((self.state / "installer.lock").exists())
        self.assertTrue((self.state / "bindings.json").is_file())
        self.assertIn("Kept because you changed it:", retry.stdout)
        self.assertIn(str(claude_md), retry.stdout)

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

    def test_skill_edits_are_removed_and_same_revision_reinstall_works(self):
        self._write_bindings(delivery="link", guard=False)
        self._install()
        installation = json.loads((self.state / "installation.json").read_text(encoding="utf-8"))
        rev = installation["revision"]
        linked_skill = self.claude / "skills" / "poteto-mode" / "SKILL.md"
        linked_skill.write_text(linked_skill.read_text(encoding="utf-8") + "\nMy edit.\n", encoding="utf-8")
        extra_file = self.state / "releases" / rev / "notes.txt"
        extra_file.write_text("personal note\n", encoding="utf-8")

        preview = self._cli("uninstall")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn("copy a skill out first", preview.stdout.lower())

        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertFalse((self.state / "releases").exists())
        self.assertFalse((self.claude / "skills").exists())

        # Reinstalling the exact same revision succeeds cleanly.
        self._install()
        verify = self._cli("verify")
        self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)
        self.assertEqual(verify.stdout.strip().splitlines()[-1], "OK")
        self.assertNotIn("My edit.", (self.claude / "skills" / "poteto-mode" / "SKILL.md").read_text(encoding="utf-8"))

    def test_preexisting_guard_rules_and_antigravity_entry_survive_uninstall(self):
        settings = self.claude / "settings.json"
        settings.write_text(json.dumps({
            "theme": "dark",
            "permissions": {"deny": ["Bash(git push *--force*)"]},
        }, indent=2) + "\n", encoding="utf-8")
        ag_hooks = self.gemini / "config" / "hooks.json"
        ag_hooks.parent.mkdir(parents=True, exist_ok=True)
        ag_hooks.write_text('{"agent-harness-guard":{"PreToolUse":[]}}\n', encoding="utf-8")
        self._write_bindings(guard=True)
        self._install()

        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        after_claude = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(after_claude["permissions"]["deny"], ["Bash(git push *--force*)"])
        after_ag = json.loads(ag_hooks.read_text(encoding="utf-8"))
        self.assertEqual(after_ag, {"agent-harness-guard": {"PreToolUse": []}})
        kept = _parse_first_json(applied.stdout)["kept"]
        self.assertTrue(any(item["path"] == str(settings) and "permissions.deny" in item["entry"] for item in kept), kept)
        self.assertTrue(any(item["path"] == str(ag_hooks) and "agent-harness-guard" in item["entry"] for item in kept), kept)

    def test_active_replaced_with_user_file_survives_first_and_second_uninstall(self):
        self._write_bindings(guard=False)
        self._install()
        active = self.state / "active"
        tx._remove_entry(active)
        active.write_text("personal content\n", encoding="utf-8")

        first = self._cli("uninstall", "--apply")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertTrue(active.is_file())
        self.assertEqual(active.read_text(encoding="utf-8"), "personal content\n")
        self.assertIn(str(active), first.stdout)

        second = self._cli("uninstall", "--apply")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertTrue(active.is_file())
        self.assertEqual(active.read_text(encoding="utf-8"), "personal content\n")
        self.assertIn("nothing was deleted", second.stdout)

    def test_jsonc_trailing_comma_comments_survive_uninstall(self):
        settings = self.claude / "settings.jsonc"
        settings.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
        mcp = self.gemini / "config" / "mcp_config.jsonc"
        mcp.parent.mkdir(parents=True, exist_ok=True)
        mcp.write_text('{\n  "other": true\n}\n', encoding="utf-8")
        self._write_bindings(guard=False, routes=[
            {"id": "claude-native", "provider": "claude", "settings": str(settings), "helper_agents": False},
            {"id": "antigravity-native", "provider": "antigravity", "tool_settings": str(mcp)},
        ])
        self._install()

        st = settings.read_text(encoding="utf-8")
        st = st.replace(
            '"agent-harness-tools@agent-harness-local": true\n',
            '"agent-harness-tools@agent-harness-local": true, // plugin tc comment\n',
        )
        st = st.replace(
            '"timeout": 10}]}],',
            '"timeout": 10}]}, // sessionstart tc comment\n    ],',
        )
        self.assertIn("// plugin tc comment", st)
        self.assertIn("// sessionstart tc comment", st)
        settings.write_text(st, encoding="utf-8")

        mt = mcp.read_text(encoding="utf-8")
        mt = mt.replace(
            '"serverUrl": "https://mcp.context7.com/mcp"}',
            '"serverUrl": "https://mcp.context7.com/mcp", // context7 tc comment\n    }',
        )
        self.assertIn("// context7 tc comment", mt)
        mcp.write_text(mt, encoding="utf-8")

        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        after_s = settings.read_text(encoding="utf-8")
        after_m = mcp.read_text(encoding="utf-8")
        self.assertIn("// plugin tc comment", after_s)
        self.assertIn("// sessionstart tc comment", after_s)
        self.assertIn("// context7 tc comment", after_m)
        self.assertNotIn('"agent-harness-tools@agent-harness-local"', after_s)
        self.assertNotIn('"context7"', after_m)

    def test_retired_edited_block_is_reported_at_uninstall(self):
        claude_md = self.claude / "CLAUDE.md"
        claude_md.write_text("# Mine\n", encoding="utf-8")
        self._write_bindings(guard=False)
        self._install()

        claude_md.write_text(claude_md.read_text(encoding="utf-8").replace(
            "<!-- END agent-harness personal policy -->",
            "Edited retired line\n<!-- END agent-harness personal policy -->",
        ), encoding="utf-8")
        bindings = json.loads((self.state / "bindings.json").read_text(encoding="utf-8"))
        bindings["routes"] = [r for r in bindings["routes"] if r["provider"] != "claude"]
        (self.state / "bindings.json").write_text(json.dumps(bindings, indent=2) + "\n", encoding="utf-8")
        self._install()

        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        kept = _parse_first_json(applied.stdout)["kept"]
        self.assertIn("Edited retired line", claude_md.read_text(encoding="utf-8"))
        self.assertTrue(any(item["path"] == str(claude_md) and "BEGIN agent-harness" in item["entry"] for item in kept), kept)

    def test_jsonc_comments_next_to_removed_fields_survive(self):
        mcp = self.gemini / "config" / "mcp_config.jsonc"
        mcp.parent.mkdir(parents=True, exist_ok=True)
        mcp.write_text(
            '{\n  "mcpServers": {\n    "mine": {"serverUrl": "https://mine.example"} // keep inline\n  }\n}\n',
            encoding="utf-8",
        )
        self._write_bindings(guard=False, routes=[{
            "id": "antigravity-native",
            "provider": "antigravity",
            "tool_settings": str(mcp),
        }])
        self._install()
        text = mcp.read_text(encoding="utf-8")
        self.assertIn("context7", text)
        text = text.replace('"context7":', '// before managed\n    "context7":')
        mcp.write_text(text, encoding="utf-8")

        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        after = mcp.read_text(encoding="utf-8")
        self.assertIn("// keep inline", after)
        self.assertIn("// before managed", after)
        self.assertIn('"mine"', after)
        self.assertNotIn('"context7"', after)

    def test_jsonc_crlf_and_windows_x64_python_path_roundtrip(self):
        from adapters.settings import JsonSettings

        jsonc = self.claude / "settings.jsonc"
        raw = '{\r\n  "theme": "dark"\r\n}\r\n'
        editor = JsonSettings(raw, jsonc)
        cmd = r"'C:\hostedtoolcache\windows\Python\3.12.10\x64\python.exe' 'D:\a\state\active\scripts\hooks\compact_decisions.py'"
        editor.array(("hooks", "SessionStart"), [{"matcher": "compact", "hooks": [{"type": "command", "command": cmd, "timeout": 10}]}])
        rendered = editor.render()
        self.assertIn("x64", rendered)
        # Re-open and remove cleanly.
        editor2 = JsonSettings(rendered, jsonc)
        editor2.remove_item(("hooks", "SessionStart"), 0)
        editor2.remove(("hooks", "SessionStart"))
        editor2.remove(("hooks",))
        self.assertEqual(json.loads(editor2.render()), {"theme": "dark"})

    def test_remove_provider_reinstall_then_uninstall_leaves_no_residue(self):
        self._write_bindings(guard=True)
        self._install()
        self.assertTrue((self.gemini / "AGENTS.md").is_file())
        self.assertTrue((self.gemini / "config" / "mcp_config.json").is_file())
        self.assertTrue((self.gemini / "config" / "hooks.json").is_file())

        bindings = json.loads((self.state / "bindings.json").read_text(encoding="utf-8"))
        bindings["routes"] = [r for r in bindings["routes"] if r["provider"] != "antigravity"]
        (self.state / "bindings.json").write_text(json.dumps(bindings, indent=2) + "\n", encoding="utf-8")
        self._install()

        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertFalse((self.gemini / "AGENTS.md").exists())
        self.assertFalse((self.gemini / "config" / "mcp_config.json").exists())
        self.assertFalse((self.gemini / "config" / "hooks.json").exists())
        self.assertFalse((self.gemini / "config").exists())

    def test_customized_hook_custom_hook_and_personal_skill_are_all_reported(self):
        settings = self.claude / "settings.json"
        settings.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
        self._write_bindings(guard=True)
        self._install()

        data = json.loads(settings.read_text(encoding="utf-8"))
        data["hooks"]["PreToolUse"][0]["matcher"] = "Bash"
        data["hooks"]["SessionStart"].append({"matcher": "custom", "hooks": [{"type": "command", "command": "echo hi"}]})
        settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        personal_skill = self.claude / "skills" / "my-personal-skill"
        personal_skill.mkdir(parents=True)
        (personal_skill / "SKILL.md").write_text("# Personal\n", encoding="utf-8")

        self._install()
        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        kept = _parse_first_json(applied.stdout)["kept"]
        self.assertTrue(any(item["path"] == str(settings) and "hooks.PreToolUse" in item["entry"] for item in kept), kept)
        self.assertTrue(any(item["path"] == str(settings) and "hooks.SessionStart" in item["entry"] for item in kept), kept)
        self.assertTrue(any(item["path"] == str(personal_skill) for item in kept), kept)
        after = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(after["hooks"]["PreToolUse"][0]["matcher"], "Bash")
        self.assertTrue(any(e["matcher"] == "custom" for e in after["hooks"]["SessionStart"]))
        self.assertTrue((personal_skill / "SKILL.md").is_file())

    def test_container_type_change_is_kept_and_reported(self):
        settings = self.claude / "settings.json"
        settings.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
        self._write_bindings(guard=False)
        self._install()

        data = json.loads(settings.read_text(encoding="utf-8"))
        data["hooks"]["SessionStart"] = {}
        settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        after = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(after, {"theme": "dark", "hooks": {"SessionStart": {}}})
        kept = _parse_first_json(applied.stdout)["kept"]
        self.assertTrue(any(item["path"] == str(settings) and "hooks.SessionStart" in item["entry"] for item in kept), kept)

    def test_older_record_without_creation_or_origin_metadata_is_conservative_and_reports(self):
        settings = self.claude / "settings.json"
        settings.write_text(json.dumps({
            "theme": "dark",
            "permissions": {"deny": ["Bash(git push *--force*)"]},
        }, indent=2) + "\n", encoding="utf-8")
        self._write_bindings(guard=True)
        self._install()

        inst_path = self.state / "installation.json"
        installation = json.loads(inst_path.read_text(encoding="utf-8"))
        installation.pop("created_dirs", None)
        for rec in installation["owned"].values():
            if "claims" in rec:
                for key in ("created", "containers", "origins"):
                    rec["claims"].pop(key, None)
        inst_path.write_text(json.dumps(installation, indent=2) + "\n", encoding="utf-8")

        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        report = _parse_first_json(applied.stdout)
        self.assertTrue(report["notes"])
        after = json.loads(settings.read_text(encoding="utf-8"))
        self.assertIn("Bash(git push *--force*)", after["permissions"]["deny"])
        kept = report["kept"]
        self.assertTrue(any(item["path"] == str(settings) and "permissions.deny" in item["entry"] for item in kept), kept)
        # Empty created files, containers, and folders from older records remain and are listed by path.
        self.assertTrue((self.codex / "AGENTS.md").exists())
        self.assertTrue(any(item["path"] == str(self.codex / "AGENTS.md") for item in kept), kept)
        mcp = self.gemini / "config" / "mcp_config.json"
        self.assertTrue(mcp.is_file())
        self.assertEqual(json.loads(mcp.read_text(encoding="utf-8")), {"mcpServers": {}})
        self.assertTrue(any(item["path"] == str(mcp) and "mcpServers" in item["entry"] for item in kept), kept)
        for leftover_dir in (
            self.claude / "agents",
            self.claude / "skills",
            self.home / ".agents" / "skills",
            self.codex / "rules",
            self.gemini / "config" / "skills",
        ):
            self.assertTrue(leftover_dir.is_dir(), f"expected legacy dir {leftover_dir} to be kept")
            self.assertTrue(any(item["path"] == str(leftover_dir) for item in kept), (leftover_dir, kept))

    def test_interrupted_first_install_recovers_and_cleans_state_leftovers(self):
        import time

        self._write_bindings(guard=False)
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts" / "harness.py"), "--state-dir", str(self.state),
             "install", "--checkout", str(ROOT), "--apply"],
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        pending = self.state / "pending.json"
        killed = False
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and proc.poll() is None:
            if pending.exists():
                proc.kill()
                killed = True
                break
        proc.wait(timeout=5)
        if not killed or not pending.exists():
            self.skipTest("real first install finished before poll observed pending.json")
        self.assertFalse((self.state / "installation.json").exists())

        applied = self._cli("uninstall", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertIn("Recovered an interrupted installation.", applied.stdout)
        self.assertFalse((self.claude / "skills").exists())
        self.assertFalse((self.claude / "agents").exists())
        self.assertFalse((self.home / ".agents" / "skills").exists())
        self.assertFalse((self.gemini / "config" / "skills").exists())
        for gone in ("releases", "active", "pending.json", "installer.lock", "claude-plugins"):
            self.assertFalse((self.state / gone).exists() or tx.is_link(self.state / gone), f"{gone} should be gone")
        self.assertFalse(list(self.state.glob("stage-*")))
        self.assertTrue((self.state / "bindings.json").is_file())
        self.assertIn(str(self.state / "bindings.json"), applied.stdout)

    def test_installer_deps_only_setup_without_pythonpath_prints_reinstall_step(self):
        import shutil
        import venv
        import json5

        settings = self.claude / "settings.json"
        settings.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
        self._write_bindings(guard=False)
        deps_target = self.state / "installer-deps"
        deps_target.mkdir(parents=True, exist_ok=True)
        src_dir = Path(json5.__file__).resolve().parent.parent
        shutil.copytree(src_dir / "json5", deps_target / "json5")
        for pkg in ("sly", "regex"):
            if (src_dir / pkg).exists():
                shutil.copytree(src_dir / pkg, deps_target / pkg)
        for pattern in ("json_five-*.dist-info", "sly-*.dist-info", "regex-*.dist-info"):
            for dist in src_dir.glob(pattern):
                shutil.copytree(dist, deps_target / dist.name)

        venv_dir = self.root / "clean-venv"
        venv.create(venv_dir, with_pip=False)
        clean_python = str(venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
        clean_env = {k: v for k, v in self.env.items() if k != "PYTHONPATH"}
        probe = subprocess.run(
            [clean_python, "-c", "import json5"], env=clean_env, capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(probe.returncode, 0, "clean venv unexpectedly has global json5")

        inst1 = subprocess.run(
            [clean_python, str(ROOT / "scripts" / "harness.py"), "--state-dir", str(self.state),
             "install", "--checkout", str(ROOT), "--apply"],
            env=clean_env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(inst1.returncode, 0, inst1.stderr + inst1.stdout)

        uninst = subprocess.run(
            [clean_python, str(ROOT / "scripts" / "harness.py"), "--state-dir", str(self.state),
             "uninstall", "--apply"],
            env=clean_env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(uninst.returncode, 0, uninst.stderr + uninst.stdout)
        # installer-deps stays so reinstall works immediately and Windows does not hit WinError 5 on loaded .pyd files.
        self.assertTrue(deps_target.is_dir())
        report = _parse_first_json(uninst.stdout)
        kept_state_paths = {item["path"] for item in report["kept_state_files"]}
        self.assertIn(str(deps_target), kept_state_paths)
        self.assertTrue(
            any("requirements-jsonc.txt" in step and "installer-deps" in step for step in report["next_steps"]),
            report["next_steps"],
        )

        # Next install works immediately with no PYTHONPATH.
        inst2 = subprocess.run(
            [clean_python, str(ROOT / "scripts" / "harness.py"), "--state-dir", str(self.state),
             "install", "--checkout", str(ROOT), "--apply"],
            env=clean_env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(inst2.returncode, 0, inst2.stderr + inst2.stdout)


if __name__ == "__main__":
    unittest.main()
