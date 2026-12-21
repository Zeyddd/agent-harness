"""Acceptance tests for shared-file claims, derived from docs/ownership.md only."""

import copy
import json
import tomllib
import unittest
from decimal import Decimal
from pathlib import Path

from adapters import test_bindings
from adapters.bindings import BEGIN, Mutation, plan
from adapters.settings import BindingError
from scripts import transactions as tx

SOURCE = Path(__file__).resolve().parents[1]
CODEX_BEGIN = "# BEGIN agent-harness codex settings"
CODEX_END = "# END agent-harness codex settings"
PLUGIN = "agent-harness@agent-harness-t3"
PLUGIN_LINE = 'plugins."agent-harness@agent-harness-t3".enabled = true'


def key(*parts):
    return json.dumps(list(parts))


def block(text):
    lines = text.splitlines(keepends=True)
    begins = [i for i, line in enumerate(lines) if "BEGIN agent-harness" in line]
    ends = [i for i, line in enumerate(lines) if "END agent-harness" in line]
    if not begins:
        return None
    first, last = begins[0], ends[0]
    return {
        "prefix": "".join(lines[:first]),
        "begin": lines[first].rstrip("\r\n"),
        "body": "".join(lines[first + 1:last]),
        "suffix": "".join(lines[last + 1:]),
    }


def without(data, paths):
    data = copy.deepcopy(data)
    for path in paths:
        node = data
        for part in path[:-1]:
            node = node[part]
        node.pop(path[-1], None)
    return data


class ClaimsCase(unittest.TestCase):
    source = None

    def setUp(self):
        self.fixture = test_bindings.ProviderBindingsTest()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.host = self.fixture.host
        self.installation = {}
        self.planned = []
        self.routes = []

    def owned(self):
        return self.installation.get("owned", {})

    def plan(self):
        if self.source is None:
            self.planned = self.fixture.mutations(*self.routes, previous=self.owned())
        else:
            self.planned = plan(self.source, {"routes": self.routes}, self.fixture.state, self.owned())
        return self.planned

    def apply(self, mutations=None):
        mutations = self.plan() if mutations is None else mutations
        ids = {route["id"] for route in self.routes}
        root = self.source or self.fixture.live
        changes = tx.differences(mutations, self.owned())
        result = tx.history(
            self.installation, changes, checkout=str(self.fixture.revision), revision="claims",
            root=root, routes={route_id: {"root": str(root)} for route_id in ids},
        )
        tx.commit(self.fixture.state, changes, result)
        self.installation = result
        return changes

    def record(self, path):
        return self.owned()[str(path)]

    def claims(self, path):
        return self.record(path)["claims"]

    def notes(self):
        return [note for mutation in self.planned for note in mutation.notes]

    def assertNoted(self, name, path):
        matching = [note for note in self.notes() if name in note and path.name in note]
        self.assertTrue(matching, f"no note names {name} in {path.name}: {self.notes()}")

    def read_json(self, path):
        return json.loads(path.read_bytes())

    def write_json(self, path, data):
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


