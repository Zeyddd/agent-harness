import contextlib
import io
import argparse
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from adapters.bindings import with_defaults
import bootstrap_bindings


class RouteDefaultTests(unittest.TestCase):
    def test_a_bare_host_file_gets_every_harness_feature(self):
        config = with_defaults({"routes": [
            {"id": "c", "provider": "claude"}, {"id": "x", "provider": "codex", "t3_delegation": True},
            {"id": "d", "provider": "codex", "t3_settings": "/t3/settings.json"}]})
        claude, codex_t3, defaults = config["routes"]
        self.assertTrue(claude["hooks"])
        self.assertNotIn("t3_model_selection", defaults)

    def test_a_host_value_wins_and_defaults_are_not_shared(self):
        first, second = with_defaults({"routes": [{"id": "a", "provider": "codex", "t3_settings": "/a", "t3_model_selection": None},
                                                  {"id": "b", "provider": "claude"}]})["routes"]
        self.assertIsNone(first["t3_model_selection"])
        second["hooks"] = False
        third = with_defaults({"routes": [{"id": "c", "provider": "claude"}]})["routes"][0]
        self.assertTrue(third["hooks"])

    def test_t3_instructions_carry_only_the_t3_section_whatever_the_native_file_holds(self):
        from adapters.bindings import BEGIN, plan
        with tempfile.TemporaryDirectory() as directory:
            host = Path(directory).resolve()
            (host / "rev" / "policy").mkdir(parents=True)
            (host / "rev" / "skills").mkdir()
            (host / "rev" / "policy" / "personal-policy.md").write_text(
                (ROOT / "policy" / "personal-policy.md").read_text(encoding="utf-8"), encoding="utf-8")
            config = with_defaults({"routes": [
                {"id": "n", "provider": "codex", "instruction": str(host / "n.md"), "tool_servers": False,
                 "hooks": False, "shell_env_filter": False},
                {"id": "t", "provider": "codex", "t3_delegation": True, "instruction": str(host / "t.md")}]})
            first = {m.path: m for m in plan(host / "rev", config, host / "state")}
            native = host / "n.md"
            native.write_text("my own notes\n")
            previous = {str(native): {"routes": ["n"], "format": "text", "claims": first[native].claims}}
            planned = {m.path: m for m in plan(host / "rev", config, host / "state", previous)}
        self.assertNotIn(BEGIN, planned[native].content.decode())
        text = planned[host / "t.md"].content.decode()
        self.assertIn("## Working in T3", text)
        self.assertNotIn("safe-merge", text)
        self.assertNotIn("Hard stops", text)


class BootstrapTests(unittest.TestCase):
    def t3_args(self, home, **extra):
        settings = home / "settings.json"
        settings.write_text("{}")
        return argparse.Namespace(state_dir=home / "state", native=[], claude_home=home, codex_home=home, antigravity_home=home,
                                  t3_settings=settings, t3_claude_instance=None, t3_codex_instance=None,
                                  t3_antigravity_profile=None, t3_model=None, **extra)

    def test_no_t3_model_is_recorded_unless_one_is_given(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            route = bootstrap_bindings.build(self.t3_args(home))["routes"][0]
            self.assertNotIn("t3_model_selection", route)
            self.assertNotIn("t3_model_selection", with_defaults({"routes": [route]})["routes"][0])
            chosen = bootstrap_bindings.build(argparse.Namespace(
                **{**vars(self.t3_args(home)), "t3_model": ["codex", "m1"]}))["routes"][0]
            self.assertEqual({"instanceId": "codex", "model": "m1"}, chosen["t3_model_selection"])

    def test_t3_model_without_t3_settings_is_refused(self):
        with patch.object(sys, "argv", ["bootstrap_bindings.py", "--native", "claude", "--t3-model", "codex", "m1"]), \
                contextlib.redirect_stderr(io.StringIO()) as error:
            with self.assertRaises(SystemExit) as raised:
                bootstrap_bindings.arguments()
        self.assertNotEqual(raised.exception.code, 0)
        self.assertIn("--t3-model requires --t3-settings", error.getvalue())

    def test_bootstrap_records_the_settings_files_the_defaults_need(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            args = argparse.Namespace(state_dir=home / "state", native=["claude", "codex", "antigravity"],
                                      claude_home=home / ".claude", codex_home=home / ".codex",
                                      antigravity_home=home / ".gemini",
                                      t3_settings=None, t3_claude_instance=None,
                                      t3_codex_instance=None, t3_antigravity_profile=None)
            with patch.object(Path, "home", return_value=home):
                routes = {route["id"]: route for route in bootstrap_bindings.build(args)["routes"]}
        self.assertTrue(routes["claude-native"]["settings"].endswith("settings.json"))
        self.assertTrue(routes["codex-native"]["settings"].endswith("config.toml"))
        self.assertTrue(routes["antigravity-native"]["tool_settings"].endswith("mcp_config.json"))
        self.assertNotIn("guard_hooks", routes["antigravity-native"])


if __name__ == "__main__":
    unittest.main()
