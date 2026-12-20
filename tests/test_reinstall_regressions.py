"""Reinstall regressions found by an independent review of the settings carry-forward."""

import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from decimal import Decimal

from adapters import test_bindings
from adapters.bindings import BindingError
from scripts import transactions as tx


class ReinstallRegressions(unittest.TestCase):
    def setUp(self):
        self.fixture = test_bindings.ProviderBindingsTest()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.path = self.fixture.host / "settings.json"
        self.route = {"id": "t3", "provider": "codex", "t3_settings": str(self.path)}
        self.installation = {}

    def plan(self):
        return self.fixture.mutations(self.route, previous=self.installation.get("owned", {}))

    def apply(self, mutations=None):
        changes = tx.differences(
            self.plan() if mutations is None else mutations,
            self.installation.get("owned", {}),
        )
        result = tx.history(
            self.installation, changes, checkout=str(self.fixture.revision), revision="review",
            root=self.fixture.live, routes={self.route["id"]: {"root": str(self.fixture.live)}},
        )
        tx.commit(self.fixture.state, changes, result)
        self.installation = result

    def read(self):
        return json.loads(self.path.read_bytes())

    def write(self, data):
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=4) + "\n", encoding="utf-8")

    def test_carried_theme_survives_two_reinstalls(self):
        self.path.write_text('{"theme":"dark"}\n')
        self.apply()
        self.write({**self.read(), "theme": "light"})
        self.apply()
        self.assertEqual(self.read()["theme"], "light")
        self.apply()
        self.assertEqual(self.read()["theme"], "light")

    def test_t3_rewrite_after_plan_survives(self):
        self.write({"theme": "dark"})
        self.apply()
        planned = self.plan()
        self.write({**self.read(), "theme": "light"})
        try:
            self.apply(planned)
        except (BindingError, tx.Conflict):
            pass
        self.assertEqual(self.read()["theme"], "light")

    def test_default_selection_accepts_live_options_matching_new_binding(self):
        self.route["t3_model_selection"] = {"instanceId": "codex", "model": "m"}
        self.apply()
        live = self.read()
        live["defaultModelSelection"]["options"] = [{"id": "effort", "value": "high"}]
        self.write(live)
        self.route["t3_model_selection"]["options"] = [{"id": "effort", "value": "high"}]
        self.apply()
        self.assertEqual(self.read()["defaultModelSelection"], live["defaultModelSelection"])

    def test_edit_inside_policy_block_survives_or_conflicts(self):
        self.path = self.fixture.host / "CLAUDE.md"
        self.route = {"id": "claude", "provider": "claude", "instruction": str(self.path)}
        self.path.write_text("Personal note.\n")
        self.apply()
        original = self.path.read_text()
        self.assertIn("Shared engineering guidance.", original)
        self.path.write_text(original.replace("Shared engineering guidance.", "My local policy."))
        try:
            self.apply()
        except (BindingError, tx.Conflict):
            pass
        self.assertIn("My local policy.", self.path.read_text())

    def test_retiring_instruction_binding_preserves_accepted_personal_note(self):
        self.path = self.fixture.host / "CLAUDE.md"
        self.route = {"id": "claude", "provider": "claude", "instruction": str(self.path)}
        self.path.write_text("First personal note.\n")
        self.apply()
        with self.path.open("a") as instructions:
            instructions.write("Second personal note.\n")
        (self.fixture.revision / "policy" / "personal-policy.md").write_text("Updated release policy.\n")
        self.apply()
        self.assertIn("Second personal note.", self.path.read_text())
        del self.route["instruction"]
        self.apply()
        self.assertIn("Second personal note.", self.path.read_text())

    def test_carried_provider_preference_preserves_driver(self):
        self.route["t3_provider_bindings"] = {"codex": {"binaryPath": str(self.fixture.host / "codex")}}
        self.apply()
        live = self.read()
        self.assertEqual(live["providerInstances"]["codex"]["driver"], "codex")
        live["providerInstances"]["codex"]["enabled"] = False
        self.write(live)
        self.apply()
        self.assertEqual(self.read()["providerInstances"], live["providerInstances"])

    def test_unmanaged_array_element_keeps_json_type(self):
        self.write({"custom": [True]})
        self.apply()
        self.write({**self.read(), "custom": [1]})
        self.apply()
        self.assertEqual(json.dumps(self.read()["custom"]), "[1]")

    def test_unmanaged_decimal_keeps_exact_json_value(self):
        self.path.write_text('{"n":9007199254740992.0}\n')
        self.apply()
        self.path.write_text(self.path.read_text().replace("9007199254740992.0", "9007199254740993.0"))
        self.apply()
        self.assertEqual(json.loads(self.path.read_bytes(), parse_float=Decimal)["n"], Decimal("9007199254740993.0"))

    def test_unmanaged_emoji_survives_reinstall(self):
        self.route = {"id": "claude", "provider": "claude", "settings": str(self.path),
                      "permission": {"mode": "auto"}}
        self.write({})
        self.apply()
        self.write({**self.read(), "x": "😀"})
        self.apply()
        self.assertEqual(self.read()["x"], "😀")

    @unittest.skipIf(os.name == "nt", "Windows has no POSIX file modes; chmod only sets the read-only flag")
    def test_toml_mode_change_is_kept(self):
        self.path = self.fixture.host / "config.toml"
        self.route = {"id": "codex", "provider": "codex", "settings": str(self.path),
                      "permission": {"workspace": "profile", "reviewer": "user"}}
        self.path.write_text('theme = "dark"\n')
        self.path.chmod(0o644)
        self.apply()
        self.path.chmod(0o600)
        self.apply()
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def codex_settings(self):
        self.path = self.fixture.host / "config.toml"
        self.route = {"id": "codex", "provider": "codex", "settings": str(self.path),
                      "permission": {"workspace": "profile", "reviewer": "user"}}
        self.path.write_text('model = "sol"\n')
        self.apply()
        self.assertTrue(self.path.read_text().startswith("# BEGIN agent-harness codex settings\n"))

    def test_codex_edit_outside_managed_block_survives_two_reinstalls(self):
        self.codex_settings()
        self.path.write_text(self.path.read_text().replace('model = "sol"', 'model = "astra"'))
        self.apply()
        self.apply()
        text = self.path.read_text()
        self.assertIn('model = "astra"', text)
        self.assertEqual(text.count("# BEGIN agent-harness codex settings"), 1)
        del self.route["permission"]
        self.route.pop("settings")
        self.apply()
        self.assertEqual(self.path.read_text(), 'model = "astra"\n')

    def test_codex_edit_inside_managed_block_is_released_and_kept(self):
        self.codex_settings()
        edited = self.path.read_text().replace('"on-request"', '"never"')
        self.path.write_text(edited)
        mutation, = self.plan()
        self.assertTrue(any("codex settings" in note for note in mutation.notes))
        self.apply()
        self.apply()
        self.assertEqual(self.path.read_text(), edited)

    def test_removed_preferences_stay_removed_and_changed_managed_values_are_noted(self):
        preferences = {f"pref_{i}": i for i in range(6)}
        self.write(preferences)
        self.apply()
        self.write({k: v for k, v in self.read().items() if k not in preferences})
        self.apply()
        self.assertFalse(set(preferences) & set(self.read()))
        self.apply()
        self.assertFalse(set(preferences) & set(self.read()))
        self.write({**self.read(), "defaultRuntimeMode": "full", "requireConnectDeviceApproval": False})
        mutation, = self.plan()
        for key in ("defaultRuntimeMode", "requireConnectDeviceApproval"):
            self.assertTrue(any(key in note for note in mutation.notes), key)
        self.apply()
        self.assertEqual((self.read()["defaultRuntimeMode"], self.read()["requireConnectDeviceApproval"]),
                         ("full", False))