class T3ValueRules(ClaimsCase):
    def setUp(self):
        super().setUp()
        self.path = self.host / "settings.json"
        self.route = {"id": "t3", "provider": "claude", "t3_settings": str(self.path)}
        self.routes = [self.route]

    def select(self, model):
        self.route["t3_model_selection"] = {"instanceId": "codex", "model": model}

    def launch(self, arguments):
        self.route["t3_provider_bindings"] = {"claudeAgent": {"launchArgs": arguments}}

    LAUNCH = ("providerInstances", "claudeAgent", "config", "launchArgs")

    def launch_value(self):
        node = self.read_json(self.path)
        for part in self.LAUNCH:
            if not isinstance(node, dict) or part not in node:
                return None
            node = node[part]
        return node

    def test_missing_keys_are_added_and_claimed(self):
        self.path.write_text('{"theme": "dark"}\n', newline="\n")
        self.apply()
        live = self.read_json(self.path)
        self.assertEqual(live["defaultRuntimeMode"], "auto")
        self.assertIs(live["requireConnectDeviceApproval"], True)
        values = self.claims(self.path)["values"]
        self.assertEqual(values[key("defaultRuntimeMode")], "auto")
        self.assertIs(values[key("requireConnectDeviceApproval")], True)
        self.assertEqual(live["theme"], "dark")

    def test_whole_model_selection_is_claimed_and_updated_when_unchanged(self):
        self.write_json(self.path, {})
        self.select("m1")
        self.apply()
        self.assertEqual(self.claims(self.path)["values"][key("defaultModelSelection")],
                         self.read_json(self.path)["defaultModelSelection"])
        self.select("m2")
        self.apply()
        live = self.read_json(self.path)["defaultModelSelection"]
        self.assertEqual(live["model"], "m2")
        self.assertEqual(self.claims(self.path)["values"][key("defaultModelSelection")], live)

    def test_launch_args_updated_when_unchanged(self):
        self.write_json(self.path, {})
        self.launch("--first")
        self.apply()
        self.assertEqual(self.launch_value(), "--first")
        self.launch("--second")
        self.apply()
        self.assertEqual(self.launch_value(), "--second")
        self.assertEqual(self.claims(self.path)["values"][key(*self.LAUNCH)], "--second")

    def test_user_change_is_released_with_note_and_not_reapplied(self):
        self.write_json(self.path, {})
        self.apply()
        self.write_json(self.path, {**self.read_json(self.path), "defaultRuntimeMode": "full"})
        self.apply()
        self.assertEqual(self.read_json(self.path)["defaultRuntimeMode"], "full")
        claims = self.claims(self.path)
        self.assertIn(key("defaultRuntimeMode"), claims["released"])
        self.assertNotIn(key("defaultRuntimeMode"), claims["values"])
        self.assertNoted("defaultRuntimeMode", self.path)
        self.apply()
        self.assertEqual(self.read_json(self.path)["defaultRuntimeMode"], "full")
        self.assertNoted("defaultRuntimeMode", self.path)

    def test_user_deletion_is_released_and_not_readded(self):
        self.write_json(self.path, {})
        self.apply()
        live = self.read_json(self.path)
        del live["requireConnectDeviceApproval"]
        self.write_json(self.path, live)
        self.apply()
        self.assertNotIn("requireConnectDeviceApproval", self.read_json(self.path))
        self.assertIn(key("requireConnectDeviceApproval"), self.claims(self.path)["released"])
        self.assertNoted("requireConnectDeviceApproval", self.path)
        self.apply()
        self.assertNotIn("requireConnectDeviceApproval", self.read_json(self.path))

    def test_user_edit_inside_model_selection_releases_whole_object(self):
        self.write_json(self.path, {})
        self.select("m1")
        self.apply()
        live = self.read_json(self.path)
        live["defaultModelSelection"]["model"] = "mine"
        self.write_json(self.path, live)
        self.select("m2")
        self.apply()
        self.assertEqual(self.read_json(self.path)["defaultModelSelection"], live["defaultModelSelection"])
        self.assertIn(key("defaultModelSelection"), self.claims(self.path)["released"])
        self.assertNoted("defaultModelSelection", self.path)

    def test_user_change_to_launch_args_is_noted_by_dotted_key(self):
        self.write_json(self.path, {})
        self.launch("--first")
        self.apply()
        live = self.read_json(self.path)
        live["providerInstances"]["claudeAgent"]["config"]["launchArgs"] = "--mine"
        self.write_json(self.path, live)
        self.launch("--second")
        self.apply()
        self.assertEqual(self.launch_value(), "--mine")
        self.assertIn(key(*self.LAUNCH), self.claims(self.path)["released"])
        self.assertNoted("providerInstances.claudeAgent.config.launchArgs", self.path)

    def test_released_value_set_back_to_the_harness_value_stays_the_users(self):
        self.write_json(self.path, {})
        self.apply()
        self.write_json(self.path, {**self.read_json(self.path), "defaultRuntimeMode": "full"})
        self.apply()
        self.write_json(self.path, {**self.read_json(self.path), "defaultRuntimeMode": "auto"})
        self.apply()
        claims = self.claims(self.path)
        self.assertNotIn(key("defaultRuntimeMode"), claims["values"])
        self.assertIn(key("defaultRuntimeMode"), claims["released"])
        self.assertFalse(self.notes(), "an equal value needs no note")

    def test_preexisting_equal_value_is_not_claimed(self):
        self.write_json(self.path, {"defaultRuntimeMode": "auto"})
        self.apply()
        claims = self.claims(self.path)
        self.assertNotIn(key("defaultRuntimeMode"), claims["values"])
        self.assertNotIn(key("defaultRuntimeMode"), claims["released"])
        del self.route["t3_settings"]
        self.apply()
        self.assertEqual(self.read_json(self.path)["defaultRuntimeMode"], "auto")

    def test_preexisting_different_device_approval_is_left_with_note(self):
        self.write_json(self.path, {"requireConnectDeviceApproval": False})
        self.apply()
        self.assertIs(self.read_json(self.path)["requireConnectDeviceApproval"], False)
        self.assertNotIn(key("requireConnectDeviceApproval"), self.claims(self.path)["values"])
        self.assertNoted("requireConnectDeviceApproval", self.path)

    def test_equality_is_exact_json_so_one_is_not_true(self):
        self.write_json(self.path, {"requireConnectDeviceApproval": 1})
        self.apply()
        self.assertEqual(json.dumps(self.read_json(self.path)["requireConnectDeviceApproval"]), "1")
        self.assertNotIn(key("requireConnectDeviceApproval"), self.claims(self.path)["values"])
        self.assertNoted("requireConnectDeviceApproval", self.path)

    def test_preexisting_different_model_selection_is_left_with_note(self):
        existing = {"instanceId": "claudeAgent", "model": "mine"}
        self.write_json(self.path, {"defaultModelSelection": existing})
        self.select("m1")
        self.apply()
        self.assertEqual(self.read_json(self.path)["defaultModelSelection"], existing)
        self.assertNotIn(key("defaultModelSelection"), self.claims(self.path)["values"])
        self.assertNoted("defaultModelSelection", self.path)

    def test_preexisting_different_launch_args_are_left_with_note(self):
        self.write_json(self.path, {"providerInstances": {
            "claudeAgent": {"driver": "claudeAgent", "config": {"launchArgs": "--existing"}}}})
        self.launch("--harness")
        self.apply()
        self.assertEqual(self.launch_value(), "--existing")
        self.assertNotIn(key(*self.LAUNCH), self.claims(self.path)["values"])
        self.assertNoted("providerInstances.claudeAgent.config.launchArgs", self.path)

    def test_unwanted_unchanged_model_selection_is_removed(self):
        self.write_json(self.path, {"theme": "dark"})
        self.select("m1")
        self.apply()
        del self.route["t3_model_selection"]
        self.apply()
        live = self.read_json(self.path)
        self.assertNotIn("defaultModelSelection", live)
        self.assertNotIn(key("defaultModelSelection"), self.claims(self.path)["values"])
        self.assertEqual(live["theme"], "dark")

    def test_unwanted_changed_model_selection_is_kept_and_claim_dropped(self):
        self.write_json(self.path, {})
        self.select("m1")
        self.apply()
        live = self.read_json(self.path)
        live["defaultModelSelection"]["model"] = "mine"
        self.write_json(self.path, live)
        del self.route["t3_model_selection"]
        self.apply()
        self.assertEqual(self.read_json(self.path)["defaultModelSelection"], live["defaultModelSelection"])
        claims = self.claims(self.path)
        self.assertNotIn(key("defaultModelSelection"), claims["values"])

    def test_unwanted_unchanged_launch_args_are_removed(self):
        self.write_json(self.path, {})
        self.launch("--harness")
        self.apply()
        del self.route["t3_provider_bindings"]
        self.apply()
        self.assertIsNone(self.launch_value())

    def test_route_retirement_removes_unchanged_claims_and_drops_record(self):
        self.write_json(self.path, {"theme": "dark"})
        self.apply()
        self.write_json(self.path, {**self.read_json(self.path), "requireConnectDeviceApproval": False})
        self.apply()
        del self.route["t3_settings"]
        self.apply()
        self.assertTrue(self.path.exists())
        live = self.read_json(self.path)
        self.assertNotIn("defaultRuntimeMode", live)
        self.assertIs(live["requireConnectDeviceApproval"], False)
        self.assertEqual(live["theme"], "dark")
        self.assertNotIn(str(self.path), self.owned())


