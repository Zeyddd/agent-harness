"""End-to-end CLI upgrade test from the origin/main shared-file layout to the reduced layout."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from adapters import extras
from adapters.bindings import BEGIN, END

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "scripts" / "harness.py"
VERIFY = ROOT / "scripts" / "verify_install.py"
OLD_REV = "1" * 40


class SharedFilesUpgradeCLI(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name).resolve()
        self.state = self.base / "Application Support" / "agent-harness"
        self.state.mkdir(parents=True)
        self.home = self.base / "home"
        self.claude = self.home / ".claude"
        self.gemini = self.home / ".gemini"
        (self.claude).mkdir(parents=True)
        (self.gemini / "config").mkdir(parents=True)
        self.gitconfig = self.home / ".gitconfig"
        self.gitconfig.write_text("[user]\n\tname = Owner\n", encoding="utf-8")

        self.claude_md = self.claude / "CLAUDE.md"
        self.claude_settings = self.claude / "settings.json"
        self.agy_hooks = self.gemini / "config" / "hooks.json"
        self.agy_mcp = self.gemini / "config" / "mcp_config.json"

        old_policy = "Old inline policy line 1.\nOld inline policy line 2.\n"
        self.claude_md.write_text(
            f"User intro note.\n\n{BEGIN}\n{old_policy}{END}\n",
            encoding="utf-8",
        )

        old_live = self.state / "active"
        old_hooks = {
            "SessionStart": [{
                "matcher": "compact",
                "hooks": [{"type": "command", "command": extras.script_command(
                    Path(sys.executable), old_live, "compact_decisions.py"), "timeout": 10}],
            }],
            "PreToolUse": [{
                "matcher": extras.GUARD_MATCHER,
                "hooks": [{"type": "command", "command": extras.script_command(
                    Path(sys.executable), old_live, "guard_commands.py")}],
            }],
        }
        user_pre = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo user-hook"}]}
        plugin_key = "agent-harness-tools@agent-harness-local"
        marketplace = {"source": {"source": "directory", "path": str(self.state / "claude-plugins")}}
        self.claude_settings.write_text(json.dumps({
            "theme": "dark",
            "hooks": {
                "SessionStart": old_hooks["SessionStart"],
                "PreToolUse": [user_pre, *old_hooks["PreToolUse"]],
            },
            "extraKnownMarketplaces": {"agent-harness-local": marketplace},
            "enabledPlugins": {"other@market": False, plugin_key: True},
        }, indent=2) + "\n", encoding="utf-8")

        old_agy_guard = {"PreToolUse": [{"matcher": "run_command", "hooks": [{
            "type": "command",
            "command": extras.script_command(Path(sys.executable), old_live, "guard_commands.py",
                                             cmd_exe=os.name == "nt"),
            "timeout": 10,
        }]}]}
        self.agy_hooks.write_text(json.dumps({
            "user-hook": {"PreToolUse": []},
            "agent-harness-guard": old_agy_guard,
        }, indent=2) + "\n", encoding="utf-8")

        old_context7 = {"serverUrl": "https://mcp.context7.com/mcp"}
        self.agy_mcp.write_text(json.dumps({
            "mcpServers": {
                "user-server": {"command": "local"},
                "context7": old_context7,
            }
        }, indent=2) + "\n", encoding="utf-8")

        self.bindings = {
            "python": sys.executable,
            "merge_guard": {"git_config": str(self.gitconfig), "git_hook": "config"},
            "routes": [
                {
                    "id": "claude-native",
                    "provider": "claude",
                    "instruction": str(self.claude_md),
                    "settings": str(self.claude_settings),
                    "hooks": True,
                    "tool_servers": True,
                    "helper_agents": False,
                },
                {
                    "id": "agy-native",
                    "provider": "antigravity",
                    "tool_settings": str(self.agy_mcp),
                    "tool_servers": True,
                },
            ],
        }
        (self.state / "bindings.json").write_text(json.dumps(self.bindings, indent=2) + "\n", encoding="utf-8")

        old_release = self.state / "releases" / OLD_REV
        old_release.mkdir(parents=True)
        old_live.symlink_to(old_release)
        installation = {
            "revision": OLD_REV,
            "root": str(old_release),
            "checkout": str(ROOT),
            "routes": {
                "claude-native": {"revision": OLD_REV, "root": str(old_release)},
                "agy-native": {"revision": OLD_REV, "root": str(old_release)},
            },
            "owned": {
                str(old_live): {
                    "routes": ["agy-native", "claude-native"],
                    "before": {"kind": "missing"},
                    "current": {"kind": "link", "target": str(old_release)},
                },
                str(self.claude_md): {
                    "routes": ["claude-native"],
                    "format": "text",
                    "claims": {"values": {}, "items": {}, "blocks": {BEGIN: old_policy}, "released": []},
                },
                str(self.claude_settings): {
                    "routes": ["claude-native"],
                    "format": "json",
                    "claims": {
                        "values": {
                            json.dumps(["extraKnownMarketplaces", "agent-harness-local"]): marketplace,
                            json.dumps(["enabledPlugins", plugin_key]): True,
                        },
                        "items": {
                            json.dumps(["hooks", "SessionStart"]): old_hooks["SessionStart"],
                            json.dumps(["hooks", "PreToolUse"]): old_hooks["PreToolUse"],
                        },
                        "blocks": {},
                        "enforced": {
                            json.dumps(["hooks", "PreToolUse"]): old_hooks["PreToolUse"],
                        },
                        "released": [],
                    },
                },
                str(self.agy_hooks): {
                    "routes": ["agy-native"],
                    "format": "json",
                    "claims": {
                        "values": {json.dumps(["agent-harness-guard"]): old_agy_guard},
                        "items": {},
                        "blocks": {},
                        "required": [json.dumps(["agent-harness-guard"])],
                        "released": [],
                    },
                },
                str(self.agy_mcp): {
                    "routes": ["agy-native"],
                    "format": "json",
                    "claims": {
                        "values": {json.dumps(["mcpServers", "context7"]): old_context7},
                        "items": {},
                        "blocks": {},
                        "released": [],
                    },
                },
            },
        }
        (self.state / "installation.json").write_text(json.dumps(installation, indent=2) + "\n", encoding="utf-8")

    def run_cli(self, script: Path, *args: str) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ, HOME=str(self.home), CLAUDE_CONFIG_DIR=str(self.claude))
        return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True, env=env)

    def test_cli_install_upgrades_shared_files_and_verifies(self) -> None:
        result = self.run_cli(HARNESS, "--state-dir", str(self.state), "install", "--checkout", str(ROOT), "--apply")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

        rules_file = self.claude / "rules" / "agent-harness.md"
        claude_text = self.claude_md.read_text(encoding="utf-8")
        self.assertEqual(claude_text, "User intro note.\n")
        self.assertNotIn(BEGIN, claude_text)
        self.assertNotIn("Old inline policy line 1.", claude_text)
        self.assertIn("## Installed engineering guidance", rules_file.read_text(encoding="utf-8"))
        self.assertFalse((self.state / "claude-policy.md").exists())
        installed = json.loads((self.state / "installation.json").read_text(encoding="utf-8"))
        self.assertNotIn(str(self.claude_md), installed["owned"])
        self.assertIn(str(rules_file), installed["owned"])

        settings = json.loads(self.claude_settings.read_text(encoding="utf-8"))
        self.assertEqual(settings["theme"], "dark")
        self.assertEqual(settings["hooks"]["SessionStart"], [])
        self.assertEqual(settings["hooks"]["PreToolUse"],
                         [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo user-hook"}]}])
        self.assertEqual(settings["enabledPlugins"], {
            "other@market": False,
            "agent-harness-tools@agent-harness-local": True,
        })

        plugin_root = self.state / "claude-plugins" / "plugins" / "agent-harness-tools"
        plugin_hooks = json.loads((plugin_root / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        self.assertEqual([e["matcher"] for e in plugin_hooks["PreToolUse"]], [extras.GUARD_MATCHER])
        self.assertTrue(shlex.split(plugin_hooks["PreToolUse"][0]["hooks"][0]["command"])[-1].endswith("guard_commands.py"))
        self.assertEqual([e["matcher"] for e in plugin_hooks["SessionStart"]], ["compact"])
        self.assertTrue((plugin_root / ".mcp.json").is_file())

        agy_hooks_data = json.loads(self.agy_hooks.read_text(encoding="utf-8"))
        self.assertEqual(agy_hooks_data, {"user-hook": {"PreToolUse": []}})
        agy_mcp_data = json.loads(self.agy_mcp.read_text(encoding="utf-8"))
        self.assertEqual(agy_mcp_data, {"mcpServers": {"user-server": {"command": "local"}}})

        agy_plugin = self.gemini / "config" / "plugins" / "agent-harness"
        self.assertTrue((agy_plugin / "plugin.json").is_file())
        self.assertIn("agent-harness-guard", json.loads((agy_plugin / "hooks.json").read_text(encoding="utf-8")))
        self.assertIn("context7", json.loads((agy_plugin / "mcp_config.json").read_text(encoding="utf-8"))["mcpServers"])

        verify = self.run_cli(VERIFY, "--state", str(self.state))
        self.assertEqual(verify.returncode, 0, verify.stderr + verify.stdout)
        self.assertIn("\nOK\n", "\n" + verify.stdout)

        # Re-running install must be clean with no duplicate guard.
        again = self.run_cli(HARNESS, "--state-dir", str(self.state), "install", "--checkout", str(ROOT), "--apply")
        self.assertEqual(again.returncode, 0, again.stderr + again.stdout)
        plugin_hooks_again = json.loads((plugin_root / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        self.assertEqual(len(plugin_hooks_again["PreToolUse"]), 1)
        self.assertEqual(len(plugin_hooks_again["SessionStart"]), 1)

    def test_cli_install_upgrades_pr10_import_block_to_rules_file(self) -> None:
        policy_file = self.state / "claude-policy.md"
        policy_bytes = b"Old PR10 policy.\n"
        policy_file.write_bytes(policy_bytes)
        import_line = "@" + policy_file.as_posix().replace(" ", r"\ ") + "\n"
        self.claude_md.write_text(
            f"User intro note.\n\n{BEGIN}\n{import_line}{END}\nUser outro note.\n",
            encoding="utf-8",
            newline="\n",
        )
        import base64
        installation = json.loads((self.state / "installation.json").read_text(encoding="utf-8"))
        installation["owned"][str(self.claude_md)]["claims"]["blocks"] = {BEGIN: import_line}
        installation["owned"][str(policy_file)] = {
            "routes": ["claude-native"],
            "before": {"kind": "missing"},
            "current": {"kind": "file", "data": base64.b64encode(policy_bytes).decode("ascii"), "mode": 0o644},
        }
        (self.state / "installation.json").write_text(json.dumps(installation, indent=2) + "\n", encoding="utf-8")

        result = self.run_cli(HARNESS, "--state-dir", str(self.state), "install", "--checkout", str(ROOT), "--apply")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

        rules_file = self.claude / "rules" / "agent-harness.md"
        self.assertEqual(self.claude_md.read_text(encoding="utf-8"), "User intro note.\n\nUser outro note.\n")
        self.assertFalse(policy_file.exists())
        self.assertIn("## Installed engineering guidance", rules_file.read_text(encoding="utf-8"))
        installed = json.loads((self.state / "installation.json").read_text(encoding="utf-8"))
        self.assertNotIn(str(self.claude_md), installed["owned"])
        self.assertNotIn(str(policy_file), installed["owned"])
        self.assertIn(str(rules_file), installed["owned"])

        verify = self.run_cli(VERIFY, "--state", str(self.state))
        self.assertEqual(verify.returncode, 0, verify.stderr + verify.stdout)
        self.assertIn("\nOK\n", "\n" + verify.stdout)

    def test_cli_install_refuses_unowned_claude_rules_file(self) -> None:
        rules_file = self.claude / "rules" / "agent-harness.md"
        rules_file.parent.mkdir(parents=True, exist_ok=True)
        rules_file.write_text("User owned rule.\n", encoding="utf-8")
        result = self.run_cli(HARNESS, "--state-dir", str(self.state), "install", "--checkout", str(ROOT), "--apply")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not create it", result.stderr + result.stdout)
        self.assertEqual(rules_file.read_text(encoding="utf-8"), "User owned rule.\n")

    def test_cli_install_skips_antigravity_duplicate_mcp_server_with_note(self) -> None:
        user_context7 = {"serverUrl": "https://mine.example/mcp"}
        self.agy_mcp.write_text(json.dumps({
            "mcpServers": {
                "user-server": {"command": "local"},
                "context7": user_context7,
            }
        }, indent=2) + "\n", encoding="utf-8")
        installation = json.loads((self.state / "installation.json").read_text(encoding="utf-8"))
        installation["owned"][str(self.agy_mcp)]["claims"]["values"] = {}
        (self.state / "installation.json").write_text(json.dumps(installation, indent=2) + "\n", encoding="utf-8")

        result = self.run_cli(HARNESS, "--state-dir", str(self.state), "install", "--checkout", str(ROOT), "--apply")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("context7", result.stdout)
        self.assertIn("not duplicated", result.stdout)
        self.assertEqual(json.loads(self.agy_mcp.read_text(encoding="utf-8"))["mcpServers"]["context7"], user_context7)
        agy_plugin = self.gemini / "config" / "plugins" / "agent-harness"
        self.assertTrue((agy_plugin / "hooks.json").is_file())
        self.assertFalse((agy_plugin / "mcp_config.json").exists())


if __name__ == "__main__":
    unittest.main()
