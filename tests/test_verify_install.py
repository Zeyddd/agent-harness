import contextlib
import io
import json
import shlex
import tempfile
import unittest
from pathlib import Path

from scripts import verify_install
from scripts.transactions import snapshot


class VerifyInstall(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.state, self.release = root / "state", root / "state" / "releases" / ("a" * 40)
        (self.release / "skills" / "core").mkdir(parents=True)
        self.link = root / "skills" / "core"
        self.link.parent.mkdir()
        self.link.symlink_to(self.release / "skills" / "core")
        self.settings, self.rules = root / "settings.json", root / "AGENTS.md"
        self.settings.write_text(json.dumps({"theme": "dark", "mode": "auto"}))
        self.rules.write_text("mine\n<!-- BEGIN x -->\nrules\n<!-- END x -->\n")
        self.record = {"revision": "a" * 40, "root": str(self.release), "owned": {
            str(self.link): {"routes": ["r"], "before": {"kind": "missing"}, "current": snapshot(self.link)},
            str(self.settings): {"routes": ["r"], "format": "json", "claims": {
                "values": {'["mode"]': "auto"}, "items": {}, "blocks": {}, "released": []}},
            str(self.rules): {"routes": ["r"], "format": "text", "claims": {
                "values": {}, "items": {}, "blocks": {"<!-- BEGIN x -->": "rules\n"}, "released": []}},
        }}
        (self.state / "installation.json").write_text(json.dumps(self.record))

    def run_check(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = verify_install.main(["--state", str(self.state)])
        return code, output.getvalue()

    def test_intact_install_passes(self):
        self.assertEqual(self.run_check()[0], 0)

    def test_broken_harness_link_fails(self):
        (self.release / "skills" / "core").rmdir()
        code, output = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("broken link", output)

    def test_user_edits_to_shared_values_are_reported_not_failed(self):
        self.settings.write_text(json.dumps({"theme": "light", "mode": "full"}))
        self.rules.write_text("mine\n")
        code, output = self.run_check()
        self.assertEqual(code, 0)
        self.assertIn("mode", output)
        self.assertIn("block removed", output)

    def test_a_removed_or_changed_required_guard_fails_without_crashing(self):
        claims = self.record["owned"][str(self.settings)]["claims"]
        claims["values"]['["guard"]'] = {"on": True}
        claims["required"] = ['["guard"]']
        (self.state / "installation.json").write_text(json.dumps(self.record))
        for content in ('{"mode": "auto"}', '{"mode": "auto", "guard": {"on": false}}'):
            self.settings.write_text(content)
            code, output = self.run_check()
            self.assertEqual(code, 1, content)
            self.assertIn("guard", output)
        self.settings.write_text('{"mode": "full", "guard": {"on": true}}')
        self.assertEqual(self.run_check()[0], 0)

    def test_crlf_line_endings_do_not_count_as_an_edited_block(self):
        self.record["owned"][str(self.rules)]["claims"]["blocks"]["<!-- BEGIN x -->"] = "rules\r\n"
        (self.state / "installation.json").write_text(json.dumps(self.record))
        self.rules.write_bytes(b"mine\r\n<!-- BEGIN x -->\r\nrules\r\n<!-- END x -->\r\n")
        code, output = self.run_check()
        self.assertEqual(code, 0)
        self.assertNotIn("edited", output)

    def test_a_missing_enforced_item_fails_with_a_fix_hint(self):
        rule = "Bash(gh pr merge *)"
        claims = self.record["owned"][str(self.settings)]["claims"]
        claims["items"]['["permissions", "deny"]'] = [rule, "Bash(mine)"]
        claims["enforced"] = {'["permissions", "deny"]': [rule]}
        (self.state / "installation.json").write_text(json.dumps(self.record))
        self.settings.write_text(json.dumps({"mode": "auto", "permissions": {"deny": [rule, "Bash(mine)"]}}))
        self.assertEqual(self.run_check()[0], 0)
        self.settings.write_text(json.dumps({"mode": "auto", "permissions": {"deny": ["Bash(mine)"]}}))
        code, output = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("FAIL", output)
        self.assertIn("re-run the install", output)
        self.assertNotIn("CHANGED BY YOU", output)
        self.settings.write_text(json.dumps({"mode": "auto", "permissions": {"deny": [rule]}}))
        code, output = self.run_check()
        self.assertEqual((code, "CHANGED BY YOU" in output), (0, True))

    def test_a_missing_or_edited_required_block_fails_with_a_fix_hint(self):
        self.record["owned"][str(self.rules)]["claims"]["required"] = ["<!-- BEGIN x -->"]
        (self.state / "installation.json").write_text(json.dumps(self.record))
        for content in ("mine\n", "mine\n<!-- BEGIN x -->\nother\n<!-- END x -->\n"):
            self.rules.write_text(content)
            code, output = self.run_check()
            self.assertEqual(code, 1, content)
            self.assertIn("re-run the install", output)

    def test_missing_shared_file_fails(self):
        self.settings.unlink()
        self.assertEqual(self.run_check()[0], 1)

    def test_a_record_with_no_root_reports_nothing_installed(self):
        (self.state / "installation.json").write_text(json.dumps({"root": None, "revision": None, "owned": {}}))
        code, output = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("No installation is recorded", output)

    def test_a_deleted_file_with_only_released_claims_passes(self):
        self.rules.unlink()
        self.record["owned"][str(self.rules)]["claims"] = {
            "values": {}, "items": {}, "blocks": {}, "released": ["block:<!-- BEGIN x -->"]}
        (self.state / "installation.json").write_text(json.dumps(self.record))
        self.assertEqual(self.run_check()[0], 0)

    def test_a_launch_argument_naming_a_deleted_instruction_file_fails(self):
        instruction = self.state / "instructions" / "claude-t3.md"
        arguments = shlex.join(["--append-system-prompt-file", str(instruction)])
        key = '["providerInstances", "claudeAgent", "config", "launchArgs"]'
        self.settings.write_text(json.dumps({"providerInstances": {"claudeAgent": {"config": {"launchArgs": arguments}}}}))
        self.record["owned"][str(self.settings)]["claims"]["values"] = {key: arguments}
        (self.state / "installation.json").write_text(json.dumps(self.record))
        code, output = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("claude-t3.md", output)
        instruction.parent.mkdir()
        instruction.write_text("x")
        self.assertEqual(self.run_check()[0], 0)

    def test_an_invalid_codex_config_fails_even_when_the_managed_block_is_intact(self):
        config = self.rules.parent / "config.toml"
        config.write_text("# BEGIN x\na = 1\n# END x\nbroken = = 2\n")
        self.record["owned"][str(config)] = {"routes": ["r"], "format": "text", "claims": {
            "values": {}, "items": {}, "blocks": {"# BEGIN x": "a = 1\n"}, "released": []}}
        (self.state / "installation.json").write_text(json.dumps(self.record))
        code, output = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("not valid TOML", output)


class StaleRecords(unittest.TestCase):
    ROLES = {"roles": {"review": {"default": {"model_label": "GPT-6.3 Astra"}},
                       "partner": {"model_label": "Claude Opus 5.5"}}}

    def test_matching_records_pass(self):
        bindings = {"resolved_roles": {"review": {"model": "gpt-6.3-astra"}, "partner": {"model": "claude-opus-5-5"}}}
        self.assertEqual(verify_install.stale_records(bindings, self.ROLES), [])

    def test_an_old_model_is_reported(self):
        problems = verify_install.stale_records({"resolved_roles": {"review": {"model": "gpt-6.2-astra"}}}, self.ROLES)
        self.assertEqual(len(problems), 1)
        self.assertIn("gpt-6.2-astra", problems[0])

    def test_every_configured_role_is_checked(self):
        roles = json.loads((Path(__file__).resolve().parents[1] / "config" / "roles.json").read_text())
        for name in ("quick_code", "quick_non_code", "verification", "long_running"):
            with self.subTest(name):
                problems = verify_install.stale_records({"resolved_roles": {name: {"model": "obsolete-1"}}}, roles)
                self.assertEqual(len(problems), 1)

    def test_unknown_role_is_ignored(self):
        self.assertEqual(verify_install.stale_records({"resolved_roles": {"text_generation": {"model": "x"}}}, self.ROLES), [])


if __name__ == "__main__":
    unittest.main()