class InstructionBlockRules(ClaimsCase):
    def setUp(self):
        super().setUp()
        self.path = self.host / "AGENTS.md"
        self.route = {"id": "codex", "provider": "codex", "instruction": str(self.path)}
        self.routes = [self.route]
        self.policy = self.fixture.revision / "policy" / "personal-policy.md"

    def text(self):
        return self.path.read_bytes().decode("utf-8")

    def assertBlockNoted(self):
        matching = [note for note in self.notes()
                    if self.path.name in note and ("BEGIN agent-harness" in note or "block" in note.lower())]
        self.assertTrue(matching, f"no note names the block in {self.path.name}: {self.notes()}")

    def test_block_is_appended_at_end_and_claimed(self):
        self.path.write_text("Personal note.\n", newline="\n")
        self.apply()
        found = block(self.text())
        self.assertTrue(found["prefix"].startswith("Personal note.\n"))
        self.assertEqual(found["suffix"], "")
        self.assertIn("Shared engineering guidance.", found["body"])
        self.assertEqual(self.claims(self.path)["blocks"][found["begin"]], found["body"])

    def test_unchanged_block_is_updated(self):
        self.path.write_text("Personal note.\n", newline="\n")
        self.apply()
        self.policy.write_text("Updated release policy.\n", newline="\n")
        self.apply()
        found = block(self.text())
        self.assertIn("Updated release policy.", found["body"])
        self.assertNotIn("Shared engineering guidance.", found["body"])
        self.assertEqual(self.claims(self.path)["blocks"][found["begin"]], found["body"])

    def test_edited_block_is_left_and_released_with_note(self):
        self.path.write_text("Personal note.\n", newline="\n")
        self.apply()
        edited = self.text().replace("Shared engineering guidance.", "My local policy.")
        self.path.write_text(edited, newline="\n")
        self.policy.write_text("Updated release policy.\n", newline="\n")
        self.apply()
        self.assertEqual(self.text(), edited)
        begin = block(edited)["begin"]
        self.assertIn(f"block:{begin}", self.claims(self.path)["released"])
        self.assertBlockNoted()
        self.apply()
        self.assertEqual(self.text(), edited)

    def test_deleted_block_is_not_readded(self):
        self.path.write_text("Personal note.\n", newline="\n")
        self.apply()
        begin = block(self.text())["begin"]
        self.path.write_text("Personal note.\nMore notes.\n", newline="\n")
        self.apply()
        self.assertEqual(self.text(), "Personal note.\nMore notes.\n")
        self.assertIn(f"block:{begin}", self.claims(self.path)["released"])
        self.apply()
        self.assertEqual(self.text(), "Personal note.\nMore notes.\n")

    def test_block_without_claim_or_release_is_a_binding_error(self):
        self.path.write_text("Personal note.\n", newline="\n")
        self.apply()
        other = self.host / "OTHER.md"
        other.write_bytes(self.path.read_bytes())
        with self.assertRaises(BindingError):
            self.fixture.mutations({"id": "other", "provider": "codex", "instruction": str(other)}, previous={})

    def test_text_outside_block_is_preserved_byte_for_byte(self):
        self.path.write_bytes("Personal note with trailing spaces.   \n\n# Heading ☃\n".encode())
        self.apply()
        found = block(self.text())
        prefix = "Top line added by the user.\n" + found["prefix"]
        suffix = "Appended after the block \U0001f600\n\tindented\n"
        self.path.write_bytes((prefix + self.text()[len(found["prefix"]):] + suffix).encode("utf-8"))
        self.apply()
        self.policy.write_text("Updated release policy.\n", newline="\n")
        self.apply()
        found = block(self.text())
        self.assertEqual(found["prefix"], prefix)
        self.assertEqual(found["suffix"], suffix)
        self.assertIn("Updated release policy.", found["body"])

    def test_retirement_removes_block_and_keeps_user_text(self):
        self.path.write_text("Personal note.\n", newline="\n")
        self.apply()
        with self.path.open("a", newline="\n") as handle:
            handle.write("Later note.\n")
        self.apply()
        del self.route["instruction"]
        self.apply()
        text = self.text()
        self.assertIsNone(block(text))
        self.assertIn("Personal note.\n", text)
        self.assertIn("Later note.\n", text)
        self.assertNotIn(str(self.path), self.owned())

    def test_shared_file_created_by_install_is_not_deleted_on_retirement(self):
        self.apply()
        self.assertIsNotNone(block(self.text()))
        del self.route["instruction"]
        self.apply()
        self.assertTrue(self.path.exists())
        self.assertIsNone(block(self.text()))

    def test_claude_native_writes_rules_file_and_leaves_claude_md_alone(self):
        spaced_state = self.host / "Application Support" / "agent-harness"
        claude_md = self.host / "CLAUDE.md"
        claude_settings = self.host / "settings.json"
        claude_md.write_text("Personal note.\n", newline="\n")
        rules_file = self.host / "rules" / "agent-harness.md"
        from adapters.bindings import plan

        routes = [{"id": "claude", "provider": "claude", "instruction": str(claude_md),
                   "settings": str(claude_settings)}]
        mutations = plan(self.fixture.revision, {"routes": routes}, spaced_state, {}, live_root=self.fixture.live)
        by_path = {item.path: item for item in mutations}
        self.assertNotIn(claude_md, by_path)
        self.assertEqual(claude_md.read_text(encoding="utf-8"), "Personal note.\n")
        self.assertIn("Shared engineering guidance.", by_path[rules_file].content.decode("utf-8"))
        rules_file.parent.mkdir(parents=True, exist_ok=True)
        rules_file.write_bytes(by_path[rules_file].content)
        self.policy.write_text("Updated release policy.\n", newline="\n")
        previous = {str(rules_file): {"routes": ["claude"], "before": {"kind": "missing"},
                                      "current": {"kind": "file", "data": "", "mode": 0o644}}}
        again = {item.path: item for item in plan(
            self.fixture.revision, {"routes": routes}, spaced_state, previous, live_root=self.fixture.live)}
        self.assertNotIn(claude_md, again)
        self.assertIn("Updated release policy.", again[rules_file].content.decode("utf-8"))

    def test_claude_native_refuses_unowned_existing_rules_file(self):
        claude_md = self.host / "CLAUDE.md"
        claude_settings = self.host / "settings.json"
        rules_file = self.host / "rules" / "agent-harness.md"
        rules_file.parent.mkdir(parents=True, exist_ok=True)
        rules_file.write_text("User rules.\n", newline="\n")
        from adapters.bindings import plan

        routes = [{"id": "claude", "provider": "claude", "instruction": str(claude_md),
                   "settings": str(claude_settings)}]
        with self.assertRaisesRegex(BindingError, "did not create it"):
            plan(self.fixture.revision, {"routes": routes}, self.fixture.state, {}, live_root=self.fixture.live)

    def test_claude_dotfiles_and_linked_layouts_keep_marked_block(self):
        from adapters.bindings import plan

        claude_home = self.host / "claude-home"
        dotfiles = self.host / "dotfiles"
        claude_home.mkdir()
        dotfiles.mkdir()
        claude_settings = claude_home / "settings.json"
        claude_settings.write_text("{}\n", newline="\n")
        backing = dotfiles / "CLAUDE.md"
        backing.write_text("Dotfiles intro.\n", newline="\n")
        linked = claude_home / "CLAUDE.md"
        try:
            linked.symlink_to(backing)
        except OSError as error:
            self.skipTest(f"OS does not permit symlinks: {error}")

        # Binding names the dotfiles backing file (outside claude home): keeps marked block, nothing written to dotfiles/rules.
        routes = [{"id": "claude", "provider": "claude", "instruction": str(backing),
                   "settings": str(claude_settings)}]
        by_path = {item.path: item for item in plan(
            self.fixture.revision, {"routes": routes}, self.fixture.state, {}, live_root=self.fixture.live)}
        self.assertIn(backing, by_path)
        self.assertNotIn(dotfiles / "rules" / "agent-harness.md", by_path)
        self.assertNotIn(claude_home / "rules" / "agent-harness.md", by_path)
        self.assertIn("Shared engineering guidance.", by_path[backing].content.decode("utf-8"))
        self.assertIn(BEGIN, by_path[backing].content.decode("utf-8"))

        # Binding names the symlinked CLAUDE.md directly: still does not fall into the rules-file branch.
        with self.assertRaisesRegex(BindingError, "backing file for symlink"):
            plan(self.fixture.revision,
                 {"routes": [{"id": "claude", "provider": "claude", "instruction": str(linked),
                              "settings": str(claude_settings)}]},
                 self.fixture.state, {}, live_root=self.fixture.live)

        # Plain CLAUDE.md with a linked rules/ folder also keeps the marked block.
        linked.unlink()
        linked.write_text("Plain intro.\n", newline="\n")
        dotfiles_rules = dotfiles / "claude-rules"
        dotfiles_rules.mkdir()
        rules_link = claude_home / "rules"
        try:
            rules_link.symlink_to(dotfiles_rules, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"OS does not permit directory symlinks: {error}")
        linked_rules_routes = [{"id": "claude", "provider": "claude", "instruction": str(linked),
                                "settings": str(claude_settings)}]
        by_path = {item.path: item for item in plan(
            self.fixture.revision, {"routes": linked_rules_routes}, self.fixture.state, {},
            live_root=self.fixture.live)}
        self.assertIn(linked, by_path)
        self.assertNotIn(rules_link / "agent-harness.md", by_path)
        self.assertIn(BEGIN, by_path[linked].content.decode("utf-8"))

    def test_claude_without_settings_keeps_marked_block(self):
        from adapters.bindings import plan

        claude_md = self.host / "CLAUDE.md"
        routes = [{"id": "claude", "provider": "claude", "instruction": str(claude_md)}]
        by_path = {item.path: item for item in plan(
            self.fixture.revision, {"routes": routes}, self.fixture.state, {}, live_root=self.fixture.live)}
        self.assertIn(claude_md, by_path)
        self.assertNotIn(self.host / "rules" / "agent-harness.md", by_path)
        self.assertIn(BEGIN, by_path[claude_md].content.decode("utf-8"))

    def test_claude_dedicated_t3_instruction_stays_inline(self):
        t3_file = self.fixture.state / "instructions" / "claude-t3.md"
        from adapters.bindings import plan

        routes = [{"id": "claude-t3", "provider": "claude", "instruction": str(t3_file), "t3_delegation": True}]
        by_path = {item.path: item for item in plan(
            self.fixture.revision, {"routes": routes}, self.fixture.state, {}, live_root=self.fixture.live)}
        self.assertIn(t3_file, by_path)
        self.assertNotIn(t3_file.parent / "rules" / "agent-harness.md", by_path)
        self.assertNotIn(self.fixture.state / "claude-t3-policy.md", by_path)
        text = by_path[t3_file].content.decode("utf-8")
        self.assertIn("## Working in T3", text)
        self.assertNotIn("@", text)


