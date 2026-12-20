#!/usr/bin/env python3
"""Generate an initial host-local binding file from selected provider paths."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shlex
import sys

from harness import default_state
from transactions import PRIVATE_DIR_MODE


PROVIDERS = ("claude", "codex", "antigravity")


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=default_state())
    parser.add_argument("--native", choices=PROVIDERS, action="append", default=[])
    parser.add_argument("--claude-home", type=Path, default=Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")))
    parser.add_argument("--codex-home", type=Path, default=Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")))
    parser.add_argument("--antigravity-home", type=Path, default=Path(os.environ.get("GEMINI_HOME", Path.home() / ".gemini")))
    parser.add_argument("--t3-settings", type=Path, help="Observed settings.json of the selected T3 server")
    parser.add_argument("--t3-claude-instance", help="Observed Claude driver instance ID")
    parser.add_argument("--t3-codex-instance", help="Observed Codex driver instance ID")
    parser.add_argument("--t3-antigravity-profile", type=Path, help="Observed private T3 Antigravity profile")
    parser.add_argument("--t3-model", nargs=2, metavar=("INSTANCE", "MODEL"), help="Set T3's default model; without it no model is set")
    parser.add_argument("--write", action="store_true", help="Create bindings.json if it does not exist")
    args = parser.parse_args()
    if not args.native and not args.t3_settings:
        parser.error("select at least one native provider or an observed T3 settings file")
    if not args.t3_settings and any((args.t3_claude_instance, args.t3_codex_instance, args.t3_antigravity_profile)):
        parser.error("T3 provider options require --t3-settings")
    if args.t3_model and not args.t3_settings:
        parser.error("--t3-model requires --t3-settings")
    return args


def route(provider: str, name: str, instruction: Path, **fields: object) -> dict:
    return {"id": name, "provider": provider, "instruction": str(instruction), **fields}


def build(args: argparse.Namespace) -> dict:
    state = args.state_dir.expanduser().resolve()
    claude, codex, agy = (p.expanduser().resolve() for p in (args.claude_home, args.codex_home, args.antigravity_home))
    preferred = {"claude": route("claude", "claude-native", claude / "CLAUDE.md", skills=str(claude / "skills"),
                                 settings=str(claude / "settings.json")),
                 "codex": route("codex", "codex-native", codex / "AGENTS.md", skills=str(Path.home() / ".agents/skills"),
                                settings=str(codex / "config.toml")),
                 "antigravity": route("antigravity", "antigravity-native", agy / "AGENTS.md",
                                      skills=str(agy / "config/skills"), tool_settings=str(agy / "config/mcp_config.json"))}
    routes = [preferred[name] for name in dict.fromkeys(args.native)]
    if args.t3_settings:
        path = args.t3_settings.expanduser().resolve(strict=True)
        instances = json.loads(path.read_text(encoding="utf-8")).get("providerInstances", {})
        if not isinstance(instances, dict):
            raise ValueError("T3 providerInstances must be an object")
        fields = {}
        defaults = {"id": "t3-defaults", "provider": "codex", "t3_settings": str(path), "t3_provider_bindings": fields}
        if args.t3_model:
            defaults["t3_model_selection"] = {"instanceId": args.t3_model[0], "model": args.t3_model[1]}
        routes.append(defaults)

        def check_instance(instance: str, driver: str) -> None:
            observed = instances.get(instance, {"driver": driver} if instance == driver else {})
            if not isinstance(observed, dict) or observed.get("driver") != driver:
                raise ValueError(f"T3 instance {instance} is not an observed {driver} driver")

        instructions = state / "instructions"
        if args.t3_claude_instance:
            check_instance(args.t3_claude_instance, "claudeAgent")
            instruction = instructions / "claude-t3.md"
            fields[args.t3_claude_instance] = {"launchArgs": shlex.join(["--append-system-prompt-file", str(instruction)])}
            routes.append(route("claude", "claude-t3", instruction, t3_delegation=True))
        if args.t3_codex_instance:
            check_instance(args.t3_codex_instance, "codex")
            instruction = instructions / "codex-t3.md"
            routes.append(route("codex", "codex-t3", instruction, t3_delegation=True))
            fields[args.t3_codex_instance] = {"guidancePath": str(instruction)}
        if args.t3_antigravity_profile:
            profile = args.t3_antigravity_profile.expanduser().resolve(strict=True)
            if not profile.is_dir() or profile.parts[-3:-1] != ("providers", "antigravity") or not re.fullmatch("[a-f0-9]{64}", profile.name):
                raise ValueError("Use the observed private T3 providers/antigravity/<profile-id> directory")
            instruction = profile / "AGENTS.md"
            if instruction.is_symlink():
                raise ValueError(f"T3 Antigravity loads a linked instruction at {instruction}. Preserve its existing "
                                 "content and reconcile a private regular AGENTS.md before binding this route. "
                                 "See OPERATING.md, 'T3 bindings'.")
            routes.append(route("antigravity", "antigravity-t3", instruction, t3_delegation=True,
                                tool_settings=str(profile / "config/mcp_config.json"),
                                settings=str(profile / "antigravity-acp/settings.json")))
    config = {"python": sys.executable, "routes": routes}
    return config


def main() -> int:
    args = arguments()
    try:
        content = json.dumps(build(args), indent=2) + "\n"
        if args.write:
            path = args.state_dir.expanduser().resolve() / "bindings.json"
            path.parent.mkdir(mode=PRIVATE_DIR_MODE, parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8") as stream:
                stream.write(content)
            print(path)
        else:
            print(content, end="")
    except (OSError, ValueError) as error:
        print(f"Binding bootstrap stopped: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