class InstallWarnings(unittest.TestCase):
    def test_uncommitted_policy_edit_is_reported_in_the_plan(self):
        scripts = str(Path(__file__).resolve().parents[1] / "scripts")
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        import harness
        with tempfile.TemporaryDirectory() as directory:
            repo, state = Path(directory).resolve() / "repo", Path(directory).resolve() / "state"
            (repo / "policy").mkdir(parents=True)
            (repo / "policy" / "personal-policy.md").write_text("one\n")
            for command in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
                subprocess.run(["git", "-C", str(repo), *command], check=True)
            (repo / "policy" / "personal-policy.md").write_text("two\n")
            state.mkdir()
            (state / "bindings.json").write_text('{"routes": [{"id": "r", "provider": "claude"}]}')
            output = io.StringIO()
            with patch("harness.extract_revision", return_value=repo), patch("adapters.bindings.plan", return_value=[]), \
                    patch("harness.ROOT", repo), contextlib.redirect_stdout(output):
                harness.main(["--state-dir", str(state), "install", "--checkout", str(repo)])
        self.assertIn("uncommitted changes", json.loads(output.getvalue())["notes"][0])


class RunningCheckout(unittest.TestCase):
    def setUp(self):
        scripts = str(Path(__file__).resolve().parents[1] / "scripts")
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        import harness
        self.harness = harness

    def make_repo(self, path, text):
        path.mkdir()
        (path / "policy").mkdir()
        (path / "policy" / "personal-policy.md").write_text(text)
        for command in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", text]):
            subprocess.run(["git", "-C", str(path), *command], check=True)

    def preview(self, state, root, *extra, recorded=None):
        if recorded:
            (state / "installation.json").write_text(json.dumps({"checkout": str(recorded)}))
        output = io.StringIO()
        with patch("harness.extract_revision", side_effect=lambda c, r, t: c), patch("adapters.bindings.plan", return_value=[]), \
                patch("harness.ROOT", root), contextlib.redirect_stdout(output):
            self.harness.main(["--state-dir", str(state), "install", *extra])
        return json.loads(output.getvalue())["revision"]

    def refused(self, state, root, *extra, recorded=None):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            try:
                self.preview(state, root, *extra, recorded=recorded)
            except json.JSONDecodeError:
                pass
        return errors.getvalue()

    def test_installs_running_checkout_not_the_recorded_one(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            old, new, state = base / "old", base / "new", base / "state"
            self.make_repo(old, "old")
            self.make_repo(new, "new")
            state.mkdir()
            (state / "bindings.json").write_text('{"routes": [{"id": "r", "provider": "claude"}]}')
            revision = self.preview(state, new, recorded=old)
            self.assertEqual(revision, self.harness.head_commit(new))
            self.assertNotEqual(revision, self.harness.head_commit(old))

    def test_refuses_a_different_checkout_and_a_release_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            old, new, release, state = base / "old", base / "new", base / "release", base / "state"
            self.make_repo(old, "old")
            self.make_repo(new, "new")
            release.mkdir()
            state.mkdir()
            (state / "bindings.json").write_text('{"routes": [{"id": "r", "provider": "claude"}]}')
            mismatch = self.refused(state, new, "--checkout", str(old))
            self.assertIn(f"Rerun the same command as python3 {shlex.quote(str(old / 'scripts' / 'harness.py'))}, without --checkout", mismatch)
            message = self.refused(state, release, recorded=old)
            self.assertIn(str(release / "scripts" / "harness.py"), message)
            self.assertIn("release copy", message)
            self.assertIn(f"Rerun the same command as python3 {shlex.quote(str(old / 'scripts' / 'harness.py'))}, without --checkout", message)


class ApplyReporting(unittest.TestCase):
    def run_apply(self, commit):
        scripts = str(Path(__file__).resolve().parents[1] / "scripts")
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        import harness
        with tempfile.TemporaryDirectory() as directory:
            repo, state, staged = (Path(directory) / name for name in ("repo", "state", "staged"))
            repo.mkdir()
            (repo / "a.txt").write_text("one\n")
            for command in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
                subprocess.run(["git", "-C", str(repo), *command], check=True)
            staged.mkdir()
            state.mkdir()
            (state / "bindings.json").write_text('{"routes": [{"id": "r", "provider": "claude"}]}')
            output = io.StringIO()
            code = None
            with patch("harness.extract_revision", return_value=staged), patch("adapters.bindings.plan", return_value=[]), \
                    patch("harness.commit", side_effect=commit), patch("harness.prune_releases"), patch("harness.ROOT", repo.resolve()), \
                    contextlib.redirect_stdout(output):
                code = harness.main(["--state-dir", str(state), "install", "--checkout", str(repo), "--apply"])
        decoder, text, objects = json.JSONDecoder(), output.getvalue(), []
        while text.strip():
            start = text.index("{") if "{" in text else None
            if start is None:
                break
            value, end = decoder.raw_decode(text, start)
            objects.append(value)
            text = text[end:]
        return objects, code

    def test_a_failed_commit_never_reports_applied(self):
        def fail(*args, **kwargs):
            raise OSError("disk full")

        objects, code = self.run_apply(fail)
        self.assertEqual(code, 1)
        self.assertTrue(objects[0]["apply_requested"])
        self.assertFalse(any(item.get("applied") for item in objects))

    def test_applied_is_reported_after_commit_succeeds(self):
        objects, code = self.run_apply(lambda *args, **kwargs: None)
        self.assertEqual(code, 0)
        self.assertTrue(objects[-1]["applied"])


if __name__ == "__main__":
    unittest.main()