class CodexConfigRules(ClaimsCase):
    def setUp(self):
        super().setUp()
        self.path = self.host / "config.toml"
        self.route = {"id": "codex", "provider": "codex", "settings": str(self.path),
                      "permission": {"workspace": "profile", "reviewer": "user"}}
        self.routes = [self.route]

    def text(self):
        return self.path.read_text(encoding="utf-8")

    def toml(self):
        return tomllib.loads(self.text())

    def assertTopBlock(self):
        text = self.text()
        self.assertTrue(text.startswith(CODEX_BEGIN + "\n"), text[:200])
        found = block(text)
        self.assertEqual(found["begin"], CODEX_BEGIN)
        for line in found["body"].splitlines():
            stripped = line.strip()
            self.assertFalse(stripped.startswith("["), f"table header in codex block: {line}")
        tomllib.loads(found["body"])
        return found

    def test_block_is_at_top_with_only_top_level_keys(self):
        self.path.write_text('# user comment\nmodel = "sol"\n[feature]\nexperimental = true\n', newline="\n")
        self.apply()
        found = self.assertTopBlock()
        self.assertIn("approval_policy", found["body"])
        data = self.toml()
        self.assertEqual(data["approval_policy"], "on-request")
        self.assertEqual(data["model"], "sol")
        self.assertEqual(data["feature"], {"experimental": True})
        self.assertIn(CODEX_BEGIN, self.claims(self.path)["blocks"])
        self.assertEqual(self.record(self.path)["format"], "text")

    def test_user_key_appended_at_end_keeps_table_scope(self):
        self.path.write_text('model = "sol"\n[feature]\nexperimental = true\n', newline="\n")
        self.apply()
        with self.path.open("a", newline="\n") as handle:
            handle.write("extra = 1\n")
        self.assertEqual(self.toml()["feature"]["extra"], 1)
        self.apply()
        self.apply()
        data = self.toml()
        self.assertEqual(data["feature"], {"experimental": True, "extra": 1})
        self.assertNotIn("extra", data)
        self.assertTrue(self.text().endswith('[feature]\nexperimental = true\nextra = 1\n'))

    def test_user_permission_key_with_different_value_is_not_written(self):
        self.path.write_text('approval_policy = "never"\nmodel = "sol"\n', newline="\n")
        self.apply()
        data = self.toml()
        self.assertEqual(data["approval_policy"], "never")
        self.assertEqual(data["default_permissions"], ":workspace")
        found = block(self.text())
        self.assertNotIn("approval_policy", found["body"])
        self.assertNoted("approval_policy", self.path)

    def test_user_permission_key_with_same_value_is_not_written_again(self):
        self.path.write_text('approval_policy = "on-request"\nmodel = "sol"\n', newline="\n")
        self.apply()
        self.assertEqual(self.toml()["approval_policy"], "on-request")
        self.assertNotIn("approval_policy", block(self.text())["body"])
        self.assertTrue(self.text().endswith('approval_policy = "on-request"\nmodel = "sol"\n'))

    def test_edit_inside_codex_block_is_left_and_released_with_note(self):
        self.path.write_text('model = "sol"\n', newline="\n")
        self.apply()
        edited = self.text().replace('"on-request"', '"never"', 1)
        self.assertNotEqual(edited, self.text())
        self.path.write_text(edited, newline="\n")
        self.apply()
        self.assertEqual(self.text(), edited)
        self.assertIn(f"block:{CODEX_BEGIN}", self.claims(self.path)["released"])
        matching = [note for note in self.notes() if self.path.name in note
                    and (CODEX_BEGIN in note or "block" in note.lower())]
        self.assertTrue(matching, self.notes())

    def old_block_record(self, marker, body):
        self.installation = {"owned": {str(self.path): {
            "routes": ["codex"], "format": "text",
            "claims": {"values": {}, "items": {}, "blocks": {marker: body}, "released": []},
        }}}

    def test_unchanged_previous_permissions_block_is_removed(self):
        marker = "# BEGIN agent-harness permissions"
        body = 'approval_policy = "on-request"\napprovals_reviewer = "user"\ndefault_permissions = ":workspace"\n'
        self.path.write_text(f'{marker}\n{body}# END agent-harness permissions\nmodel = "sol"\n', newline="\n")
        self.old_block_record(marker, body)
        self.apply()
        text = self.text()
        self.assertNotIn("agent-harness permissions", text)
        self.assertTopBlock()
        data = self.toml()
        self.assertEqual((data["approval_policy"], data["approvals_reviewer"], data["default_permissions"]),
                         ("on-request", "user", ":workspace"))
        self.assertEqual(data["model"], "sol")
        self.assertNotIn(marker, self.claims(self.path)["blocks"])


