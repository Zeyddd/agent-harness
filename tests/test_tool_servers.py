import shutil
import tomllib
import unittest
from pathlib import Path

from tests.test_claims import ClaimsCase

CATALOGUE = Path(__file__).resolve().parents[1] / "config" / "tool-servers.json"


class ToolServers(ClaimsCase):
    def setUp(self):
        super().setUp()
        (self.fixture.revision / "config").mkdir(exist_ok=True)
        shutil.copy(CATALOGUE, self.fixture.revision / "config" / "tool-servers.json")

    def plan(self):
        from adapters.bindings import plan

        self.planned = [item for item in plan(
            self.fixture.revision, {"routes": self.routes},
            self.fixture.state, self.owned(), live_root=self.fixture.live,
        ) if item.path != self.fixture.state / "active"]
        return self.planned

    def test_claude_gets_a_local_plugin_enabled_through_its_settings(self):
        settings = self.host / "settings.json"
        self.write_json(settings, {"theme": "dark", "enabledPlugins": {"other@market": False}})
        self.routes = [{"id": "claude", "provider": "claude", "settings": str(settings), "tool_servers": True}]
        self.apply()
        data = self.read_json(settings)
        self.assertEqual(data["theme"], "dark")
        self.assertEqual(data["enabledPlugins"], {"other@market": False, "agent-harness-tools@agent-harness-local": True})
        root = Path(data["extraKnownMarketplaces"]["agent-harness-local"]["source"]["path"])
        servers = self.read_json(root / "plugins" / "agent-harness-tools" / ".mcp.json")["mcpServers"]
        self.assertEqual(set(servers), {"context7"})
        self.assertEqual(servers["context7"], {"type": "http", "url": "https://mcp.context7.com/mcp"})
        self.assertTrue((root / ".claude-plugin" / "marketplace.json").is_file())

    def test_codex_gets_dotted_keys_and_keeps_a_users_own_server(self):
        config = self.host / "config.toml"
        config.write_text('[mcp_servers.context7]\ncommand = "mine"\n')
        self.routes = [{"id": "codex", "provider": "codex", "settings": str(config), "tool_servers": True}]
        self.apply()
        parsed = tomllib.loads(config.read_text())
        self.assertEqual(parsed["mcp_servers"]["context7"], {"command": "mine"})
        self.assertEqual(parsed["mcp_servers"]["openaiDeveloperDocs"]["url"], "https://developers.openai.com/mcp")
        self.assertTrue(any("mcp_servers.context7" in note for note in self.notes()))

    def test_codex_with_an_explicit_parent_table_still_installs_and_says_what_it_skipped(self):
        config = self.host / "config.toml"
        config.write_text('[mcp_servers]\nbase = { command = "mine" }\n')
        self.routes = [{"id": "codex", "provider": "codex", "settings": str(config), "tool_servers": True}]
        self.apply()
        parsed = tomllib.loads(config.read_text())
        self.assertEqual(parsed["mcp_servers"]["base"], {"command": "mine"})
        self.assertTrue(any("conflicts" in note for note in self.notes()))

    def test_antigravity_tool_file_is_filled_and_cleaned_on_retirement(self):
        tools = self.host / "gemini" / "config" / "mcp_config.json"
        tools.parent.mkdir(parents=True)
        tools.write_text('{"mcpServers": {"mine": {"command": "local"}}}\n')
        before = tools.read_bytes()
        plugin_mcp = self.host / "gemini" / "config" / "plugins" / "agent-harness" / "mcp_config.json"
        route = {"id": "agy", "provider": "antigravity", "tool_settings": str(tools), "tool_servers": True}
        self.routes = [route]
        self.apply()
        self.assertEqual(tools.read_bytes(), before)
        servers = self.read_json(plugin_mcp)["mcpServers"]
        self.assertEqual(servers["context7"], {"serverUrl": "https://mcp.context7.com/mcp"})
        self.assertNotIn("openaiDeveloperDocs", servers)
        route["tool_servers"] = False
        self.apply()
        self.assertFalse(plugin_mcp.exists())
        self.assertFalse((plugin_mcp.parent / "plugin.json").exists())
        self.assertEqual(tools.read_bytes(), before)

    def test_antigravity_skips_server_already_defined_in_shared_mcp_config(self):
        tools = self.host / "gemini" / "config" / "mcp_config.json"
        tools.parent.mkdir(parents=True)
        tools.write_text('{"mcpServers": {"context7": {"serverUrl": "https://mine.example/mcp"}}}\n')
        before = tools.read_bytes()
        plugin = self.host / "gemini" / "config" / "plugins" / "agent-harness"
        self.routes = [{"id": "agy", "provider": "antigravity", "tool_settings": str(tools), "tool_servers": True}]
        self.apply()
        self.assertEqual(tools.read_bytes(), before)
        self.assertFalse((plugin / "mcp_config.json").exists())
        self.assertFalse((plugin / "plugin.json").exists())
        self.assertTrue(any("context7" in note for note in self.notes()))
        self.assertNotIn(str(tools), self.owned())

    def test_antigravity_with_guard_skips_duplicate_mcp_and_keeps_hooks(self):
        from adapters.bindings import plan

        tools = self.host / "gemini" / "config" / "mcp_config.json"
        tools.parent.mkdir(parents=True)
        tools.write_text('{"mcpServers": {"context7": {"serverUrl": "https://mine.example/mcp"}}}\n')
        before = tools.read_bytes()
        plugin = self.host / "gemini" / "config" / "plugins" / "agent-harness"
        config = {"merge_guard": {}, "routes": [
            {"id": "agy", "provider": "antigravity", "tool_settings": str(tools), "tool_servers": True}]}
        planned = plan(self.fixture.revision, config, self.fixture.state, {}, live_root=self.fixture.live)
        by_path = {item.path: item for item in planned}
        self.assertIn(plugin / "plugin.json", by_path)
        self.assertIn(plugin / "hooks.json", by_path)
        self.assertNotIn(plugin / "mcp_config.json", by_path)
        self.assertTrue(any("context7" in note for note in by_path[plugin / "plugin.json"].notes))
        self.assertEqual(tools.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
