import json
import os
import unittest

from adapters.bindings import plan
from scripts import transactions as tx
from tests.test_claims import ClaimsCase


class MergeGuardInstall(ClaimsCase):
    def setUp(self):
        super().setUp()
        host = self.host
        self.settings = host / "claude" / "settings.json"
        self.settings.parent.mkdir()
        self.settings.write_text('{"permissions": {"deny": ["Read(/secrets)"]}}\n')
        self.codex = host / "codex"
        self.codex.mkdir()
        self.config = host / "gitconfig"
        self.config.write_text("[user]\n\tname = Me\n")
        self.routes = [
            {"id": "claude", "provider": "claude", "settings": str(self.settings),
             "permission": {"mode": "default"}},
            {"id": "codex", "provider": "codex", "settings": str(self.codex / "config.toml"),
             "permission": {"workspace": "profile", "reviewer": "auto_review"}},
        ]
        self.guard = {"git_config": str(self.config), "git_hook": "config"}

    def plan(self):
        bindings = {"routes": self.routes, "merge_guard": self.guard}
        self.planned = plan(self.fixture.revision, bindings, self.fixture.state, self.owned(),
                            live_root=self.fixture.live)
        return self.planned

    def apply(self, mutations=None):
        mutations = self.plan() if mutations is None else mutations
        ids = {route["id"] for route in self.routes}
        changes = tx.differences(mutations, self.owned())
        result = tx.history(self.installation, changes, checkout=str(self.fixture.revision), revision="guard",
                            root=self.fixture.live, routes={i: {"root": str(self.fixture.live)} for i in ids})
        tx.commit(self.fixture.state, changes, result)
        self.installation = result
        return changes

    def test_install_writes_everything_and_restore_removes_it(self):
        before = {path: path.read_bytes() for path in (self.settings, self.config)}
        self.apply()
        base = self.fixture.state / "git-hooks"
        self.assertTrue(os.access(base / "agent-harness-pre-push-guard", os.X_OK))
        self.assertIn("[include]", self.config.read_text())
        self.assertTrue(self.config.read_text().startswith("[user]\n\tname = Me\n"))
        deny = json.loads(self.settings.read_text())["permissions"]["deny"]
        self.assertEqual(deny[0], "Read(/secrets)")
        self.assertIn("Bash(glab mr merge *)", deny)
        self.assertTrue((self.codex / "rules" / "agent-harness.rules").is_file())
        self.assertEqual(self.apply(), {})
        tx.restore(self.fixture.state, self.installation)
        self.assertEqual(self.settings.read_bytes(), before[self.settings])
        self.assertEqual(self.config.read_bytes(), before[self.config])
        self.assertFalse((base / "agent-harness-pre-push-guard").exists())
        self.assertFalse((self.codex / "rules" / "agent-harness.rules").exists())

    def test_auto_on_an_old_git_installs_no_hook_and_says_so(self):
        from unittest.mock import patch

        self.guard = {"git_config": str(self.config)}
        with patch("adapters.merge_guard.git_version", return_value=(2, 43)):
            self.apply()
        self.assertNotIn("core", self.config.read_text())
        self.assertTrue(any("deny rules are the only push guard" in note for note in self.notes()))
        self.assertTrue((self.codex / "rules" / "agent-harness.rules").is_file())

    def test_retiring_a_settings_only_codex_guard_removes_its_rules_even_without_a_claim_record(self):
        self.routes = [{"id": "codex", "provider": "codex", "settings": str(self.codex / "config.toml")}]
        self.guard = {"git_config": str(self.config), "git_hook": "config"}
        self.apply()
        self.assertTrue((self.codex / "rules" / "agent-harness.rules").is_file())
        self.guard = None
        self.apply()
        self.assertFalse((self.codex / "rules" / "agent-harness.rules").exists())
        self.apply()

    def test_removing_the_guard_from_bindings_retires_it(self):
        self.apply()
        self.guard = None
        self.apply()
        self.assertEqual(self.config.read_text(), "[user]\n\tname = Me\n")
        self.assertEqual(json.loads(self.settings.read_text())["permissions"]["deny"], ["Read(/secrets)"])
        self.assertFalse((self.fixture.state / "git-hooks" / "agent-harness-pre-push-guard").exists())
        self.assertFalse((self.codex / "rules" / "agent-harness.rules").exists())


    def test_a_program_rewriting_its_settings_does_not_turn_the_guard_off(self):
        self.apply()
        self.settings.write_text('{"permissions": {"deny": ["Read(/secrets)"]}}\n')
        self.apply()
        deny = json.loads(self.settings.read_text())["permissions"]["deny"]
        self.assertIn("Bash(glab mr merge *)", deny)
        self.assertTrue(any("push guard" in note for note in self.notes()))
        self.assertFalse([mark for mark in self.claims(self.settings)["released"] if "merge" in mark])

    def test_guard_rules_recorded_as_removed_by_an_older_release_come_back(self):
        self.apply()
        claims = self.claims(self.settings)
        rules = claims["items"].pop(json.dumps(["permissions", "deny"]))
        claims["released"] = [f"item:{json.dumps(['permissions', 'deny'])}:{json.dumps(rule)}" for rule in rules]
        self.settings.write_text('{"permissions": {"deny": ["Read(/secrets)"]}}\n')
        self.apply()
        deny = json.loads(self.settings.read_text())["permissions"]["deny"]
        self.assertEqual(sorted(deny), sorted(["Read(/secrets)", *rules]))
        self.assertFalse([mark for mark in self.claims(self.settings)["released"] if '"deny"' in mark])


if __name__ == "__main__":
    unittest.main()