class Preservation(ClaimsCase):
    T3_ORIGINAL = (
        '{\n'
        '    "theme": "dark",\n'
        '    "big": 9007199254740993.0,\n'
        '    "ints": [1],\n'
        '    "bools": [true],\n'
        '    "emoji": "\U0001f600",\n'
        '    "escaped": "\\ud83d\\ude00",\n'
        '    "nested": {\n'
        '        "depth": 1\n'
        '    }\n'
        '}\n'
    )
    TOKENS = ('"big": 9007199254740993.0', '"ints": [1]', '"bools": [true]', '"emoji": "\U0001f600"',
              '"escaped": "\\ud83d\\ude00"', '    "nested": {\n        "depth": 1\n    }')

    def check(self, path, original):
        path.write_text(original, encoding="utf-8", newline="\n")
        self.apply()
        installed = path.read_text(encoding="utf-8")
        for token in self.TOKENS:
            self.assertIn(token, installed)
        claimed = [json.loads(item) for item in self.claims(path)["values"]]
        self.assertTrue(claimed)
        self.assertEqual(without(json.loads(installed, parse_float=Decimal), claimed),
                         json.loads(original, parse_float=Decimal))
        edited = installed.replace('"depth": 1', '"depth": 2').replace(
            '"big": 9007199254740993.0', '"big": 9007199254740995.0')
        self.assertNotEqual(edited, installed)
        path.write_text(edited, encoding="utf-8", newline="\n")
        self.apply()
        self.assertEqual(path.read_text(encoding="utf-8"), edited)
        self.apply()
        self.assertEqual(path.read_text(encoding="utf-8"), edited)

    def test_t3_settings_user_edits_survive_two_reinstalls_byte_for_byte(self):
        path = self.host / "settings.json"
        self.routes = [{"id": "t3", "provider": "codex", "t3_settings": str(path)}]
        self.check(path, self.T3_ORIGINAL)

    def test_claude_settings_user_edits_survive_two_reinstalls_byte_for_byte(self):
        path = self.host / "claude-settings.json"
        self.routes = [{
            "id": "claude", "provider": "claude", "settings": str(path),
            "skills": str(self.host / "claude-skills"), "skill_delivery": "link", "permission": {"mode": "auto"},
        }]
        original = self.T3_ORIGINAL.replace(
            '    "theme": "dark",\n',
            '    "theme": "dark",\n    "permissions": {\n        "deny": ["Read(/secrets)"]\n    },\n'
            '    "skillOverrides": {\n        "mine": "on"\n    },\n')
        self.check(path, original)


