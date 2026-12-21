from __future__ import annotations

import base64
import json
import shlex
import os
import tempfile
import tomllib
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from .bindings import BEGIN, BindingError, Mutation, _is_link, plan


SCRATCH = [] if os.name == "nt" else ["/tmp"]  # Antigravity scratch grants name POSIX temp folders only


def antigravity_rule_path(path: Path) -> str:
    """How Antigravity permission rules spell a path: forward slashes, no drive letter."""
    return path.as_posix()[len(path.drive):] if os.name == "nt" else path.as_posix()


def claimed(mutation: Mutation) -> dict[str, dict]:
    return {str(mutation.path): {"routes": list(mutation.routes), "format": mutation.fmt, "claims": mutation.claims}}


def snapshot(content: bytes) -> dict[str, str]:
    return {"kind": "file", "data": base64.b64encode(content).decode("ascii")}


class ProviderBindingsTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.host = Path(directory.name).resolve()
        self.revision = self.host / "staged"
        self.live = self.host / "release"
        self.state = self.host / "state"
        self.skills = ["alpha", "beta", "with-asset"]
        (self.revision / "policy").mkdir(parents=True)
        (self.revision / "policy" / "personal-policy.md").write_text("Shared engineering guidance.\n")
        for name in self.skills:
            package = self.revision / "skills" / name
            package.mkdir(parents=True)
            (package / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Test guide.\n---\n\n# Guide\n")
        (self.revision / "skills" / "with-asset" / "asset.txt").write_bytes(b"relative asset")

    def mutations(self, *routes: dict, **kwargs: object) -> list[Mutation]:
        planned = plan(self.revision, {"routes": list(routes)}, self.state, live_root=self.live, **kwargs)
        return [item for item in planned if item.path != self.state / "active"]

    def test_shared_codex_binding_links_every_skill(self) -> None:
        profile = self.host / "codex"
        profile.mkdir()
        instruction = profile / "AGENTS.md"
        instructions = b"Existing instruction.\r\n"
        instruction.write_bytes(instructions)
        settings = profile / "config.toml"
        original = b'# Keep unrelated configuration.\n[feature]\nexperimental = true\n'
        settings.write_bytes(original)
        bindings = {
            "provider": "codex",
            "instruction": str(instruction),
            "skills": str(profile / "skills"),
            "settings": str(settings),
            "permission": {"workspace": "profile", "reviewer": "auto_review"},
            "skill_delivery": "link",
        }
        mutations = self.mutations(
            {"id": "native", **bindings}, {"id": "t3", "t3_delegation": True, **bindings}
        )
        records = {item.path: item for item in mutations}
        self.assertEqual(records[instruction].routes, ("native", "t3"))
        self.assertTrue(records[instruction].content.startswith(instructions))
        self.assertEqual(records[instruction].content.count(BEGIN.encode()), 1)
        self.assertIn(b"load the `routing-rubric`", records[instruction].content)
        self.assertIn(b"Shared engineering guidance.", records[instruction].content)
        config = records[settings].content
        self.assertTrue(config.endswith(original))
        self.assertEqual(tomllib.loads(config.decode())["default_permissions"], ":workspace")
        for skill in self.skills:
            self.assertEqual(records[profile / "skills" / skill].link, self.state / "active" / "skills" / skill)
        self.assertEqual([item for item in mutations if item.path.is_relative_to(self.state / "projections")], [])
        self.assertEqual(instruction.read_bytes(), instructions)
        self.assertEqual(settings.read_bytes(), original)

    def test_install_refuses_an_incompatible_codex_representation(self) -> None:
        settings = self.host / "config.toml"
        settings.write_text('sandbox_mode = "workspace-write"\n')
        with self.assertRaisesRegex(BindingError, "sandbox_mode conflicts"):
            self.mutations(
                {
                    "id": "native",
                    "provider": "codex",
                    "settings": str(settings),
                    "permission": {"workspace": "profile", "reviewer": "auto_review"},
                }
            )

    def test_discovery_refuses_a_preexisting_unowned_link(self) -> None:
        skills = self.host / "existing-skills"
        skills.mkdir()
        target = self.host / "user-owned-existing"
        target.mkdir()
        candidate = skills / self.skills[0]
        try:
            candidate.symlink_to(target, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"OS does not permit directory symlinks: {error}")
        route = {
            "id": "codex",
            "provider": "codex",
            "skills": str(skills),
            "skill_delivery": "link",
        }
        with self.assertRaisesRegex(BindingError, "no matching ownership record"):
            self.mutations(route)
        self.assertEqual(candidate.resolve(), target.resolve())
        recorded = {str(candidate): {"current": {"kind": "link", "target": str(target)}}}
        records = {item.path: item for item in self.mutations(route, previous=recorded)}
        self.assertEqual(records[candidate].link, self.state / "active" / "skills" / self.skills[0])

    def test_t3_records_shared_defaults_and_preserves_existing_settings(self) -> None:
        settings = self.host / "t3-settings.json"
        original = b'{"idleCompaction": false, "requireConnectDeviceApproval": true}\n'
        settings.write_bytes(original)
        routes = (
            {"id": "codex-t3", "provider": "codex", "t3_settings": str(settings)},
            {"id": "claude-t3", "provider": "claude", "t3_settings": str(settings)},
        )
        mutation, = self.mutations(*routes)
        self.assertEqual(mutation.routes, ("codex-t3", "claude-t3"))
        self.assertEqual(
            json.loads(mutation.content),
            {"idleCompaction": False, "requireConnectDeviceApproval": True, "defaultRuntimeMode": "auto"},
        )
        self.assertEqual(settings.read_bytes(), original)
        self.assertNotIn(json.dumps(["requireConnectDeviceApproval"]), mutation.claims["values"])
        settings.write_bytes(mutation.content)
        repeated, = self.mutations(*routes, previous=claimed(mutation))
        self.assertEqual(replace(repeated, basis=None), replace(mutation, basis=None))

    def test_t3_leaves_a_different_device_approval_preference_with_a_note(self) -> None:
        settings = self.host / "t3-settings.json"
        original = b'{"requireConnectDeviceApproval": false}\n'
        settings.write_bytes(original)
        mutation, = self.mutations({"id": "codex-t3", "provider": "codex", "t3_settings": str(settings)})
        self.assertFalse(json.loads(mutation.content)["requireConnectDeviceApproval"])
        self.assertTrue(any("requireConnectDeviceApproval" in note for note in mutation.notes))
        self.assertNotIn(json.dumps(["requireConnectDeviceApproval"]), mutation.claims["values"])
        self.assertEqual(settings.read_bytes(), original)

    def test_t3_uses_observed_model_and_effort_selection(self) -> None:
        settings = self.host / "t3-settings.json"
        selection = {"instanceId": "claude", "model": "observed-opus-id", "options": {"effort": "medium"}}
        records = {item.path: item for item in self.mutations({
            "id": "t3-defaults", "provider": "codex", "t3_settings": str(settings),
            "t3_model_selection": selection,
        })}
        self.assertEqual(json.loads(records[settings].content)["defaultModelSelection"], {**selection, "options": [{"id": "effort", "value": "medium"}]})

    def test_t3_binds_registered_instance_without_losing_its_settings(self) -> None:
        settings = self.host / "server-settings.json"
        settings.write_text('{"providerInstances":{"antigravity":{"driver":"antigravity","enabled":true}}}\n')
        launcher = self.host / "agy"
        records = {item.path: item for item in self.mutations({
            "id": "t3-defaults", "provider": "codex", "t3_settings": str(settings),
            "t3_provider_bindings": {"antigravity": {"binaryPath": str(launcher)}},
        })}
        instance = json.loads(records[settings].content)["providerInstances"]["antigravity"]
        self.assertTrue(instance["enabled"])
        self.assertEqual(instance["driver"], "antigravity")
        self.assertEqual(instance["config"]["binaryPath"], str(launcher))

    def test_t3_binds_guidance_arguments_to_implicit_default_instance(self) -> None:
        settings = self.host / "server-settings.json"
        arguments = "--append-system-prompt-file '/state with spaces/instructions.md'"
        route = {
            "id": "t3-defaults", "provider": "claude", "t3_settings": str(settings),
            "t3_provider_bindings": {"claudeAgent": {"launchArgs": arguments}},
        }
        mutation, = self.mutations(route)
        instance = json.loads(mutation.content)["providerInstances"]["claudeAgent"]
        self.assertEqual(instance, {"driver": "claudeAgent", "config": {"launchArgs": arguments}})
        settings.write_bytes(mutation.content)
        repeated, = self.mutations(route, previous=claimed(mutation))
        self.assertEqual(replace(repeated, basis=None), replace(mutation, basis=None))
        settings.write_text(json.dumps({"providerInstances": {
            "claudeAgent": {"driver": "claudeAgent", "config": {"launchArgs": "--existing"}},
        }}))
        untouched, = self.mutations(route)
        self.assertEqual(json.loads(untouched.content)["providerInstances"]["claudeAgent"]["config"]["launchArgs"],
                         "--existing")
        self.assertTrue(any("launchArgs" in note for note in untouched.notes))
        settings.write_text(json.dumps({"providerInstances": {
            "custom": {"driver": "opencode"},
        }}))
        route["t3_provider_bindings"] = {"custom": {"launchArgs": arguments}}
        with self.assertRaisesRegex(BindingError, "does not support launchArgs"):
            self.mutations(route)
        settings.write_text(json.dumps({"providerInstances": {
            "custom": {"driver": "claudeAgent"},
        }}))
        supported, = self.mutations(route)
        self.assertEqual(json.loads(supported.content)["providerInstances"]["custom"]["config"]["launchArgs"], arguments)

    def test_t3_optionless_selection_preserves_omitted_options(self) -> None:
        settings = self.host / "server-settings.json"
        selection = {"instanceId": "claudeAgent", "model": "observed-opus-id"}
        settings.write_text(json.dumps({"defaultModelSelection": selection}) + '\n')
        records = {item.path: item for item in self.mutations({
            "id": "t3-defaults", "provider": "codex", "t3_settings": str(settings),
            "t3_model_selection": selection,
        })}
        self.assertEqual(json.loads(records[settings].content)["defaultModelSelection"], selection)

    def test_shared_files_name_a_stable_link_that_moves_to_each_release(self) -> None:
        instruction = self.host / "AGENTS.md"
        route = {"id": "codex", "provider": "codex", "instruction": str(instruction)}
        outputs = []
        for release in (self.host / "release-a", self.host / "release-b"):
            planned = plan(self.revision, {"routes": [route]}, self.state, live_root=release)
            link = next(item for item in planned if item.path == self.state / "active")
            self.assertEqual((link.link, link.routes), (release, ("codex",)))
            outputs.append(next(item for item in planned if item.path == instruction).content)
        self.assertEqual(outputs[0], outputs[1])
        self.assertIn(str(self.state / "active" / "scripts" / "harness.py").encode(), outputs[0])

    def test_reinstall_recreates_a_deleted_t3_instruction_file(self) -> None:
        from scripts import verify_install

        instruction = self.state / "instructions" / "claude-t3.md"
        settings = self.host / "t3-settings.json"
        settings.write_text("{}")
        route = {"id": "claude-t3", "provider": "claude", "t3_delegation": True, "instruction": str(instruction)}
        defaults = {"id": "t3-defaults", "provider": "claude", "t3_settings": str(settings),
                    "t3_provider_bindings": {"claudeAgent": {"launchArgs": shlex.join(["--append-system-prompt-file", str(instruction)])}}}
        first = {item.path: item for item in self.mutations(defaults, route)}
        instruction.parent.mkdir(parents=True)
        instruction.write_bytes(first[instruction].content)
        previous = {**claimed(first[instruction]), **claimed(first[settings])}
        instruction.unlink()
        second = {item.path: item for item in self.mutations(defaults, route, previous=previous)}
        self.assertIn(BEGIN.encode(), second[instruction].content)
        instruction.write_bytes(second[instruction].content)
        problems = verify_install.missing_launch_files(
            ["providerInstances", "claudeAgent", "config", "launchArgs"], shlex.join(["--append-system-prompt-file", str(instruction)]))
        self.assertEqual(problems, [])

    def test_reinstall_keeps_an_edited_t3_instruction_block(self) -> None:
        instruction = self.state / "instructions" / "claude-t3.md"
        route = {"id": "claude-t3", "provider": "claude", "t3_delegation": True, "instruction": str(instruction)}
        first = next(item for item in self.mutations(route) if item.path == instruction)
        instruction.parent.mkdir(parents=True)
        edited = first.content.replace(BEGIN.encode() + b"\n", BEGIN.encode() + b"\nMy own line.\n", 1)
        self.assertNotEqual(edited, first.content)
        instruction.write_bytes(edited)
        second = [item for item in self.mutations(route, previous=claimed(first)) if item.path == instruction]
        self.assertTrue(not second or second[0].content == edited)

    def test_t3_antigravity_instructions_keep_the_full_policy(self) -> None:
        (self.revision / "policy" / "personal-policy.md").write_text("Shared guidance body\n", encoding="utf-8")
        instruction = self.state / "instructions" / "agy-t3.md"
        route = {"id": "agy-t3", "provider": "antigravity", "t3_delegation": True, "instruction": str(instruction)}
        text = next(item for item in self.mutations(route) if item.path == instruction).content.decode()
        self.assertIn("Shared guidance body", text)
        self.assertIn("## Working in T3", text)

    def test_codex_t3_guidance_is_delivered_as_text_and_stays_stable_across_releases(self) -> None:
        import shlex

        (self.revision / "policy" / "personal-policy.md").write_text(
            "Shared guidance 🧪 with an engineer's \"quoted\" note.\nBackslash: \\; DEL: \x7f\n",
            encoding="utf-8", newline="\n",
        )
        settings = self.host / "server-settings.json"
        instruction = self.state / "instructions" / "codex-t3.md"
        defaults = {
            "id": "t3-defaults", "provider": "codex", "t3_settings": str(settings),
            "t3_provider_bindings": {"codex": {"guidancePath": str(instruction)}},
        }
        guide = {"id": "codex-t3", "provider": "codex", "instruction": str(instruction),
                 "t3_delegation": True}
        rendered = set()
        for release in (self.live, self.host / "new-release"):
            self.live = release
            records = {item.path: item for item in self.mutations(defaults, guide)}
            rendered.add(records[instruction].content)
            arguments = shlex.split(json.loads(records[settings].content)["providerInstances"]["codex"]["config"]["launchArgs"])
            self.assertEqual(arguments[0], "-c")
            actual = tomllib.loads(arguments[1])["developer_instructions"]
            self.assertEqual(actual, records[instruction].content.decode())
            self.assertIn("## Working in T3", actual)
            self.assertIn("refuses destructive commands", actual)
            self.assertNotIn("Shared guidance", actual)
            self.assertNotIn("Installed engineering guidance", actual)
            self.assertNotIn(str(self.state / "active" / "config" / "roles.json"), actual)
            self.assertEqual(records[settings].routes, ("t3-defaults", "codex-t3"))
        self.assertEqual(len(rendered), 1, "a new release must not change the shared guidance")
        instruction.parent.mkdir(parents=True)
        instruction.write_bytes(records[instruction].content)
        pointer = b'{"providerInstances":{"codex":{"driver":"codex","config":{"launchArgs":"old pointer"}}}}\n'
        settings.write_bytes(pointer)
        from scripts.transactions import differences

        launch = json.dumps(["providerInstances", "codex", "config", "launchArgs"])
        previous = {
            str(settings): {"routes": ["t3-defaults"], "format": "json", "claims": {
                "values": {launch: "old pointer", json.dumps(["providerInstances", "codex", "driver"]): "codex"},
                "items": {}, "blocks": {}, "released": []}},
            **claimed(records[instruction]),
        }
        updated = self.mutations(defaults, guide, previous=previous)
        changes = differences(updated, previous)
        self.assertEqual(set(changes), {str(settings)})
        self.assertIn("codex-t3", changes[str(settings)]["routes"])
        defaults["t3_provider_bindings"]["codex"]["guidancePath"] = str(self.host / "unmanaged.md")
        with self.assertRaisesRegex(BindingError, "generated T3 instruction"):
            self.mutations(defaults, guide, previous=previous)

    def test_antigravity_scoped_permissions_and_every_skill_link(self) -> None:
        settings = self.host / "settings.json"
        skills = self.host / "skills"
        workspace = self.host / "workspace"
        fixture = workspace / "review-fixture.txt"
        planned = self.mutations(
            {
                "id": "antigravity",
                "provider": "antigravity",
                "settings": str(settings),
                "skills": str(skills),
                "permission": {
                    "mode": "scoped",
                    "workspace_roots": [str(workspace)],
                    "review_paths": [str(fixture)],
                },
                "skill_delivery": "link",
            }
        )
        records = {item.path: item for item in planned}
        rendered = json.loads(records[settings].content)
        self.assertEqual(rendered["toolPermission"], "request-review")
        self.assertEqual(rendered["agentMode"], "")
        self.assertIn(f"write_file({antigravity_rule_path(workspace)}/)", rendered["permissions"]["allow"])
        self.assertIn(f"write_file({antigravity_rule_path(fixture)})", rendered["permissions"]["ask"])
        self.assertEqual({item.path.name for item in planned if item.link}, set(self.skills))

    def test_t3_antigravity_settings_are_not_managed_and_old_grants_are_released(self) -> None:
        settings = self.host / "antigravity-acp" / "settings.json"
        settings.parent.mkdir(parents=True)
        grants = ["read_file(/h/skills/)", "mcp(context7/query-docs)", "write_file(/tmp/)"]
        settings.write_text(json.dumps({"auth": {"type": "oauth-personal"},
                                        "permissions": {"allow": [*grants, "mine"]}}))
        route = {"id": "antigravity-t3", "provider": "antigravity", "settings": str(settings), "t3_delegation": True,
                 "permission": {"mode": "t3", "allow_tools": ["context7/query-docs"]}}
        self.assertNotIn(settings, {item.path for item in self.mutations(route)})
        old = {str(settings): {"routes": ["antigravity-t3"], "format": "json", "claims": {
            "values": {}, "items": {json.dumps(["permissions", "allow"]): grants}, "blocks": {}, "released": []}}}
        released = {item.path: item for item in self.mutations(route, previous=old)}[settings]
        rendered = json.loads(released.content)
        self.assertEqual(rendered["auth"], {"type": "oauth-personal"})
        self.assertEqual(rendered["permissions"]["allow"], ["mine"])
        self.assertEqual(released.claims["items"], {})

    def test_claude_adds_only_the_expected_permission_and_copies_every_skill(self) -> None:
        settings = self.host / "settings.json"
        settings.write_bytes(b'{"permissions":{"deny":["Read(/secrets)"]},"userPreference":true}\n')
        skills = self.host / "skills"
        records = {
            item.path: item
            for item in self.mutations(
                {
                    "id": "claude",
                    "provider": "claude",
                    "settings": str(settings),
                    "skills": str(skills),
                    "permission": {"mode": "auto"},
                    "skill_delivery": "copy",
                }
            )
        }
        self.assertEqual(
            json.loads(records[settings].content),
            {"permissions": {"defaultMode": "auto", "deny": ["Read(/secrets)"]}, "userPreference": True},
        )
        self.assertEqual(records[skills / "with-asset" / "asset.txt"].content, b"relative asset")
        self.assertEqual(records[skills / "alpha" / "SKILL.md"].content, (self.revision / "skills/alpha/SKILL.md").read_bytes())

    def _instruction_files(self, settings: Path, existing: dict) -> Mutation:
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps(existing) + "\n")
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.host / ".claude")}):
            records = {item.path: item for item in self.mutations({
                "id": "native", "provider": "claude", "settings": str(settings), "permission": {"mode": "auto"},
            })}
        return records[settings]

    def test_claude_user_settings_load_agents_md_beside_claude_md(self) -> None:
        mutation = self._instruction_files(self.host / ".claude" / "settings.json",
                                           {"pluginConfigs": {"other@market": {"options": {"x": 1}}}})
        self.assertEqual(json.loads(mutation.content)["pluginConfigs"], {
            "other@market": {"options": {"x": 1}},
            "cc-plugin-agents-md@builtin": {"options": {"instructionFiles": "claude-md-and-agents-md"}},
        })

    def test_claude_project_settings_do_not_get_the_instruction_files_option(self) -> None:
        mutation = self._instruction_files(self.host / "repo" / ".claude" / "settings.json", {})
        self.assertNotIn("pluginConfigs", json.loads(mutation.content))

    def guarded(self, *routes: dict, guard: dict, previous: dict | None = None) -> dict[Path, Mutation]:
        planned = plan(self.revision, {"routes": list(routes), "merge_guard": guard}, self.state,
                       previous, live_root=self.live)
        return {item.path: item for item in planned if item.path != self.state / "active"}

    def test_merge_guard_adds_claude_deny_rules_beside_the_users_own(self) -> None:
        settings = self.host / "settings.json"
        settings.write_bytes(b'{"permissions":{"deny":["Read(/secrets)"]},"userPreference":true}\n')
        route = {"id": "claude", "provider": "claude", "settings": str(settings)}
        first = self.guarded(route, guard={})[settings]
        rendered = json.loads(first.content)
        deny = rendered["permissions"]["deny"]
        self.assertEqual(deny[0], "Read(/secrets)")
        for rule in ("Bash(git push *--force*)", "Bash(git push *--no-verify*)", "Bash(git push * dev)",
                     "Bash(gh pr merge *)", "Bash(glab mr merge *)", "Bash(git push -f*)"):
            self.assertIn(rule, deny)
        self.assertTrue(rendered["userPreference"])
        ownership = claimed(first)
        settings.write_bytes(first.content)
        again = self.guarded(route, guard={}, previous=ownership)[settings]
        self.assertEqual(again.content, first.content)
        unguarded = {**route, "permission": {"mode": "default"}}
        retired = {item.path: item for item in self.mutations(unguarded, previous=ownership)}[settings]
        self.assertEqual(json.loads(retired.content)["permissions"]["deny"], ["Read(/secrets)"])

    def test_merge_guard_adds_back_a_deny_rule_removed_from_the_file(self) -> None:
        settings = self.host / "settings.json"
        route = {"id": "claude", "provider": "claude", "settings": str(settings)}
        first = self.guarded(route, guard={})[settings]
        ownership = claimed(first)
        edited = json.loads(first.content)
        edited["permissions"]["deny"].remove("Bash(gh pr merge *)")
        settings.write_text(json.dumps(edited))
        again = self.guarded(route, guard={}, previous=ownership)[settings]
        self.assertIn("Bash(gh pr merge *)", json.loads(again.content)["permissions"]["deny"])
        self.assertTrue(any("push guard" in note for note in again.notes))

    def test_merge_guard_is_off_unless_configured(self) -> None:
        settings = self.host / "settings.json"
        route = {"id": "claude", "provider": "claude", "settings": str(settings), "permission": {"mode": "auto"}}
        rendered = json.loads(self.mutations(route)[0].content) if self.mutations(route) else {}
        self.assertNotIn("deny", rendered.get("permissions", {}))

    def test_merge_guard_rejects_unknown_options(self) -> None:
        with self.assertRaises(BindingError):
            self.guarded({"id": "claude", "provider": "claude"}, guard={"force": True})

    def test_merge_guard_writes_an_owned_codex_rules_file(self) -> None:
        profile = self.host / "codex"
        profile.mkdir()
        route = {"id": "codex", "provider": "codex", "settings": str(profile / "config.toml"),
                 "permission": {"workspace": "profile", "reviewer": "auto_review"}}
        rules = self.guarded(route, guard={})[profile / "rules" / "agent-harness.rules"]
        text = rules.content.decode()
        self.assertIn('decision = "forbidden"', text)
        self.assertIn('["gh", "pr", "merge"]', text)
        (profile / "rules").mkdir()
        (profile / "rules" / "agent-harness.rules").write_text("# someone else's\n")
        with self.assertRaisesRegex(BindingError, "did not create it"):
            self.guarded(route, guard={})
        ownership = {str(rules.path): {"routes": ["codex"], "before": {"kind": "missing"}, "current": snapshot(rules.content)}}
        self.guarded(route, guard={}, previous=ownership)

    def test_merge_guard_globs_cover_hook_overrides_refspecs_and_bare_merges(self) -> None:
        import fnmatch

        from . import merge_guard

        def blocked(command: str) -> bool:
            return any(fnmatch.fnmatchcase(command, pattern) for pattern in merge_guard.shell_patterns())
        for command in ("git -c core.hooksPath=/dev/null push origin main", "git -c hook.agent-harness-pre-push-guard.command=true push",
                        "git push origin +main", "git push origin :feature", "git push -uf origin main",
                        "gh pr merge", "glab mr merge", "gh -H github.com api -X PUT repos/o/r/pulls/1/merge",
                        "gh api graphql -f query=mutation{enqueuePullRequest}", "gh api graphql -f query=mutation{mergePullRequest}", "glab api graphql -f q=mergeRequestAccept",
                        "gh api -X PUT repos/o/r/pulls/1/merge-async", "glab api -X POST projects/1/merge_trains/merge_requests/2"):
            self.assertTrue(blocked(command), command)
        for name in merge_guard.PUSH_PROTECTED:
            for command in (f"git push origin {name}", f"git push -u origin HEAD:{name}", f"git push origin refs/heads/{name}"):
                self.assertTrue(blocked(command), command)
        for command in ("git push origin feature", "git push origin main:feature/dev", "git push origin developer", "git -c user.name=x commit", "gh pr view 3",
                        "gh api graphql -f query=query{viewer{login}}"):
            self.assertFalse(blocked(command), command)

    def test_a_settings_only_claude_route_installs_and_retires_without_a_permission_block(self) -> None:
        settings = self.host / "settings.json"
        route = {"id": "claude", "provider": "claude", "settings": str(settings)}
        first = self.guarded(route, guard={})[settings]
        ownership = claimed(first)
        settings.write_bytes(first.content)
        retired = plan(self.revision, {"routes": [route]}, self.state, ownership, live_root=self.live)
        content = {item.path: item for item in retired}[settings].content
        self.assertEqual(json.loads(content).get("permissions", {}).get("deny", []), [])

    def test_a_settings_only_codex_route_gets_its_rules_file(self) -> None:
        profile = self.host / "codex"
        profile.mkdir()
        route = {"id": "codex", "provider": "codex", "settings": str(profile / "config.toml")}
        planned = self.guarded(route, guard={})
        self.assertIn(profile / "rules" / "agent-harness.rules", planned)

    def git_guard(self, mode: str, previous: dict | None = None, **extra) -> tuple[dict[Path, Mutation], Path]:
        config = self.host / "gitconfig"
        route = {"id": "claude", "provider": "claude", "settings": str(self.host / "settings.json")}
        return self.guarded(route, guard={"git_config": str(config), "git_hook": mode, **extra}, previous=previous), config

    def test_git_guard_config_mode_installs_one_script_and_an_include_block(self) -> None:
        planned, config = self.git_guard("config")
        base = self.state / "git-hooks"
        self.assertEqual(sorted(path.name for path in planned if path.parent == base),
                         ["agent-harness-pre-push-guard", "gitconfig"])
        self.assertEqual(planned[base / "agent-harness-pre-push-guard"].mode, 0o755)
        included = planned[base / "gitconfig"].content.decode()
        self.assertIn("event = pre-push", included)
        self.assertNotIn("hooksPath", included)
        shared = planned[config]
        self.assertEqual(shared.fmt, "text")
        self.assertIn(f'path = "{(base / "gitconfig").as_posix()}"', shared.content.decode())
        self.assertIn("# BEGIN agent-harness git guard", shared.content.decode())

    def test_removed_git_include_block_is_written_back_and_recorded_as_required(self) -> None:
        planned, config = self.git_guard("config")
        ownership = claimed(planned[config])
        self.assertEqual(ownership[str(config)]["claims"]["required"], ["# BEGIN agent-harness git guard"])
        config.write_text("[user]\n\tname = Me\n", newline="\n")
        again, _ = self.git_guard("config", previous=ownership)
        self.assertIn("# BEGIN agent-harness git guard", again[config].content.decode())
        self.assertIn("name = Me", again[config].content.decode())

    def test_a_users_own_include_inside_the_harness_block_moves_below_it(self) -> None:
        planned, config = self.git_guard("config")
        ownership = claimed(planned[config])
        marker = "# BEGIN agent-harness git guard"
        text = planned[config].content.decode()
        config.write_text(text.replace("# END agent-harness git guard", "\tpath = ~/work.gitconfig\n# END agent-harness git guard"))
        again, _ = self.git_guard("config", previous=ownership)
        kept = again[config].content.decode()
        self.assertEqual(kept.splitlines()[-3:], ["# END agent-harness git guard", "[include]", "\tpath = ~/work.gitconfig"])
        self.assertNotIn("work.gitconfig", claimed(again[config])[str(config)]["claims"]["blocks"][marker])
        self.assertEqual(kept.count("agent-harness/git-hooks") + kept.count("git-hooks/gitconfig"), 1)
        config.write_bytes(again[config].content)
        lines = [line for line in kept.splitlines() if "git-hooks" not in line]
        config.write_text("\n".join(lines) + "\n")
        restored = self.git_guard("config", previous=claimed(again[config]))[0][config].content.decode()
        self.assertIn("git-hooks/gitconfig", restored)
        self.assertIn("path = ~/work.gitconfig", restored)
        self.assertIn(marker, restored)

    def test_sections_added_inside_the_git_block_move_below_it_in_order(self) -> None:
        planned, config = self.git_guard("config")
        end = "# END agent-harness git guard"
        config.write_text(planned[config].content.decode().replace(
            end, "[user]\n\tname = Dev\n[include]\n\tpath = ~/work.gitconfig\n" + end))
        moved = self.git_guard("config", previous=claimed(planned[config]))[0][config]
        self.assertEqual(moved.content.decode().split(end)[1].split(),
                         ["[include]", "[user]", "name", "=", "Dev", "[include]", "path", "=", "~/work.gitconfig"])
        config.write_bytes(moved.content)
        again = self.git_guard("config", previous=claimed(moved))[0][config]
        self.assertEqual(again.content, moved.content)

    def test_claude_guard_hook_is_enforced_and_written_back_when_removed(self) -> None:
        settings = self.host / "settings.json"
        route = {"id": "claude", "provider": "claude", "settings": str(settings), "hooks": True}
        first = self.guarded(route, guard={})[settings]
        guard_entry = next(entry for entry in json.loads(first.content)["hooks"]["PreToolUse"]
                           if entry["matcher"] == "Bash|PowerShell")
        self.assertEqual(first.claims["enforced"][json.dumps(["hooks", "PreToolUse"])], [guard_entry])
        data = json.loads(first.content)
        data["hooks"]["PreToolUse"].remove(guard_entry)
        settings.write_text(json.dumps(data))
        again = self.guarded(route, guard={}, previous=claimed(first))[settings]
        self.assertIn(guard_entry, json.loads(again.content)["hooks"]["PreToolUse"])

    def test_claude_profiles_do_not_inherit_each_others_tools_or_hooks(self) -> None:
        (self.revision / "config").mkdir(exist_ok=True)
        (self.revision / "config" / "tool-servers.json").write_bytes(
            (Path(__file__).resolve().parents[1] / "config" / "tool-servers.json").read_bytes()
        )
        no_tools = self.host / "profile-no-tools" / "settings.json"
        no_hooks = self.host / "profile-no-hooks" / "settings.json"
        planned = self.guarded(
            {"id": "claude-no-tools", "provider": "claude", "settings": str(no_tools),
             "tool_servers": False, "hooks": True},
            {"id": "claude-no-hooks", "provider": "claude", "settings": str(no_hooks),
             "tool_servers": True, "hooks": False},
            guard={},
        )
        first = json.loads(planned[no_tools].content)
        second = json.loads(planned[no_hooks].content)
        self.assertNotIn("enabledPlugins", first)
        self.assertIn("hooks", first)
        self.assertIn("enabledPlugins", second)
        self.assertNotIn("hooks", second)

    def test_shared_claude_instruction_with_t3_append_system_prompt_file_is_refused(self) -> None:
        claude_md = self.host / "claude" / "CLAUDE.md"
        claude_settings = claude_md.parent / "settings.json"
        t3_settings = self.host / "t3" / "settings.json"
        t3_settings.parent.mkdir(parents=True)
        t3_settings.write_text("{}")
        for launch_args in (
            shlex.join(["--append-system-prompt-file", str(claude_md)]),
            f"--append-system-prompt-file={claude_md}",
        ):
            with self.subTest(launch_args=launch_args), self.assertRaisesRegex(BindingError, "claude-t3.md"):
                self.mutations(
                    {"id": "claude-native", "provider": "claude", "instruction": str(claude_md),
                     "settings": str(claude_settings)},
                    {"id": "claude-t3", "provider": "claude", "instruction": str(claude_md), "t3_delegation": True},
                    {"id": "t3-defaults", "provider": "claude", "t3_settings": str(t3_settings),
                     "t3_provider_bindings": {"claudeAgent": {"launchArgs": launch_args}}},
                )

        # User-managed / live launchArgs in T3 settings pointing at native CLAUDE.md are also refused.
        live_args = shlex.join(["--append-system-prompt-file", str(claude_md)])
        t3_settings.write_text(json.dumps({
            "providerInstances": {"claudeAgent": {"driver": "claudeAgent", "config": {"launchArgs": live_args}}}
        }))
        with self.assertRaisesRegex(BindingError, "claude-t3.md"):
            self.mutations(
                {"id": "claude-native", "provider": "claude", "instruction": str(claude_md),
                 "settings": str(claude_settings)},
                {"id": "t3-defaults", "provider": "claude", "t3_settings": str(t3_settings)},
            )
        t3_file = self.state / "instructions" / "claude-t3.md"
        with self.assertRaisesRegex(BindingError, "claude-t3.md"):
            self.mutations(
                {"id": "claude-native", "provider": "claude", "instruction": str(claude_md),
                 "settings": str(claude_settings)},
                {"id": "t3-defaults", "provider": "claude", "t3_settings": str(t3_settings),
                 "t3_provider_bindings": {"claudeAgent": {
                     "launchArgs": shlex.join(["--append-system-prompt-file", str(t3_file)])}}},
            )

    def test_git_guard_preserves_user_git_config_and_restores_it(self) -> None:
        planned, config = self.git_guard("config")
        config.write_text("[user]\n\tname = Me\n", newline="\n")
        planned, _ = self.git_guard("config")
        text = planned[config].content.decode()
        self.assertTrue(text.startswith("[user]\n\tname = Me\n"))
        ownership = claimed(planned[config])
        config.write_bytes(planned[config].content)
        retired = {item.path: item for item in plan(
            self.revision, {"routes": [{"id": "claude", "provider": "claude"}]}, self.state, ownership,
            live_root=self.live)}[config]
        self.assertEqual(retired.content.decode(), "[user]\n\tname = Me\n")

    def test_git_guard_refuses_a_state_path_that_cannot_be_quoted_in_git_config(self) -> None:
        for name in ('it"s', *(() if os.name == "nt" else ("it's",))):
            self.state = self.host / name
            with self.subTest(name=name), self.assertRaises(BindingError):
                self.git_guard("config")

    def test_git_reads_the_include_and_hook_from_the_planned_config(self) -> None:
        import subprocess

        for mode, expected in (("config", "hook.agent-harness-pre-push-guard.command"),):
            self.state = self.host / f"state with space {mode}"
            (self.host / "gitconfig").unlink(missing_ok=True)
            planned, config = self.git_guard(mode)
            for path, mutation in planned.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(mutation.content)
            result = subprocess.run(["git", "config", "--file", str(config), "--includes", "--list"],
                                    capture_output=True, text=True, check=True).stdout
            self.assertIn(expected, result)
            if mode == "config":
                self.assertIn("'" + (self.state / "git-hooks" / "agent-harness-pre-push-guard").as_posix() + "'", result)

    def test_native_antigravity_guard_is_a_claimed_entry_in_the_global_hooks_file(self) -> None:
        hooks = self.host / "gemini" / "config" / "hooks.json"
        hooks.parent.mkdir(parents=True)
        hooks.write_text('{"mine": {"PreToolUse": []}}\n')
        route = self.native_agy()
        mutation = self.guarded(route, guard={})[hooks]
        written = json.loads(mutation.content)
        self.assertEqual(written["mine"], {"PreToolUse": []})
        entry = written["agent-harness-guard"]["PreToolUse"][0]
        self.assertEqual(entry["matcher"], "run_command")
        self.assertIn("guard_commands.py", entry["hooks"][0]["command"])
        self.assertIn(json.dumps(["agent-harness-guard"]), mutation.claims["values"])

    def test_an_existing_guard_entry_identical_to_the_harness_one_is_claimed(self) -> None:
        hooks = self.host / "gemini" / "config" / "hooks.json"
        hooks.parent.mkdir(parents=True)
        route = self.native_agy()
        hooks.write_bytes(self.guarded(route, guard={})[hooks].content)
        enrolled = self.guarded(route, guard={})[hooks]
        self.assertIn(json.dumps(["agent-harness-guard"]), enrolled.claims["values"])
        self.assertEqual(enrolled.claims["required"], [json.dumps(["agent-harness-guard"])])
        hooks.write_text("{}")
        again = self.guarded(route, guard={}, previous=claimed(enrolled))[hooks]
        self.assertIn("agent-harness-guard", json.loads(again.content))

    def test_native_antigravity_guard_that_goes_missing_or_changes_is_written_back(self) -> None:
        hooks = self.host / "gemini" / "config" / "hooks.json"
        hooks.parent.mkdir(parents=True)
        hooks.write_text('{"mine": 1}\n')
        route = self.native_agy()
        first = self.guarded(route, guard={})[hooks]
        hooks.write_bytes(first.content)
        ownership = claimed(first)
        self.assertEqual(ownership[str(hooks)]["claims"]["required"], [json.dumps(["agent-harness-guard"])])
        edited = json.loads(first.content) | {"mine": 2}
        hooks.write_text(json.dumps(edited))
        self.assertIn("mine", json.loads(self.guarded(route, guard={}, previous=ownership)[hooks].content))
        for rewritten in ({}, {"mine": 2, "agent-harness-guard": {"PreToolUse": []}}):
            hooks.write_text(json.dumps(rewritten))
            with self.subTest(rewritten=rewritten):
                written = json.loads(self.guarded(route, guard={}, previous=ownership)[hooks].content)
                self.assertEqual(written["agent-harness-guard"], json.loads(first.content)["agent-harness-guard"])
                self.assertEqual(written.get("mine"), rewritten.get("mine"))
        for command in ("echo audit", "python3 ~/tools/guard_commands.py --audit"):
            added = json.loads(first.content)
            added["agent-harness-guard"]["PreToolUse"][0]["hooks"].append({"type": "command", "command": command})
            hooks.write_text(json.dumps(added))
            with self.subTest(command=command), self.assertRaisesRegex(BindingError, "a hook you added"):
                self.guarded(route, guard={}, previous=ownership)

    def test_t3_antigravity_guard_is_a_hooks_only_plugin_and_needs_the_guard_option(self) -> None:
        plugin = self.host / "profile" / "config" / "plugins" / "agent-harness"
        route = self.t3_agy()
        planned = self.guarded(route, guard={})
        self.assertEqual({path.name for path in planned if path.is_relative_to(plugin)}, {"plugin.json", "hooks.json"})
        self.assertEqual(json.loads(planned[plugin / "plugin.json"].content)["name"], "agent-harness")
        self.assertFalse([path for path in self.mutations(route) if path.path.is_relative_to(plugin)])

    def t3_agy(self, **extra: object) -> dict:
        return {"id": "agy-t3", "provider": "antigravity", "t3_delegation": True,
                "tool_settings": str(self.host / "profile" / "config" / "mcp_config.json"), **extra}

    def native_agy(self, **extra: object) -> dict:
        return {"id": "agy", "provider": "antigravity",
                "tool_settings": str(self.host / "gemini" / "config" / "mcp_config.json"), **extra}

    def test_t3_delegation_must_be_a_boolean(self) -> None:
        for value in ("true", 1, "false", None):
            with self.subTest(value=value), self.assertRaisesRegex(BindingError, "t3_delegation must be true or false"):
                self.guarded(self.t3_agy(t3_delegation=value), guard={})

    def test_a_delegated_route_with_t3_settings_is_refused(self) -> None:
        route = self.t3_agy(t3_settings=str(self.host / "t3" / "settings.json"))
        with self.assertRaisesRegex(BindingError, "t3_settings belongs on its own T3-defaults route"):
            self.guarded(route, guard={})

    def test_a_route_with_t3_only_evidence_but_no_t3_delegation_is_refused(self) -> None:
        profile = self.host / "profile"
        acp = str(profile / "antigravity-acp" / "settings.json")
        for route in ({"id": "a", "provider": "antigravity", "permission": {"mode": "t3"},
                       "tool_settings": str(profile / "config" / "mcp_config.json")},
                      {"id": "a", "provider": "antigravity", "settings": acp, "permission": {"mode": "auto"},
                       "tool_settings": str(profile / "config" / "mcp_config.json")}):
            with self.subTest(route=route), self.assertRaisesRegex(BindingError, "t3_delegation"):
                self.guarded(route, guard={})
                self.mutations(route)

    def test_a_guarded_antigravity_route_without_profile_evidence_is_refused(self) -> None:
        for route in ({"id": "agy-t3", "provider": "antigravity", "t3_delegation": True},
                      {"id": "agy", "provider": "antigravity", "instruction": str(self.host / "gemini" / "AGENTS.md")}):
            with self.subTest(route=route), self.assertRaisesRegex(BindingError, "tool_settings"):
                self.guarded(route, guard={})

    def test_the_guard_file_is_derived_from_the_routes_own_profile_and_cannot_be_set(self) -> None:
        self.assertIn(self.host / "gemini" / "config" / "hooks.json", self.guarded(self.native_agy(), guard={}))
        planned = self.guarded(self.t3_agy(), guard={})
        self.assertIn(self.host / "profile" / "config" / "plugins" / "agent-harness" / "hooks.json", planned)

    def test_a_t3_route_sharing_the_native_instruction_file_guards_its_own_profile(self) -> None:
        shared = str(self.host / "gemini" / "AGENTS.md")
        planned = self.guarded(self.native_agy(instruction=shared), self.t3_agy(instruction=shared), guard={})
        self.assertIn(self.host / "profile" / "config" / "plugins" / "agent-harness" / "hooks.json", planned)
        self.assertIn(self.host / "gemini" / "config" / "hooks.json", planned)
        self.assertNotIn(self.host / "gemini" / "config" / "plugins" / "agent-harness" / "hooks.json", planned)

    def test_profile_fields_that_disagree_or_have_the_wrong_shape_are_refused(self) -> None:
        bad = [
            self.native_agy(skills=str(self.host / "gemni" / "config" / "skills")),
            self.native_agy(tool_settings=str(self.host / "gemini" / "mcp_config.json")),
            self.t3_agy(settings=str(self.host / "other" / "antigravity-acp" / "settings.json")),
            self.t3_agy(settings=str(self.host / "profile" / "settings.json")),
        ]
        for route in bad:
            with self.subTest(route=route), self.assertRaisesRegex(BindingError, "profile|tool_settings"):
                self.guarded(route, guard={})
        agreeing = self.t3_agy(settings=str(self.host / "profile" / "antigravity-acp" / "settings.json"),
                              permission={"mode": "t3"})
        self.assertIn(self.host / "profile" / "config" / "plugins" / "agent-harness" / "hooks.json",
                      self.guarded(agreeing, guard={}))

    def test_t3_antigravity_guard_is_refused_when_the_plugin_is_disabled_in_preferences(self) -> None:
        route = self.t3_agy()
        config = self.host / "profile" / "config"
        config.mkdir(parents=True)
        (config / "config.json").write_text('{"plugins": {"agent-harness": {"enabled": false}}}')
        with self.assertRaisesRegex(BindingError, "disabled"):
            self.guarded(route, guard={})

    def test_t3_antigravity_guard_is_refused_when_the_plugin_directory_is_redirected(self) -> None:
        route = self.t3_agy()
        plugins = self.host / "profile" / "config" / "plugins"
        plugins.mkdir(parents=True)
        elsewhere = self.host / "elsewhere"
        elsewhere.mkdir()
        try:
            (plugins / "agent-harness").symlink_to(elsewhere, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"OS does not permit directory symlinks: {error}")
        with self.assertRaisesRegex(BindingError, "redirected|symlink"):
            self.guarded(route, guard={})

    def test_every_skill_in_the_release_is_installed(self) -> None:
        skills = self.host / "skills"
        planned = self.mutations({"id": "codex", "provider": "codex", "skills": str(skills), "skill_delivery": "link"})
        self.assertEqual({item.path.name for item in planned if item.link}, set(self.skills))

    def test_default_skill_delivery_is_link_and_active_comes_first(self) -> None:
        skills = self.host / "skills"
        route = {"id": "codex", "provider": "codex", "skills": str(skills)}
        planned = plan(self.revision, {"routes": [route]}, self.state, live_root=self.live)
        self.assertEqual(planned[0].path, self.state / "active")
        self.assertEqual({item.path.name for item in planned[1:] if item.link}, set(self.skills))

    def test_owned_copy_dir_converts_to_link_and_refuses_unowned_file(self) -> None:
        from scripts.transactions import snapshot as take

        skills = self.host / "skills"
        previous = {}
        for name in self.skills:
            src = self.revision / "skills" / name
            dst = skills / name
            for entry in sorted(src.rglob("*")):
                if entry.is_file():
                    target = dst / entry.relative_to(src)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(entry.read_bytes())
                    previous[str(target)] = {"before": {"kind": "missing"}, "current": take(target), "routes": ["codex"]}
        route = {"id": "codex", "provider": "codex", "skills": str(skills)}
        planned = self.mutations(route, previous=previous)
        self.assertEqual({item.path.name for item in planned if item.link}, set(self.skills))

        extra = skills / self.skills[0] / "personal.md"
        extra.write_text("keep me\n")
        with self.assertRaisesRegex(BindingError, "not an owned link"):
            self.mutations(route, previous=previous)
        self.assertEqual(extra.read_text(), "keep me\n")

    def test_owned_copy_dir_with_a_leftover_empty_dir_converts(self) -> None:
        from scripts.transactions import snapshot as take

        skills = self.host / "skills"
        previous = {}
        for name in self.skills:
            src = self.revision / "skills" / name
            dst = skills / name
            for entry in sorted(src.rglob("*")):
                if entry.is_file():
                    target = dst / entry.relative_to(src)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(entry.read_bytes())
                    previous[str(target)] = {"before": {"kind": "missing"}, "current": take(target), "routes": ["codex"]}
        empty = skills / self.skills[0] / "personal"
        empty.mkdir()
        route = {"id": "codex", "provider": "codex", "skills": str(skills)}
        planned = {item.path: item for item in self.mutations(route, previous=previous)}
        self.assertIsNotNone(planned[skills / self.skills[0]].link)

    def retire(self, previous: dict, remaining: list[dict]) -> dict:
        """Plan with the routes that remain in bindings.json, apply it and return the new ownership records."""
        from scripts.transactions import commit, differences, history

        changes = differences(self.mutations(*remaining, previous=previous), previous)
        result = history({"owned": previous}, changes, checkout="c", revision="r", root=self.live, routes={})
        commit(self.state, changes, result)
        return result["owned"]

    def test_files_of_a_route_that_stays_are_reverted_when_the_plan_drops_them(self) -> None:
        from scripts.transactions import differences, snapshot as take

        picker = self.host / "profile" / "plugins" / "agent-harness"
        stale = picker / "skills" / "old" / "SKILL.md"
        stale.parent.mkdir(parents=True)
        stale.write_text("old projection")
        route = self.t3_agy()
        previous = {str(stale): {"before": {"kind": "missing"}, "current": take(stale), "routes": ["agy-t3"]}}
        changes = differences(self.mutations(route), previous)
        self.assertEqual(changes[str(stale)]["current"], {"kind": "missing"})
        self.assertEqual(changes[str(stale)]["routes"], ["agy-t3"])

    def test_a_removed_provider_gives_back_its_files_links_settings_and_policy(self) -> None:
        instruction = self.host / "oc" / "AGENTS.md"
        settings = self.host / "oc" / "settings.json"
        instruction.parent.mkdir()
        instruction.write_text("mine\n")
        settings.write_text('{"theme": "dark"}\n')
        skills = self.host / "oc" / "skills"
        route = {"id": "opencode", "provider": "claude", "instruction": str(instruction), "skills": str(skills),
                 "skill_delivery": "link", "settings": str(settings), "permission": {"mode": "default"}}
        owned = self.retire({}, [route])
        rules_file = instruction.parent / "rules" / "agent-harness.md"
        self.assertTrue(_is_link(skills / "alpha"))
        self.assertEqual(instruction.read_text(), "mine\n")
        self.assertIn("Shared engineering guidance.", rules_file.read_text())
        self.assertEqual(json.loads(settings.read_text())["permissions"]["defaultMode"], "default")
        other = {"id": "claude", "provider": "claude"}
        self.assertIn(str(skills / "alpha"), owned)
        self.assertIn(str(rules_file), owned)
        owned = self.retire(owned, [other])
        self.assertEqual(owned, {})
        self.assertFalse(_is_link(skills / "alpha") or (skills / "alpha").exists())
        self.assertFalse(rules_file.exists())
        self.assertEqual(instruction.read_text(), "mine\n")
        self.assertEqual(json.loads(settings.read_text()).get("theme"), "dark")
        self.assertNotIn("defaultMode", json.loads(settings.read_text()).get("permissions", {}))

    def test_a_removed_shared_picker_cache_route_gives_back_its_files(self) -> None:
        from scripts.transactions import snapshot as take

        cache = self.host / "codex" / "plugins" / "cache" / "agent-harness-t3" / "agent-harness" / "local" / "skills"
        files = [cache / name / "SKILL.md" for name in ("a", "b")]
        previous = {}
        for path in files:
            path.parent.mkdir(parents=True)
            path.write_text("projection")
            previous[str(path)] = {"before": {"kind": "missing"}, "current": take(path), "routes": ["codex-t3"]}
        owned = self.retire(previous, [{"id": "claude", "provider": "claude"}])
        self.assertEqual(owned, {})
        self.assertFalse(any(path.exists() for path in files))


if __name__ == "__main__":
    unittest.main()
