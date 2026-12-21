"""End-to-end CLI upgrade test from origin/main's own installer to this branch's HEAD."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

from adapters import extras
from adapters.bindings import BEGIN

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "scripts" / "harness.py"
VERIFY = ROOT / "scripts" / "verify_install.py"


def _has_origin_main() -> bool:
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "origin/main"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    return result.returncode == 0


def _checkout_origin_main(destination: Path) -> Path:
    repo = destination / "origin-main"
    repo.mkdir(parents=True)
    archive = destination / "origin-main.tar"
    subprocess.run(
        ["git", "archive", "--format=tar", f"--output={archive}", "origin/main"],
        cwd=ROOT,
        check=True,
    )
    with tarfile.open(archive) as tar:
        tar.extractall(repo, filter="data")
    archive.unlink()
    env = dict(
        os.environ,
        GIT_AUTHOR_NAME="Test",
        GIT_AUTHOR_EMAIL="test@example.com",
        GIT_COMMITTER_NAME="Test",
        GIT_COMMITTER_EMAIL="test@example.com",
    )
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, env=env)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, env=env)
    subprocess.run(["git", "commit", "-q", "-m", "origin/main snapshot"], cwd=repo, check=True, env=env)
    return repo


class SharedFilesUpgradeCLI(unittest.TestCase):
    def setUp(self) -> None:
        if not _has_origin_main():
            self.skipTest("origin/main is not available (shallow checkout); skipping base-to-head upgrade test")
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name).resolve()
        self.base_repo = _checkout_origin_main(self.base)
        self.state = self.base / "Application Support" / "agent-harness"
        self.state.mkdir(parents=True)
        self.home = self.base / "home"
        self.claude = self.home / ".claude"
        self.gemini = self.home / ".gemini"
        self.t3_profile = self.home / "t3-profile"
        (self.claude / "skills").mkdir(parents=True)
        (self.gemini / "config" / "skills").mkdir(parents=True)
        (self.t3_profile / "config").mkdir(parents=True)
        (self.t3_profile / "antigravity-acp").mkdir(parents=True)
        self.gitconfig = self.home / ".gitconfig"
        self.gitconfig.write_text("[user]\n\tname = Owner\n", encoding="utf-8")

        self.claude_md = self.claude / "CLAUDE.md"
        self.claude_md.write_text("User Claude intro.\n", encoding="utf-8")
        self.claude_settings = self.claude / "settings.json"
        self.user_pre = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo user-hook"}]}
        self.claude_settings.write_text(
            json.dumps({"theme": "dark", "hooks": {"PreToolUse": [self.user_pre]}}, indent=2) + "\n",
            encoding="utf-8",
        )

        self.agy_agents = self.gemini / "AGENTS.md"
        self.agy_agents.write_text("User Antigravity note.\n", encoding="utf-8")
        self.agy_hooks = self.gemini / "config" / "hooks.json"
        self.agy_hooks.write_text('{"user-hook": {"PreToolUse": []}}\n', encoding="utf-8")
        self.agy_mcp = self.gemini / "config" / "mcp_config.json"
        self.agy_mcp.write_text('{"mcpServers": {"user-server": {"command": "local"}}}\n', encoding="utf-8")

        self.t3_agy_agents = self.t3_profile / "AGENTS.md"
        self.t3_agy_agents.write_text("User T3 Antigravity note.\n", encoding="utf-8")
        self.t3_agy_mcp = self.t3_profile / "config" / "mcp_config.json"
        self.t3_agy_mcp.write_text('{"mcpServers": {}}\n', encoding="utf-8")
        self.t3_agy_settings = self.t3_profile / "antigravity-acp" / "settings.json"
        self.t3_agy_settings.write_text("{}\n", encoding="utf-8")

        self.bindings = {
            "python": sys.executable,
            "merge_guard": {"git_config": str(self.gitconfig), "git_hook": "config"},
            "routes": [
                {
                    "id": "claude-native",
                    "provider": "claude",
                    "instruction": str(self.claude_md),
                    "settings": str(self.claude_settings),
                    "skills": str(self.claude / "skills"),
                    "hooks": True,
                    "tool_servers": True,
                    "helper_agents": False,
                },
                {
                    "id": "agy-native",
                    "provider": "antigravity",
                    "instruction": str(self.agy_agents),
                    "skills": str(self.gemini / "config" / "skills"),
                    "tool_settings": str(self.agy_mcp),
                    "tool_servers": True,
                },
                {
                    "id": "agy-t3",
                    "provider": "antigravity",
                    "t3_delegation": True,
                    "instruction": str(self.t3_agy_agents),
                    "tool_settings": str(self.t3_agy_mcp),
                    "settings": str(self.t3_agy_settings),
                    "tool_servers": True,
                },
            ],
        }
        (self.state / "bindings.json").write_text(json.dumps(self.bindings, indent=2) + "\n", encoding="utf-8")

    def run_cli(self, script: Path, *args: str) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ, HOME=str(self.home), CLAUDE_CONFIG_DIR=str(self.claude))
        return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True, env=env)

    def install_base(self) -> None:
        base_install = self.run_cli(
            self.base_repo / "scripts" / "harness.py",
            "--state-dir", str(self.state), "install", "--apply",
        )
        self.assertEqual(base_install.returncode, 0, base_install.stderr + base_install.stdout)
        self.assertIn(BEGIN, self.claude_md.read_text(encoding="utf-8"))
        self.assertIn(BEGIN, self.agy_agents.read_text(encoding="utf-8"))
        self.assertIn(BEGIN, self.t3_agy_agents.read_text(encoding="utf-8"))

    def test_origin_main_to_head_upgrade_moves_policies_and_keeps_enforced_guards(self) -> None:
        self.install_base()

        # Bug 4 check: user-added field on existing marketplace must survive upgrade.
        settings_before = json.loads(self.claude_settings.read_text(encoding="utf-8"))
        settings_before["extraKnownMarketplaces"]["agent-harness-local"]["autoUpdate"] = False
        self.claude_settings.write_text(json.dumps(settings_before, indent=2) + "\n", encoding="utf-8")

        upgrade = self.run_cli(HARNESS, "--state-dir", str(self.state), "install", "--checkout", str(ROOT), "--apply")
        self.assertEqual(upgrade.returncode, 0, upgrade.stderr + upgrade.stdout)

        # Native Claude policy moves to its owned rules file; Antigravity keeps marked blocks in AGENTS.md.
        self.assertEqual(self.claude_md.read_text(encoding="utf-8"), "User Claude intro.\n")
        self.assertIn(BEGIN, self.agy_agents.read_text(encoding="utf-8"))
        self.assertIn("User Antigravity note.\n", self.agy_agents.read_text(encoding="utf-8"))
        self.assertIn(BEGIN, self.t3_agy_agents.read_text(encoding="utf-8"))
        self.assertIn("User T3 Antigravity note.\n", self.t3_agy_agents.read_text(encoding="utf-8"))
        self.assertIn("## Working in T3", self.t3_agy_agents.read_text(encoding="utf-8"))

        claude_rules = self.claude / "rules" / "agent-harness.md"
        self.assertIn("## Installed engineering guidance", claude_rules.read_text(encoding="utf-8"))
        self.assertFalse((self.gemini / "config" / "rules" / "agent-harness.md").exists())
        self.assertFalse((self.t3_profile / "config" / "rules" / "agent-harness.md").exists())

        installed = json.loads((self.state / "installation.json").read_text(encoding="utf-8"))
        self.assertNotIn(str(self.claude_md), installed["owned"])
        self.assertIn(str(claude_rules), installed["owned"])
        self.assertIn(str(self.agy_agents), installed["owned"])
        self.assertIn(str(self.t3_agy_agents), installed["owned"])

        # Claude hooks stay in settings.json; marketplace user field preserved.
        settings = json.loads(self.claude_settings.read_text(encoding="utf-8"))
        self.assertEqual(settings["theme"], "dark")
        self.assertFalse(settings["extraKnownMarketplaces"]["agent-harness-local"]["autoUpdate"])
        self.assertEqual([e["matcher"] for e in settings["hooks"]["SessionStart"]], ["compact"])
        pre_matchers = [e["matcher"] for e in settings["hooks"]["PreToolUse"]]
        self.assertEqual(pre_matchers, ["Bash", extras.GUARD_MATCHER])
        plugin_hooks = self.state / "claude-plugins" / "plugins" / "agent-harness-tools" / "hooks" / "hooks.json"
        self.assertFalse(plugin_hooks.exists())

        # Native Antigravity guard and MCP stay in hooks.json and mcp_config.json (no native plugin).
        agy_hooks_data = json.loads(self.agy_hooks.read_text(encoding="utf-8"))
        self.assertIn("user-hook", agy_hooks_data)
        self.assertIn("agent-harness-guard", agy_hooks_data)
        agy_mcp_data = json.loads(self.agy_mcp.read_text(encoding="utf-8"))
        self.assertEqual(agy_mcp_data["mcpServers"]["user-server"], {"command": "local"})
        self.assertEqual(agy_mcp_data["mcpServers"]["context7"], {"serverUrl": "https://mcp.context7.com/mcp"})
        self.assertFalse((self.gemini / "config" / "plugins" / "agent-harness").exists())

        # T3 Antigravity keeps its hooks-only guard plugin and shared MCP server.
        t3_plugin = self.t3_profile / "config" / "plugins" / "agent-harness"
        self.assertTrue((t3_plugin / "hooks.json").is_file())
        self.assertFalse((t3_plugin / "mcp_config.json").exists())
        self.assertIn("context7", json.loads(self.t3_agy_mcp.read_text(encoding="utf-8"))["mcpServers"])

        verify = self.run_cli(VERIFY, "--state", str(self.state))
        self.assertEqual(verify.returncode, 0, verify.stderr + verify.stdout)
        self.assertIn("\nOK\n", "\n" + verify.stdout)

        # Bug 2 & 3 checks: removing guards fails verify, and reinstalling restores them.
        del agy_hooks_data["agent-harness-guard"]
        self.agy_hooks.write_text(json.dumps(agy_hooks_data) + "\n", encoding="utf-8")
        settings["hooks"]["PreToolUse"] = [self.user_pre]
        self.claude_settings.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
        verify_missing = self.run_cli(VERIFY, "--state", str(self.state))
        self.assertNotEqual(verify_missing.returncode, 0)
        self.assertIn("agent-harness-guard", verify_missing.stdout)
        self.assertIn("hooks.PreToolUse", verify_missing.stdout)

        reinstall = self.run_cli(HARNESS, "--state-dir", str(self.state), "install", "--checkout", str(ROOT), "--apply")
        self.assertEqual(reinstall.returncode, 0, reinstall.stderr + reinstall.stdout)
        self.assertIn("agent-harness-guard", json.loads(self.agy_hooks.read_text(encoding="utf-8")))
        repaired_pre = json.loads(self.claude_settings.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
        self.assertEqual([e["matcher"] for e in repaired_pre], ["Bash", extras.GUARD_MATCHER])
        verify_repaired = self.run_cli(VERIFY, "--state", str(self.state))
        self.assertEqual(verify_repaired.returncode, 0, verify_repaired.stderr + verify_repaired.stdout)

    def test_upgrade_refuses_edited_legacy_antigravity_guard_without_adding_duplicate(self) -> None:
        self.install_base()
        agy_hooks_data = json.loads(self.agy_hooks.read_text(encoding="utf-8"))
        agy_hooks_data["agent-harness-guard"]["PreToolUse"][0]["hooks"].append(
            {"type": "command", "command": "echo audit"}
        )
        self.agy_hooks.write_text(json.dumps(agy_hooks_data, indent=2) + "\n", encoding="utf-8")
        upgrade = self.run_cli(HARNESS, "--state-dir", str(self.state), "install", "--checkout", str(ROOT), "--apply")
        self.assertNotEqual(upgrade.returncode, 0)
        self.assertIn("a hook you added", upgrade.stderr + upgrade.stdout)
        self.assertFalse((self.gemini / "config" / "plugins" / "agent-harness").exists())

    def test_upgrade_refuses_unowned_claude_rules_file(self) -> None:
        self.install_base()
        rules_file = self.claude / "rules" / "agent-harness.md"
        rules_file.parent.mkdir(parents=True, exist_ok=True)
        rules_file.write_text("User owned rule.\n", encoding="utf-8")
        result = self.run_cli(
            HARNESS, "--state-dir", str(self.state), "install", "--checkout", str(ROOT), "--apply"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not create it", result.stderr + result.stdout)
        self.assertEqual(rules_file.read_text(encoding="utf-8"), "User owned rule.\n")

    def test_upgrade_keeps_and_reports_edited_old_claude_policy_block(self) -> None:
        self.install_base()
        original = self.claude_md.read_text(encoding="utf-8")
        edited = original.replace("## Installed engineering guidance", "## My edited guidance")
        self.assertNotEqual(edited, original)
        self.claude_md.write_text(edited, encoding="utf-8")

        upgrade = self.run_cli(HARNESS, "--state-dir", str(self.state), "install", "--checkout", str(ROOT), "--apply")
        self.assertEqual(upgrade.returncode, 0, upgrade.stderr + upgrade.stdout)
        self.assertEqual(self.claude_md.read_text(encoding="utf-8"), edited)
        self.assertIn("## Installed engineering guidance",
                      (self.claude / "rules" / "agent-harness.md").read_text(encoding="utf-8"))
        plan_output = json.loads(upgrade.stdout.split("\n{", 1)[0])
        self.assertTrue(
            any(str(self.claude_md) in note and "kept because it was edited" in note and "by hand" in note
                for note in plan_output["notes"]),
            plan_output["notes"],
        )

        verify = self.run_cli(VERIFY, "--state", str(self.state))
        self.assertEqual(verify.returncode, 0, verify.stderr + verify.stdout)
        self.assertIn(str(self.claude_md), verify.stdout)
        self.assertIn("kept because it was edited", verify.stdout)
        self.assertIn("by hand", verify.stdout)

        # Reinstall keeps reporting until the user deletes the old block.
        reinstall = self.run_cli(HARNESS, "--state-dir", str(self.state), "install", "--checkout", str(ROOT))
        self.assertEqual(reinstall.returncode, 0, reinstall.stderr + reinstall.stdout)
        reinstall_plan = json.loads(reinstall.stdout)
        self.assertTrue(any(str(self.claude_md) in note for note in reinstall_plan["notes"]), reinstall_plan["notes"])

        # Removing the old block clears verify and drops the ownership record on the next install.
        self.claude_md.write_text("User Claude intro.\n", encoding="utf-8")
        verify_clean = self.run_cli(VERIFY, "--state", str(self.state))
        self.assertEqual(verify_clean.returncode, 0, verify_clean.stderr + verify_clean.stdout)
        self.assertNotIn("kept because it was edited", verify_clean.stdout)
        after_delete = self.run_cli(
            HARNESS, "--state-dir", str(self.state), "install", "--checkout", str(ROOT), "--apply"
        )
        self.assertEqual(after_delete.returncode, 0, after_delete.stderr + after_delete.stdout)
        installed = json.loads((self.state / "installation.json").read_text(encoding="utf-8"))
        self.assertNotIn(str(self.claude_md), installed["owned"])

    def test_upgrade_refuses_live_user_managed_t3_claude_launch_args_pointing_at_native_claude_md(self) -> None:
        t3_settings = self.home / "t3-settings.json"
        t3_settings.write_text("{}\n", encoding="utf-8")
        self.bindings["routes"].append({
            "id": "t3-defaults",
            "provider": "claude",
            "t3_settings": str(t3_settings),
            "t3_provider_bindings": {
                "claudeAgent": {
                    "launchArgs": shlex.join(["--append-system-prompt-file", str(self.state / "instructions" / "claude-t3.md")])
                }
            },
        })
        (self.state / "bindings.json").write_text(json.dumps(self.bindings, indent=2) + "\n", encoding="utf-8")
        self.install_base()
        live = json.loads(t3_settings.read_text(encoding="utf-8"))
        live["providerInstances"]["claudeAgent"]["config"]["launchArgs"] = shlex.join(
            ["--append-system-prompt-file", str(self.claude_md)]
        )
        t3_settings.write_text(json.dumps(live, indent=2) + "\n", encoding="utf-8")
        before = self.claude_md.read_text(encoding="utf-8")
        upgrade = self.run_cli(HARNESS, "--state-dir", str(self.state), "install", "--checkout", str(ROOT), "--apply")
        self.assertNotEqual(upgrade.returncode, 0)
        self.assertIn("claude-t3.md", upgrade.stderr + upgrade.stdout)
        self.assertEqual(self.claude_md.read_text(encoding="utf-8"), before)

    def test_shared_native_and_t3_claude_instruction_with_append_flag_is_refused(self) -> None:
        t3_settings = self.home / "t3-settings.json"
        t3_settings.write_text("{}\n", encoding="utf-8")
        self.bindings["routes"].extend([
            {
                "id": "claude-t3",
                "provider": "claude",
                "t3_delegation": True,
                "instruction": str(self.claude_md),
            },
            {
                "id": "t3-defaults",
                "provider": "claude",
                "t3_settings": str(t3_settings),
                "t3_provider_bindings": {
                    "claudeAgent": {
                        "launchArgs": shlex.join(["--append-system-prompt-file", str(self.claude_md)])
                    }
                },
            },
        ])
        (self.state / "bindings.json").write_text(json.dumps(self.bindings, indent=2) + "\n", encoding="utf-8")
        result = self.run_cli(HARNESS, "--state-dir", str(self.state), "install", "--checkout", str(ROOT), "--apply")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("claude-t3.md", result.stderr + result.stdout)
        self.assertNotIn("claudeAgent", t3_settings.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