class Records(ClaimsCase):
    def test_shared_records_have_format_and_claims_without_snapshots(self):
        settings = self.host / "settings.json"
        instruction = self.host / "AGENTS.md"
        config = self.host / "config.toml"
        settings.write_text('{"theme": "dark"}\n', newline="\n")
        config.write_text('model = "sol"\n', newline="\n")
        self.routes = [
            {"id": "t3", "provider": "codex", "t3_settings": str(settings)},
            {"id": "codex", "provider": "codex", "instruction": str(instruction), "settings": str(config),
             "permission": {"workspace": "profile", "reviewer": "user"}},
        ]
        self.apply()
        for path, fmt in ((settings, "json"), (instruction, "text"), (config, "text")):
            with self.subTest(path=path.name):
                record = self.record(path)
                self.assertEqual(record["format"], fmt)
                self.assertNotIn("before", record)
                self.assertNotIn("current", record)
                self.assertTrue(record["routes"])
                self.assertTrue({"values", "items", "blocks", "released"} <= set(record["claims"]))
        self.assertEqual(self.record(settings)["routes"], ["t3"])
        self.assertEqual(self.claims(settings)["values"][key("defaultRuntimeMode")], "auto")

    def test_planned_change_carries_basis_format_and_claims(self):
        settings = self.host / "settings.json"
        original = b'{"theme": "dark"}\n'
        settings.write_bytes(original)
        self.routes = [{"id": "t3", "provider": "codex", "t3_settings": str(settings)}]
        mutation, = [item for item in self.plan() if item.path == settings]
        self.assertEqual(mutation.basis, original)
        self.assertEqual(mutation.fmt, "json")
        self.assertEqual(mutation.claims["values"][key("defaultRuntimeMode")], "auto")
        self.assertIsInstance(mutation.notes, tuple)
        self.assertFalse(hasattr(mutation, "merged"))
        self.assertFalse(hasattr(mutation, "baseline"))

    def assertRepeatWritesNothing(self, *paths):
        self.apply()
        before = {path: path.read_bytes() for path in paths}
        recorded = copy.deepcopy(self.owned())
        mutations = self.plan()
        changes = tx.differences(mutations, self.owned())
        for path in paths:
            with self.subTest(path=path.name):
                if str(path) in changes:
                    planned = [item for item in mutations if item.path == path]
                    self.assertTrue(planned)
                    self.assertEqual(planned[0].content, before[path])
        self.apply(mutations)
        for path in paths:
            self.assertEqual(path.read_bytes(), before[path])
        self.assertEqual({path: self.owned()[str(path)]["claims"] for path in map(str, paths)},
                         {path: recorded[path]["claims"] for path in map(str, paths)})

    def test_repeated_identical_json_install_writes_nothing(self):
        settings = self.host / "settings.json"
        settings.write_text('{\n    "theme": "dark"\n}\n', newline="\n")
        self.routes = [{"id": "t3", "provider": "claude", "t3_settings": str(settings),
                        "t3_model_selection": {"instanceId": "codex", "model": "m1"}}]
        self.assertRepeatWritesNothing(settings)

    def test_repeated_identical_text_install_writes_nothing(self):
        instruction = self.host / "AGENTS.md"
        config = self.host / "config.toml"
        instruction.write_text("Personal note.\n", newline="\n")
        config.write_text('model = "sol"\n[feature]\nexperimental = true\n', newline="\n")
        self.routes = [{"id": "codex", "provider": "codex", "instruction": str(instruction),
                        "settings": str(config), "permission": {"workspace": "profile", "reviewer": "user"}}]
        self.assertRepeatWritesNothing(instruction, config)


