"""Regressions found in the independent review of claim-based ownership."""

import unittest

import tomllib

from adapters.bindings import plan
from adapters.settings import BindingError
from scripts import transactions as tx
from tests import test_claims as cases
from tests.test_claims import ClaimsCase


class JsonOwnership(unittest.TestCase):
    def fixture(self, case_type):
        fixture = case_type()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    def test_parallel_t3_model_choice_remains_the_users_on_retirement(self):
        case = self.fixture(cases.T3ValueRules)
        case.select("initial")
        case.apply()
        live = case.read_json(case.path)
        live["defaultModelSelection"]["model"] = "new-choice"
        case.write_json(case.path, live)
        case.select("new-choice")
        case.apply()
        del case.route["t3_model_selection"]
        case.apply()
        self.assertEqual(case.read_json(case.path).get("defaultModelSelection"),
                         {"instanceId": "codex", "model": "new-choice"})

    def test_t3_user_driver_is_not_deleted(self):
        case = self.fixture(cases.T3ValueRules)
        case.launch("--first")
        case.apply()
        live = case.read_json(case.path)
        live["providerInstances"]["claudeAgent"]["driver"] = "codex"
        case.write_json(case.path, live)
        case.apply()
        case.apply()
        del case.route["t3_provider_bindings"]
        case.apply()
        self.assertEqual(case.read_json(case.path)["providerInstances"]["claudeAgent"].get("driver"), "codex")

    def test_retiring_zero_byte_settings_keeps_the_file(self):
        case = self.fixture(cases.T3ValueRules)
        case.apply()
        case.path.write_bytes(b"")
        del case.route["t3_settings"]
        case.apply()
        self.assertTrue(case.path.is_file())

    def test_emptied_settings_file_is_not_deleted_on_reinstall(self):
        case = self.fixture(cases.T3ValueRules)
        case.apply()
        case.path.write_bytes(b"")
        case.apply()
        self.assertTrue(case.path.is_file())


class TomlScope(ClaimsCase):
    def setUp(self):
        super().setUp()
        self.path = self.host / "config.toml"
        self.route = {"id": "codex", "provider": "codex", "settings": str(self.path),
                      "permission": {"workspace": "profile", "reviewer": "user"}}
        self.routes = [self.route]

    def assert_refused_unchanged(self):
        before = self.path.read_bytes()
        with self.assertRaisesRegex(BindingError, "meaning of your settings|invalid TOML"):
            self.apply()
        self.assertEqual(self.path.read_bytes(), before)

    def test_harness_block_under_a_user_table_is_refused(self):
        self.apply()
        self.path.write_text("[features]\nflags = true\n" + self.path.read_text())
        self.route["permission"]["reviewer"] = "auto_review"
        self.assert_refused_unchanged()

    def test_user_lines_after_the_block_keep_their_table(self):
        self.path.write_text('[profiles.work]\nmodel = "work"\n')
        self.apply()
        self.path.write_text(self.path.read_text() + 'model_reasoning_effort = "high"\n')
        expected = tomllib.loads(self.path.read_text())
        self.route["permission"]["reviewer"] = "auto_review"
        self.apply()
        result = tomllib.loads(self.path.read_text())
        self.assertEqual(result["profiles"], expected["profiles"])
        self.assertEqual(result["approvals_reviewer"], "auto_review")


class SharedFiles(ClaimsCase):
    def test_deleted_instruction_file_stays_absent(self):
        path = self.host / "AGENTS.md"
        self.routes = [{"id": "codex", "provider": "codex", "instruction": str(path)}]
        self.apply()
        path.unlink()
        self.apply()
        self.assertFalse(path.exists())

    def test_second_install_still_reports_a_removed_policy_block(self):
        path = self.host / "AGENTS.md"
        self.routes = [{"id": "codex", "provider": "codex", "instruction": str(path)}]
        path.write_text("A personal note.\n")
        self.apply()
        path.write_text("A personal note.\n")
        self.apply()
        self.assertTrue(self.notes())
        self.apply()
        self.assertTrue(self.notes())

    def test_unchanged_reinstall_keeps_the_last_useful_undo(self):
        settings, instruction = self.host / "settings.json", self.host / "AGENTS.md"
        self.routes = [{"id": "r", "provider": "claude", "t3_settings": str(settings),
                        "instruction": str(instruction)}]
        self.write_json(settings, {"defaultRuntimeMode": "auto", "requireConnectDeviceApproval": True})
        self.apply()
        undo = self.installation["previous"]["changes"]
        self.assertIn(str(instruction), undo)
        self.assertEqual(self.apply(), {})
        self.assertNotIn(str(settings), self.owned())
        self.assertEqual(self.installation["previous"]["changes"], undo)


class RecheckFindings(ClaimsCase):
    def setUp(self):
        super().setUp()
        self.path = self.host / "settings.json"
        self.route = {"id": "t3", "provider": "claude", "t3_settings": str(self.path)}
        self.routes = [self.route]

    select = cases.T3ValueRules.select
    launch = cases.T3ValueRules.launch

    def test_release_survives_a_field_being_briefly_unbound(self):
        self.select("initial")
        self.apply()
        live = self.read_json(self.path)
        del live["defaultModelSelection"]
        self.write_json(self.path, live)
        self.apply()
        self.launch("--keep-file-bound")
        del self.route["t3_model_selection"]
        self.apply()
        self.select("initial")
        self.apply()
        self.assertNotIn("defaultModelSelection", self.read_json(self.path))

    def test_restore_ignores_a_file_the_last_install_did_not_change(self):
        instruction = self.host / "AGENTS.md"
        self.select("initial")
        self.apply()
        live = self.read_json(self.path)
        live["defaultModelSelection"]["model"] = "mine"
        self.write_json(self.path, live)
        self.route["instruction"] = str(instruction)
        self.apply()
        self.write_json(self.path, {**self.read_json(self.path), "theme": "light"})
        tx.restore(self.fixture.state, self.installation)
        self.assertFalse(instruction.exists())
        self.assertEqual(self.read_json(self.path)["theme"], "light")

    def test_an_active_path_the_harness_did_not_create_is_refused(self):
        active = self.fixture.state / "active"
        active.parent.mkdir(parents=True, exist_ok=True)
        active.write_text("personal")
        with self.assertRaisesRegex(BindingError, "did not create it"):
            plan(self.fixture.revision, {"routes": self.routes}, self.fixture.state, {},
                 live_root=self.fixture.live)
        self.assertEqual(active.read_text(), "personal")