class RacesAndRecovery(ClaimsCase):
    def setUp(self):
        super().setUp()
        self.path = self.host / "settings.json"
        self.instruction = self.host / "CLAUDE.md"
        self.route = {"id": "t3", "provider": "claude", "t3_settings": str(self.path)}
        self.routes = [self.route]

    def test_json_edit_between_plan_and_write_conflicts(self):
        self.path.write_text('{"theme": "dark"}\n', newline="\n")
        planned = self.plan()
        self.path.write_text('{"theme": "light"}\n', newline="\n")
        with self.assertRaises(tx.Conflict):
            self.apply(planned)
        self.assertEqual(self.path.read_text(), '{"theme": "light"}\n')

    def test_text_edit_between_plan_and_write_conflicts(self):
        instruction = self.host / "AGENTS.md"
        self.routes = [{"id": "codex", "provider": "codex", "instruction": str(instruction)}]
        instruction.write_text("Personal note.\n", newline="\n")
        self.apply()
        self.fixture.revision.joinpath("policy", "personal-policy.md").write_text("Updated release policy.\n", newline="\n")
        planned = self.plan()
        edited = instruction.read_text() + "Late user note.\n"
        instruction.write_text(edited, newline="\n")
        with self.assertRaises(tx.Conflict):
            self.apply(planned)
        self.assertEqual(instruction.read_text(), edited)

    def test_restore_returns_shared_files_to_pre_install_bytes(self):
        instruction = self.host / "AGENTS.md"
        self.routes = [self.route, {"id": "codex", "provider": "codex", "instruction": str(instruction)}]
        settings = b'{\n    "theme": "dark", "n": 1.50\n}\n'
        notes = b"Personal note.\r\n"
        self.path.write_bytes(settings)
        instruction.write_bytes(notes)
        self.apply()
        self.assertNotEqual(self.path.read_bytes(), settings)
        self.assertNotEqual(instruction.read_bytes(), notes)
        tx.restore(self.fixture.state, self.installation)
        self.assertEqual(self.path.read_bytes(), settings)
        self.assertEqual(instruction.read_bytes(), notes)

    def test_restore_after_second_install_returns_state_before_it(self):
        self.path.write_text('{"theme": "dark"}\n', newline="\n")
        self.apply()
        self.write_json(self.path, {**self.read_json(self.path), "theme": "light"})
        between = self.path.read_bytes()
        self.route["t3_model_selection"] = {"instanceId": "codex", "model": "m1"}
        self.apply()
        self.assertNotEqual(self.path.read_bytes(), between)
        tx.restore(self.fixture.state, self.installation)
        self.assertEqual(self.path.read_bytes(), between)

    def test_interrupted_install_is_recovered(self):
        original = b'{"theme": "dark"}\n'
        self.path.write_bytes(original)
        locked = self.host / "locked"
        locked.write_text("a file where the plan needs a folder", newline="\n")
        mutations = [*self.plan(), Mutation(path=locked / "blocked.txt", routes=("t3",), content=b"x")]
        with self.assertRaises(Exception):
            self.apply(mutations)
        tx.recover(self.fixture.state)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse((self.fixture.state / "pending.json").exists())


if __name__ == "__main__":
    unittest.main()
