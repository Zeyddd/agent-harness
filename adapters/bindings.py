"""Render provider bindings from host observations without writing live files."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import re
import shlex
import stat
import sys
import tomllib
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from . import extras, merge_guard
from .settings import BindingError, JsonSettings, codex_permission_lines, parse_json_with_comments, split_block


BEGIN = "<!-- BEGIN agent-harness personal policy -->"
END = "<!-- END agent-harness personal policy -->"
PROVIDERS = {"claude", "codex", "antigravity"}
SCRATCH_ROOTS = ("/tmp", "/private/tmp", "/var/tmp")
ROUTE_DEFAULTS: dict[tuple[str, str], dict[str, Any]] = {
    ("claude", "native"): {"tool_servers": True, "hooks": True, "helper_agents": True},
    ("codex", "native"): {"tool_servers": True, "hooks": True, "shell_env_filter": True},
    ("antigravity", "native"): {"tool_servers": True},
    ("antigravity", "t3"): {"tool_servers": True},
}
def route_kind(route: dict[str, Any]) -> str:
    """The one classification of a route: native, t3 (delegated through T3) or t3-defaults (T3 server settings)."""
    if "t3_delegation" in route and not isinstance(route["t3_delegation"], bool):
        raise BindingError(f"{route.get('id')}: t3_delegation must be true or false")
    if "t3_settings" in route and route.get("t3_delegation"):
        raise BindingError(f"{route.get('id')}: t3_settings belongs on its own T3-defaults route, not on a delegated route")
    return "t3-defaults" if "t3_settings" in route else "t3" if route.get("t3_delegation") else "native"


def _check_route_evidence(route: dict[str, Any]) -> None:
    """Refuse a route whose fields contradict its classification."""
    if route_kind(route) != "native":
        return
    permission = route.get("permission")
    settings = route.get("settings")
    acp = isinstance(settings, str) and Path(settings).parent.name == "antigravity-acp"
    if (isinstance(permission, dict) and permission.get("mode") == "t3") or acp:
        raise BindingError(f"{route['id']}: its permission mode or antigravity-acp settings are T3-only; "
                           "set t3_delegation to true on a T3 route, or remove them")


def with_defaults(config: dict[str, Any]) -> dict[str, Any]:
    """Every host gets the same harness features; bindings.json records only what differs per machine."""
    def defaults(route: dict[str, Any]) -> dict[str, Any]:
        return json.loads(json.dumps(ROUTE_DEFAULTS.get((str(route.get("provider")), route_kind(route)), {})))
    routes = [{**defaults(route), **route} for route in config.get("routes", []) if isinstance(route, dict)]
    return {**config, "routes": routes} if "routes" in config else config


@dataclass(frozen=True)
class Mutation:
    path: Path
    routes: tuple[str, ...]
    content: bytes | None = None
    link: Path | None = None
    mode: int | None = None
    # Shared files: the bytes the change was planned from, the installer's claims (docs/ownership.md),
    # the record format, pre-install origin facts for uninstall, and notes/kept entries.
    basis: bytes | None = None
    claims: dict[str, Any] | None = None
    fmt: str | None = None
    notes: tuple[str, ...] = ()
    origin: dict[str, Any] | None = None
    kept: tuple[dict[str, str], ...] = ()


def _absolute(value: Any, name: str) -> Path:
    if not isinstance(value, (str, Path)) or not Path(value).is_absolute():
        raise BindingError(f"{name} must be an observed absolute path")
    if Path(value) != Path(os.path.normpath(value)):
        raise BindingError(f"{name} must be a normalized absolute path")
    return Path(value)


def _read(path: Path) -> str:
    if path.is_symlink():
        raise BindingError(f"record the effective backing file for symlink {path}")
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return ""
    except (UnicodeError, OSError) as error:
        raise BindingError(f"could not read the UTF-8 configuration at {path}") from error


def _text(path: Path, route: str, text: str, *, mode: int | None = None) -> Mutation:
    return Mutation(path, (route,), content=text.encode("utf-8"), mode=mode)


T3_POLICY = """## Working in T3

- Skills: the visible skills are listed for you; for the rest, list the catalogue, pick by
  description, then `show` it, as your global instructions say (search is a shortcut). I can
  also attach any skill with T3's `$` picker.
- Workflow: pstack's poteto-mode, as your global instructions say; the "Asking and
  proceeding" rules win where they differ. Its roles map to T3 models through `routing-rubric`.
- Delegation: when T3's delegation tools are present, load the `routing-rubric`
  skill before delegating. Resolve actual models and efforts with T3's
  capability listing, keep the selected host and billing route, and give each
  worker the brief from `routing-rubric`.
- Runtime mode: keep the mode the thread starts with (the project's default). In
  every mode the harness refuses destructive commands such as `rm -rf`,
  `git reset --hard` or `curl | sh`; when one is refused, ask me rather than
  working around it.
"""


def _policy(body: str, live: Path, state: Path, config: dict[str, Any], *, t3: bool) -> str:
    python_path = _absolute(config.get("python", sys.executable), "installer Python")
    mapping = _absolute(config.get("mapping_file", state / "bindings.json"), "host mapping")
    tokens = [str(python_path), str(live / "scripts" / "harness.py"), "skills"]
    if os.name == "nt":
        command = "& " + " ".join("'" + token.replace("'", "''") + "'" for token in tokens)
    else:
        command = shlex.join(tokens)
    forge_tokens = [str(python_path), str(live / "scripts" / "harness.py"), "forge"]
    forge_command = ("& " + " ".join("'" + token.replace("'", "''") + "'" for token in forge_tokens)
                     if os.name == "nt" else shlex.join(forge_tokens))
    policy = body.rstrip()
    policy += f"""

## Installed engineering guidance

Default workflow (pstack): for implementation work, read
`{live / "skills" / "poteto-mode" / "SKILL.md"}` and follow it; the "Asking and proceeding"
rules above win where they differ.
To find skills, run `{command} list` (or `list --category <name>` when the category is obvious),
pick the relevant ones by reading their descriptions, then `{command} show <id>` to read the
package and its base directory. `{command} search <words>` is a shortcut when you know the terms.
The role preferences are in `{live / "config" / "roles.json"}` and the
observed host bindings are in `{mapping}`.
For forge API actions, run `{forge_command} --project <label> -- <endpoint>`
or explicitly select `--client gh|glab --host <hostname> --account <username>`.
Project identities are private in `{state / "forge-accounts.json"}`. Missing
bindings or credentials require a decision or native sign-in, not an account switch.
"""
    if t3:
        policy += "\n" + T3_POLICY
    return policy


def _package_files(source: Path, target: Path, route: str) -> list[Mutation]:
    files = []
    for entry in sorted(source.rglob("*")):
        relative = entry.relative_to(source)
        if entry.is_symlink():
            try:
                entry.resolve(strict=True).relative_to(source.resolve(strict=True))
            except (ValueError, OSError, RuntimeError) as error:
                raise BindingError(f"skill asset symlink leaves its package at {entry}") from error
            if entry.is_dir():
                raise BindingError(f"directory symlink requires native link delivery at {entry}")
        elif entry.is_dir():
            continue
        if not entry.is_symlink() and not entry.is_file():
            raise BindingError(f"skill asset is not a regular file at {entry}")
        destination = target / relative
        mode = 0o755 if entry.stat().st_mode & stat.S_IXUSR else 0o644
        files.append(Mutation(destination, (route,), content=entry.read_bytes(), mode=mode))
    return files


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _is_owned_copy_dir(target: Path, previous: dict[str, dict[str, Any]]) -> bool:
    if _is_link(target) or not target.is_dir():
        return False
    skill_md = previous.get(str(target / "SKILL.md"))
    if skill_md is None or "claims" in skill_md or skill_md.get("before", {}).get("kind") != "missing":
        return False
    files: list[Path] = []
    for entry in target.rglob("*"):
        if entry.is_dir() and not _is_link(entry):
            continue
        owned = previous.get(str(entry))
        if owned is None or "claims" in owned or owned.get("before", {}).get("kind") != "missing":
            return False
        files.append(entry)
    return bool(files)


def _check_copy_ownership(target: Path, previous: dict[str, dict[str, Any]]) -> None:
    if not target.exists() and not _is_link(target):
        return
    tracked = str(target / "SKILL.md") in previous
    if _is_link(target) or not target.is_dir() or (
        not tracked and any(_is_link(entry) or not entry.is_dir() for entry in target.rglob("*"))
    ):
        raise BindingError(f"existing discovery package has no matching copy-ownership record at {target}")


def _check_link_ownership(target: Path, previous: dict[str, dict[str, Any]]) -> None:
    if _is_link(target):
        record = previous.get(str(target), {})
        if record.get("current", {}).get("kind") != "link":
            raise BindingError(f"existing discovery link has no matching ownership record at {target}")
    elif target.exists() and not _is_owned_copy_dir(target, previous):
        raise BindingError(f"existing discovery entry is not an owned link at {target}")


def _discovery(revision: Path, live: Path, route: dict[str, Any], previous: dict[str, dict[str, Any]]) -> list[Mutation]:
    """Every skill in the release, in the route's one skills folder: a link, or a copy where links are unavailable."""
    if "skills" not in route:
        return []
    route_id = route["id"]
    directory = _absolute(route["skills"], f"{route_id} skill root")
    method = route.get("skill_delivery", "link")
    if method not in ("copy", "link"):
        raise BindingError(f"{route_id} has an unrecognized skill delivery method")
    result = []
    for source in sorted((revision / "skills").iterdir()):
        if not source.is_dir():
            continue
        if not (source / "SKILL.md").is_file() or (source / "SKILL.md").is_symlink():
            raise BindingError(f"staged {source.name} is missing its regular SKILL.md entrypoint")
        destination = directory / source.name
        if method == "link":
            _check_link_ownership(destination, previous)
            result.append(Mutation(destination, (route_id,), link=live / "skills" / source.name))
        else:
            _check_copy_ownership(destination, previous)
            result.extend(_package_files(source, destination, route_id))
    return result


def _hook_items(value: Any) -> list[Any]:
    events = value.values() if isinstance(value, dict) else []
    return [item for event in events if isinstance(event, list) for entry in event if isinstance(entry, dict)
            for item in entry.get("hooks") or []]


def _antigravity_guard(
    route: dict[str, Any], previous: dict[str, dict[str, Any]], command: str,
    *, retired_origins: dict[str, dict[str, Any]] | None = None,
) -> list[Mutation]:
    """The command guard as an Antigravity hook, which also runs in T3's Full access mode.

    https://antigravity.google/docs/hooks: global hooks live in ~/.gemini/config/hooks.json, plugins carry their own hooks.json.
    """
    route_id = route["id"]
    path = _guard_hooks(route)
    hook = {"PreToolUse": [{"matcher": "run_command", "hooks": [{"type": "command", "command": command, "timeout": 10}]}]}
    if route_kind(route) != "t3":
        claims, keys = _JsonClaims(path, previous, retired_origins), ("agent-harness-guard",)
        ours = _hook_items(hook) + _hook_items(claims.prior_values.get(json.dumps(list(keys))))
        if any(item not in ours for item in _hook_items(claims.get(keys))):
            raise BindingError(f"{path}: the agent-harness-guard entry holds a hook you added or changed; "
                               "move it to an entry with its own name, then install again")
        claims.value(keys, hook, required=True)
        return [claims.finish(route_id)]
    plugin = path.parent
    if _is_link(plugin) or (plugin.exists() and not plugin.is_dir()) or plugin.resolve() != plugin:
        raise BindingError(f"{route_id}: the guard plugin directory {plugin} is a symlink or redirected; "
                           "use the real directory Antigravity loads")
    preferences = plugin.parent.parent / "config.json"
    text = _read(preferences)
    if text:
        try:
            data = json.loads(text)
        except ValueError as error:
            raise BindingError(f"cannot read the Antigravity preferences at {preferences}") from error
        plugins = data.get("plugins", {}) if isinstance(data, dict) else {}
        explicit = plugins.get(plugin.name, {}) if isinstance(plugins, dict) else {}
        if isinstance(explicit, dict) and explicit.get("enabled") is False:
            raise BindingError(f"{route_id}: the {plugin.name} plugin is disabled at {preferences}, "
                               "so its guard hook would not run; enable it first")
    manifest = {"name": path.parent.name, "version": "1.0.0", "description": "Command guard for this T3 provider.",
                "$schema": "https://antigravity.google/schemas/v1/plugin.json", "displayName": "Harness guard"}
    return [_owned_file(path.parent / "plugin.json", (route_id,), json.dumps(manifest, indent=2) + "\n", previous, mode=0o644),
            _owned_file(path, (route_id,), json.dumps({"agent-harness-guard": hook}, indent=2) + "\n", previous, mode=0o644)]



def _guard_hooks(route: dict[str, Any]) -> Path:
    """The hooks.json that receives the command guard, derived from the route's own profile fields.

    T3: <profile>/config/plugins/agent-harness/hooks.json. Native: <home>/config/hooks.json.
    The profile is what tool_settings (and settings or skills, when recorded) agree on."""
    route_id = route["id"]
    t3 = route_kind(route) == "t3"
    shapes = {"tool_settings": ("config", "mcp_config.json"),
              **({"settings": ("antigravity-acp", "settings.json")} if t3 else {"skills": ("config", "skills")})}
    bases: dict[str, Path] = {}
    for key, tail in shapes.items():
        if key not in route:
            continue
        path = _absolute(route[key], f"{route_id} {key}")
        if path.parts[-2:] != tail:
            raise BindingError(f"{route_id}: {key} must end in {'/'.join(tail)} to identify the Antigravity profile")
        bases[key] = path.parent.parent
    if "tool_settings" not in bases:
        raise BindingError(f"{route_id}: merge_guard is on, so this Antigravity route needs tool_settings "
                           "(<profile>/config/mcp_config.json) to locate its hooks.json")
    if len(set(bases.values())) != 1:
        raise BindingError(f"{route_id}: these fields point into different Antigravity profiles: "
                           + ", ".join(f"{key} -> {base}" for key, base in bases.items()))
    base = bases["tool_settings"]
    return base.joinpath("config", "plugins", "agent-harness", "hooks.json") if t3 else base / "config" / "hooks.json"


def _rule_path(path: Path) -> str:
    text = path.as_posix()
    if os.name == "nt" and path.drive:
        text = text[len(path.drive):]
    if any(char in text for char in "()\n\r*?"):
        raise BindingError(f"Antigravity cannot express a literal permission for {path}")
    return text


def _antigravity_permissions(editor: "_JsonClaims", config: dict[str, Any], live: Path) -> None:
    mode = config.get("mode")
    if mode not in ("auto", "scoped"):
        raise BindingError("record the verified Antigravity CLI mode")
    editor.value(("toolPermission",), "request-review")
    editor.value(("agentMode",), "auto" if mode == "auto" else "")
    shared = [
        f"read_file({_rule_path(live / 'skills')}/)",
        f"read_file({_rule_path(live / 'catalogue')}/)",
        f"read_file({_rule_path(live / 'config' / 'roles.json')})",
    ]
    allowed = list(shared)
    if mode == "scoped":
        for value in config.get("workspace_roots", []):
            path = _absolute(value, "Antigravity authorized workspace")
            if path == Path(path.anchor) or path == Path.home():
                raise BindingError("Antigravity workspace grants require a narrower directory")
            resource = _rule_path(path).rstrip("/") + "/"
            allowed.extend((f"read_file({resource})", f"write_file({resource})"))
        for command in config.get("allow_commands", []):
            if not isinstance(command, str) or re.fullmatch(r"[\w./-]+(?: [\w./-]+)+", command) is None:
                raise BindingError("Antigravity command grants must identify a narrow literal command")
            literal = re.escape(command).replace("\\ ", " ")
            allowed.append(f"command(regex:^{literal}$)")
    for tool in config.get("allow_tools", []):
        if not isinstance(tool, str) or re.fullmatch(r"[\w.-]+/[\w.-]+", tool) is None:
            raise BindingError("Antigravity tool grants must name one server/tool")
        allowed.append(f"mcp({tool})")
    for value in config.get("scratch_roots", []):
        path = _absolute(value, "Antigravity scratch directory")
        if not any(path == Path(root) or path.is_relative_to(root) for root in SCRATCH_ROOTS):
            raise BindingError("Antigravity scratch grants must be a temporary directory (/tmp, /private/tmp or /var/tmp)")
        allowed.append(f"write_file({_rule_path(path).rstrip('/')}/)")
    reviewed = []
    for value in config.get("review_paths", []):
        path = _absolute(value, "Antigravity reviewed fixture")
        reviewed.extend((f"read_file({_rule_path(path)})", f"write_file({_rule_path(path)})"))
    grant = ("Antigravity grant", "change this route in bindings.json to drop it")
    allowed, reviewed = list(dict.fromkeys(allowed)), list(dict.fromkeys(reviewed))
    editor.array(("permissions", "allow"), allowed, enforced=allowed, enforced_as=grant)
    editor.array(("permissions", "ask"), reviewed, enforced=reviewed, enforced_as=grant)


_MISSING = object()


def _same(left: Any, right: Any) -> bool:
    if left is _MISSING or right is _MISSING:
        return left is right
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def _shown(keys: tuple[str, ...]) -> str:
    return ".".join(keys)


def _prior_claims(path: Path, previous: dict[str, dict[str, Any]]) -> dict[str, Any]:
    record = previous.get(str(path))
    if record is None:
        return {}
    return record.get("claims", {})


def _origin_snapshot(path: Path, basis: bytes | None) -> dict[str, Any]:
    if basis is None:
        return {"kind": "missing"}
    mode = path.stat().st_mode
    if os.name == "nt":
        file_mode = 0o644 if mode & stat.S_IWRITE else 0o444
    else:
        file_mode = stat.S_IMODE(mode)
    return {"kind": "file", "data": base64.b64encode(basis).decode("ascii"), "mode": file_mode}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _retired_origin(path: Path, retired_origins: dict[str, dict[str, Any]] | None) -> dict[str, Any] | None:
    if not retired_origins:
        return None
    record = retired_origins.get(str(path))
    if isinstance(record, dict) and isinstance(record.get("origin"), dict):
        return copy.deepcopy(record["origin"])
    return None


def _check_user_modified(prior_origin: dict[str, Any] | None, basis: bytes | None) -> bool:
    if prior_origin is None:
        return False
    if prior_origin.get("user_modified"):
        return True
    if "written_sha256" in prior_origin:
        if basis is None:
            return True
        return _sha256(basis) != prior_origin["written_sha256"]
    return False


def _can_delete_created(prior_origin: dict[str, Any] | None, basis: bytes | None) -> bool:
    if prior_origin is None:
        return False
    if prior_origin.get("before", {}).get("kind") != "missing":
        return False
    if prior_origin.get("user_modified"):
        return False
    expected = prior_origin.get("written_sha256")
    return bool(expected and basis is not None and _sha256(basis) == expected)


def _lookup_nested(data: Any, keys: tuple[str, ...]) -> Any:
    node = data
    for key in keys:
        if not isinstance(node, dict) or key not in node:
            return _MISSING
        node = node[key]
    return node


def _read_origin_value(prior_origin: dict[str, Any], keys: tuple[str, ...], path: Path) -> Any:
    before = prior_origin.get("before", {})
    if before.get("kind") != "file":
        return _MISSING
    raw = base64.b64decode(before["data"])
    if not raw:
        return _MISSING
    try:
        parsed = JsonSettings(raw.decode("utf-8"), path).data
    except (UnicodeError, BindingError):
        return _MISSING
    return _lookup_nested(parsed, keys)


def with_migrated_origins(installation: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return owned records enriched with pre-install origins recoverable from previous.changes."""
    owned = dict(installation.get("owned", {}))
    prev = installation.get("previous")
    if not isinstance(prev, dict):
        return owned
    prev_changes = prev.get("changes")
    prev_owned = prev.get("owned")
    if not isinstance(prev_changes, dict) or not isinstance(prev_owned, dict):
        return owned
    for path, record in list(owned.items()):
        if not isinstance(record, dict) or "claims" not in record or "origin" in record:
            continue
        if path in prev_owned or path not in prev_changes:
            continue
        change = prev_changes[path]
        if not isinstance(change, dict):
            continue
        before = change.get("before")
        if not isinstance(before, dict) or before.get("kind") not in ("missing", "file"):
            continue
        origin: dict[str, Any] = {
            "existed": before["kind"] != "missing",
            "before": copy.deepcopy(before),
        }
        current = change.get("current")
        if isinstance(current, dict) and current.get("kind") == "file":
            origin["written_sha256"] = _sha256(base64.b64decode(current["data"]))
        owned[path] = {**record, "origin": origin}
    return owned


def _collect_container_paths(data: Any, prefix: tuple[str, ...] = ()) -> set[str]:
    found: set[str] = set()
    if isinstance(data, dict):
        for key, value in data.items():
            current = (*prefix, key)
            if isinstance(value, (dict, list)):
                found.add(json.dumps(list(current)))
                found.update(_collect_container_paths(value, current))
    return found


def _derive_preexisting(
    prior_origin: dict[str, Any], prior_enforced: dict[str, list[Any]], path: Path,
) -> dict[str, list[Any]] | None:
    """Derive pre-existing enforced array items from origin.before when historical claims lack them."""
    before = prior_origin.get("before", {})
    kind = before.get("kind")
    if kind == "missing":
        return {}
    if kind != "file":
        return None
    raw = base64.b64decode(before["data"])
    if not raw:
        return {}
    try:
        parsed = JsonSettings(raw.decode("utf-8"), path).data
    except (UnicodeError, BindingError):
        return None
    derived: dict[str, list[Any]] = {}
    for key, items in prior_enforced.items():
        keys = tuple(json.loads(key))
        existing = _lookup_nested(parsed, keys)
        if not isinstance(existing, list):
            continue
        matches = [copy.deepcopy(item) for item in items if any(_same(item, entry) for entry in existing)]
        if matches:
            derived[key] = matches
    return derived


def _hook_script_refs(item: Any) -> set[str]:
    refs: set[str] = set()
    if not isinstance(item, dict):
        return refs
    for hook in item.get("hooks") or []:
        command = hook.get("command") if isinstance(hook, dict) else None
        if not isinstance(command, str):
            continue
        refs.add(command)
        match = re.search(r"scripts[/\\]hooks[/\\]([A-Za-z0-9_.-]+)", command)
        if match:
            refs.add(match.group(1))
    return refs


def _same_json_bytes_meaning(left: str, right: str, *, strict: bool = True) -> bool:
    try:
        left_data, left_comments = parse_json_with_comments(left, strict=strict)
        right_data, right_comments = parse_json_with_comments(right, strict=strict)
    except (ValueError, BindingError):
        return False
    if left_comments != right_comments or left_data != right_data:
        return False
    return json.dumps(left_data, sort_keys=False, default=str) == json.dumps(right_data, sort_keys=False, default=str)


class _JsonClaims:
    """Values and array items the installer owns in another program's JSON settings file."""

    def __init__(
        self, path: Path, previous: dict[str, dict[str, Any]],
        retired_origins: dict[str, dict[str, Any]] | None = None,
    ):
        record = previous.get(str(path))
        prior = _prior_claims(path, previous)
        self.path = path
        self.live = _read(path)
        self.basis = self.live.encode("utf-8") if path.exists() else None
        self.editor = JsonSettings(self.live, path)
        self.initial_data = copy.deepcopy(self.editor.data)
        self.prior_record = record
        self.prior_claims: dict[str, Any] = dict(prior)
        self.prior_values: dict[str, Any] = dict(prior.get("values", {}))
        self.prior_items: dict[str, list[Any]] = {key: list(items) for key, items in prior.get("items", {}).items()}
        self.prior_enforced: dict[str, list[Any]] = {
            key: list(items) for key, items in prior.get("enforced", {}).items()
        }
        self.prior_preexisting: dict[str, list[Any]] = {
            key: list(items) for key, items in prior.get("preexisting", {}).items()
        }
        self.prior_required: set[str] = set(prior.get("required", []))
        self.has_preexisting_info: bool = not self.prior_enforced or "preexisting" in self.prior_claims
        self.prior_origin: dict[str, Any] | None = (
            copy.deepcopy(record["origin"]) if record and "origin" in record
            else _retired_origin(path, retired_origins)
        )
        if self.prior_origin is not None and not self.prior_preexisting and self.prior_enforced and not self.has_preexisting_info:
            derived = _derive_preexisting(self.prior_origin, self.prior_enforced, path)
            if derived is not None:
                self.prior_preexisting = derived
                self.has_preexisting_info = True
        if self.prior_origin is not None and "existing_containers" in self.prior_origin:
            self.existing_containers: set[str] = set(self.prior_origin.get("existing_containers", []))
        elif self.prior_origin is not None and self.prior_origin.get("before", {}).get("kind") == "file":
            raw = base64.b64decode(self.prior_origin["before"]["data"])
            try:
                before_data = JsonSettings(raw.decode("utf-8"), path).data if raw else {}
            except (UnicodeError, BindingError):
                before_data = {}
            self.existing_containers = _collect_container_paths(before_data)
        else:
            self.existing_containers = set()
        self.created_containers: set[str] = (
            set(self.prior_origin.get("created_containers", [])) if self.prior_origin else set()
        )
        self.replaced_values: dict[str, Any] = (
            copy.deepcopy(self.prior_origin.get("replaced_values", {})) if self.prior_origin else {}
        )
        self.drifted_items: dict[str, list[Any]] = (
            copy.deepcopy(self.prior_origin.get("drifted_items", {})) if self.prior_origin else {}
        )
        self.user_modified: bool = _check_user_modified(self.prior_origin, self.basis)
        self.released = set(prior.get("released", []))
        self.values: dict[str, Any] = {}
        self.items: dict[str, list[Any]] = {}
        self.enforced: dict[str, list[Any]] = {}
        self.preexisting: dict[str, list[Any]] = {}
        self.wanted: set[str] = set()
        self.required: set[str] = set()
        self.notes: list[str] = []
        self.kept: list[dict[str, str]] = []

    def _prefix_claimed(self, prefix: tuple[str, ...]) -> bool:
        for key in (*self.prior_values, *self.prior_items):
            keys = tuple(json.loads(key))
            if len(keys) >= len(prefix) and keys[:len(prefix)] == prefix:
                return True
        return False

    def _record_existing_containers(self, keys: tuple[str, ...]) -> None:
        for depth in range(1, len(keys) + 1):
            prefix = keys[:depth]
            if self._prefix_claimed(prefix) or json.dumps(list(prefix)) in self.created_containers:
                continue
            node: Any = self.initial_data
            found = True
            for part in prefix:
                if not isinstance(node, dict) or part not in node:
                    found = False
                    break
                node = node[part]
            if found and isinstance(node, (dict, list)):
                self.existing_containers.add(json.dumps(list(prefix)))

    def _record_created_containers(self, keys: tuple[str, ...]) -> None:
        for depth in range(len(keys), 0, -1):
            prefix = keys[:depth]
            key = json.dumps(list(prefix))
            if key in self.existing_containers:
                return
            self.created_containers.add(key)

    def _prune_created_containers(self) -> bool:
        removed = False
        ordered = sorted(self.created_containers, key=lambda item: len(json.loads(item)), reverse=True)
        for key in ordered:
            if key in self.existing_containers:
                continue
            keys = tuple(json.loads(key))
            if self.editor.has_comments(keys):
                continue
            node = self.get(keys)
            if isinstance(node, (dict, list)) and not node:
                self.editor.remove(keys)
                removed = True
        return removed

    def _prune_empty_parents(self, parent_keys: tuple[str, ...]) -> None:
        while parent_keys:
            if json.dumps(list(parent_keys)) in self.existing_containers:
                return
            if self.editor.has_comments(parent_keys):
                return
            node = self.editor.data
            for part in parent_keys:
                if not isinstance(node, dict) or part not in node:
                    return
                node = node[part]
            if isinstance(node, (dict, list)) and not node:
                self.editor.remove(parent_keys)
                parent_keys = parent_keys[:-1]
            else:
                break

    @property
    def data(self) -> dict[str, Any]:
        return self.editor.data

    def get(self, keys: tuple[str, ...]) -> Any:
        node: Any = self.editor.data
        for index, key in enumerate(keys):
            if not isinstance(node, dict):
                raise BindingError(f"existing {_shown(keys[:index])} in {self.path} must be an object")
            if key not in node:
                return _MISSING
            node = node[key]
        return node

    def note(self, keys: tuple[str, ...], reason: str) -> None:
        self.notes.append(f"{self.path}: {_shown(keys)}: {reason}")

    def value(self, keys: tuple[str, ...], desired: Any, *, required: bool = False) -> None:
        """Claim one value. A required value is never released: if it vanished or changed, it is written back."""
        self._record_existing_containers(keys[:-1])
        key = json.dumps(list(keys))
        self.wanted.add(key)
        live = self.get(keys)
        if required:
            self.required.add(key)
            self.released.discard(key)
            if live is not _MISSING and key not in self.prior_values and key not in self.replaced_values:
                self.replaced_values[key] = copy.deepcopy(live)
            if not _same(live, desired):
                self.editor.replace(keys, desired)
                if live is not _MISSING and not (key in self.prior_values and _same(live, self.prior_values[key])):
                    self.note(keys, "was changed, so the harness wrote its entry back")
            self.values[key] = desired
            return
        if key in self.prior_values:
            if _same(live, self.prior_values[key]):
                if not _same(live, desired):
                    self.editor.replace(keys, desired)
                self.values[key] = desired
                return
            self.released.add(key)
            self.note(keys, "changed outside the harness, so the harness no longer manages it")
            return
        if key in self.released:
            if not _same(live, desired):
                self.note(keys, "you manage this setting; the harness value was not applied")
            return
        if live is _MISSING:
            self.editor.replace(keys, desired)
            self.values[key] = desired
        elif not _same(live, desired):
            self.note(keys, "already set to a different value; the harness value was not applied")

    def array(self, keys: tuple[str, ...], desired: list[Any], *, enforced: list[Any] | None = None,
              enforced_as: tuple[str, str] = ("push guard", "remove merge_guard from bindings.json to turn the guard off"),
              ) -> None:
        """Claim desired items; an item in enforced is added back whenever it is missing.

        enforced_as names what such an item is and how to stop it, for the note."""
        self._record_existing_containers(keys)
        key = json.dumps(list(keys))
        enforced = enforced or []
        self.wanted.add(key)
        live = self.get(keys)
        if live is not _MISSING and not isinstance(live, list):
            raise BindingError(f"existing {_shown(keys)} in {self.path} must be an array")
        prior = self.prior_items.get(key, [])
        prior_pre = self.prior_preexisting.get(key, [])
        prior_enf = self.prior_enforced.get(key, [])
        prior_released = set(self.released)
        kept_unknown: list[Any] = []
        for item in prior:
            if any(_same(item, prev) for prev in prior_pre):
                continue
            if not any(_same(item, wanted) for wanted in desired):
                if any(_same(item, rule) for rule in prior_enf) and not self.has_preexisting_info:
                    present_now = self.get(keys)
                    if isinstance(present_now, list) and any(_same(item, existing) for existing in present_now):
                        self.note(keys, "enforced item may have existed before install (older record); kept")
                        kept_unknown.append(item)
                    continue
                self._drop(keys, item)
        present = self.get(keys)
        present = [] if present is _MISSING else present
        claimed, missing, preexisting = [], [], []
        for item in desired:
            mark = f"item:{key}:{json.dumps(item, sort_keys=True)}"
            ours = any(_same(item, earlier) for earlier in prior)
            was_pre = any(_same(item, prev) for prev in prior_pre)
            if any(_same(item, existing) for existing in present):
                if ours or any(_same(item, rule) for rule in enforced):
                    self.released.discard(mark)
                    claimed.append(item)
                    if not ours or was_pre:
                        preexisting.append(item)
            elif any(_same(item, rule) for rule in enforced):
                self.released.discard(mark)
                missing.append(item)
                claimed.append(item)
                if ours and not was_pre:
                    self._record_drifted(key, item)
                if ours or mark in prior_released:
                    self.note(keys, f"{enforced_as[0]} {json.dumps(item)} was missing and was added back; "
                                    f"{enforced_as[1]}")
            elif ours:
                self.released.add(mark)
                if not was_pre and self._looks_drifted_hook(keys, item, present):
                    self._record_drifted(key, item)
                self.note(keys, f"you removed {json.dumps(item)}, so the harness no longer adds it")
            elif mark in self.released:
                self.note(keys, f"you removed {json.dumps(item)}; it was not added again")
            else:
                missing.append(item)
                claimed.append(item)

        if missing:
            self.editor.array(keys, missing)
        if kept_unknown:
            claimed.extend(item for item in kept_unknown if not any(_same(item, existing) for existing in claimed))
        if claimed:
            self.items[key] = claimed
        kept = [item for item in claimed if any(_same(item, rule) for rule in enforced)
                or any(_same(item, rule) for rule in kept_unknown)]
        if kept:
            self.enforced[key] = kept
        pre_kept = [item for item in preexisting if any(_same(item, rule) for rule in enforced)]
        if pre_kept:
            self.preexisting[key] = pre_kept

    def _record_drifted(self, key: str, item: Any) -> None:
        drifted = self.drifted_items.setdefault(key, [])
        if not any(_same(item, recorded) for recorded in drifted):
            drifted.append(copy.deepcopy(item))

    def _looks_drifted_hook(self, keys: tuple[str, ...], item: Any, present: list[Any]) -> bool:
        if not keys or keys[0] != "hooks":
            return False
        refs = _hook_script_refs(item)
        if not refs:
            return False
        for existing in present:
            other_refs = _hook_script_refs(existing)
            if refs & other_refs:
                return True
        return False

    def _drop(self, keys: tuple[str, ...], item: Any) -> None:
        live = self.get(keys)
        if isinstance(live, list):
            index = next((i for i, existing in enumerate(live) if _same(existing, item)), None)
            if index is not None:
                self.editor.remove_item(keys, index)

    def finish(self, route: str, *, uninstall: bool = False) -> Mutation:
        if uninstall and self.basis is None:
            if any(self.prior_claims.get(kind) for kind in ("values", "items", "blocks")):
                self.kept.append({"path": str(self.path), "reason": "already removed"})
            claims = {"values": {}, "items": {}, "blocks": {}, "released": []}
            return Mutation(self.path, (route,), content=None, basis=None, claims=claims, fmt="json",
                            notes=tuple(self.notes), kept=tuple(self.kept))
        removed_any = False
        for key, prior in self.prior_values.items():
            if key not in self.wanted:
                keys = tuple(json.loads(key))
                live = self.get(keys)
                if _same(live, prior):
                    restore_value = self.replaced_values.get(key, _MISSING)
                    if (restore_value is _MISSING and key in self.prior_required
                            and self.prior_origin is not None
                            and "replaced_values" not in self.prior_origin
                            and self.prior_origin.get("before", {}).get("kind") == "file"):
                        restore_value = _read_origin_value(self.prior_origin, keys, self.path)
                    if restore_value is not _MISSING:
                        self.editor.replace(keys, copy.deepcopy(restore_value))
                    else:
                        self.editor.remove(keys)
                        if self.prior_origin is not None:
                            if uninstall:
                                self._prune_empty_parents(keys[:-1])
                            else:
                                self._record_created_containers(keys[:-1])
                    removed_any = True
                elif uninstall and live is not _MISSING:
                    self.kept.append({"path": str(self.path), "reason": f"{_shown(keys)} changed since install"})
        has_preexisting_info = self.has_preexisting_info
        for key, prior in self.prior_items.items():
            if key not in self.wanted:
                keys = tuple(json.loads(key))
                live = self.get(keys)
                if live is _MISSING:
                    continue
                if not isinstance(live, list):
                    if uninstall:
                        self.kept.append({"path": str(self.path), "reason": f"{_shown(keys)} is no longer an array"})
                    continue
                enforced_items = self.prior_enforced.get(key, [])
                preexisting_items = self.prior_preexisting.get(key, [])
                removed_from_array = False
                for item in prior:
                    mark = f"item:{key}:{json.dumps(item, sort_keys=True)}"
                    is_enforced = any(_same(item, rule) for rule in enforced_items)
                    is_preexisting = any(_same(item, rule) for rule in preexisting_items)
                    live = self.get(keys)
                    index = next((i for i, existing in enumerate(live) if _same(existing, item)), None)
                    if is_preexisting:
                        if uninstall and index is not None:
                            self.kept.append({"path": str(self.path),
                                              "reason": f"{_shown(keys)} item existed before install"})
                        continue
                    if is_enforced and not has_preexisting_info:
                        if index is not None:
                            if uninstall:
                                self.kept.append({
                                    "path": str(self.path),
                                    "reason": f"{_shown(keys)} enforced item may have existed before install (older record)",
                                })
                            else:
                                self.note(keys, "enforced item may have existed before install (older record); kept")
                        continue
                    if index is not None:
                        self.editor.remove_item(keys, index)
                        removed_any = True
                        removed_from_array = True
                    elif mark not in self.released:
                        if uninstall:
                            self.kept.append({
                                "path": str(self.path),
                                "reason": f"{_shown(keys)} entry no longer matches since install (edited or removed)",
                            })
                        else:
                            self._record_drifted(key, item)
                if (removed_from_array and not self.get(keys)
                        and self.prior_origin is not None and key not in self.existing_containers
                        and not self.editor.has_comments(keys)):
                    if uninstall:
                        self.editor.remove(keys)
                        self._prune_empty_parents(keys[:-1])
                    else:
                        self._record_created_containers(keys)
        if uninstall and self.prior_origin is not None and self.created_containers:
            if self._prune_created_containers():
                removed_any = True
        if uninstall:
            for key, drifted in self.drifted_items.items():
                if drifted:
                    keys = tuple(json.loads(key))
                    self.kept.append({
                        "path": str(self.path),
                        "reason": f"{_shown(keys)} entry no longer matches since install (edited or removed before reinstall)",
                    })
        # A release lasts as long as the file stays bound, even if one field is briefly unbound.
        released = sorted(self.released) if self.wanted else []
        claims = {"values": self.values, "items": self.items, "blocks": {}, "released": released}
        if self.required:
            claims["required"] = sorted(self.required)
        if self.enforced:
            claims["enforced"] = self.enforced
            if self.has_preexisting_info:
                claims["preexisting"] = self.preexisting
        if uninstall:
            if self.prior_origin is not None:
                before = self.prior_origin.get("before", {"kind": "missing"})
                if before["kind"] == "missing":
                    if (removed_any or self.prior_record is None) and not self.editor.data:
                        if _can_delete_created(self.prior_origin, self.basis):
                            content_bytes = None
                        else:
                            content_bytes = self.editor.render().encode("utf-8") if self.editor.changed else self.basis
                            self.kept.append({
                                "path": str(self.path),
                                "reason": "file changed since install; harness entries removed and file kept",
                            })
                    elif self.editor.changed:
                        content_bytes = self.editor.render().encode("utf-8")
                    else:
                        content_bytes = self.basis
                else:
                    before_bytes = base64.b64decode(before["data"])
                    if self.editor.changed:
                        rendered = self.editor.render()
                        if before_bytes == b"" and not self.editor.data and not self.user_modified:
                            content_bytes = before_bytes
                        elif (before_bytes != b"" and not self.user_modified
                              and _same_json_bytes_meaning(
                                  rendered, before_bytes.decode("utf-8"), strict=self.editor.strict)):
                            content_bytes = before_bytes
                        else:
                            content_bytes = rendered.encode("utf-8")
                    elif self.prior_record is None and self.basis is not None and not self.user_modified:
                        if before_bytes == b"" and not self.editor.data:
                            content_bytes = before_bytes
                        elif (before_bytes != b""
                              and "written_sha256" in self.prior_origin
                              and _sha256(self.basis) == self.prior_origin["written_sha256"]
                              and _same_json_bytes_meaning(
                                  self.live, before_bytes.decode("utf-8"), strict=self.editor.strict)):
                            content_bytes = before_bytes
                        else:
                            content_bytes = self.basis
                    else:
                        content_bytes = self.basis
            else:
                if removed_any and not self.editor.data:
                    self.kept.append({"path": str(self.path), "reason": "no pre-install record; keeping empty file"})
                content_bytes = self.editor.render().encode("utf-8") if self.editor.changed else self.basis
            return Mutation(self.path, (route,), content=content_bytes, basis=self.basis, claims=claims,
                            fmt="json", notes=tuple(self.notes), kept=tuple(self.kept))
        content = None if self.basis is None and not self.editor.changed else self.editor.render()
        content_bytes = None if content is None else content.encode("utf-8")
        origin = None
        if self.prior_origin is not None:
            origin = copy.deepcopy(self.prior_origin)
        elif self.prior_record is None and (self.basis is not None or self.editor.changed):
            origin = {"existed": self.basis is not None, "before": _origin_snapshot(self.path, self.basis)}
        if origin is not None:
            origin["existing_containers"] = sorted(self.existing_containers)
            if self.created_containers:
                origin["created_containers"] = sorted(self.created_containers)
            if self.replaced_values:
                origin["replaced_values"] = self.replaced_values
            if self.drifted_items:
                origin["drifted_items"] = self.drifted_items
            if self.user_modified:
                origin["user_modified"] = True
            elif content_bytes is not None:
                origin["written_sha256"] = _sha256(content_bytes)
                origin.pop("user_modified", None)
        return Mutation(self.path, (route,), content=content_bytes,
                        basis=self.basis, claims=claims, fmt="json", notes=tuple(self.notes), origin=origin)


def _same_lines(live: str | None, recorded: str) -> bool:
    """A block is unchanged when only its line endings differ (an editor on Windows rewrites them as CRLF)."""
    return live is not None and live.replace("\r\n", "\n") == recorded.replace("\r\n", "\n")


class _TextClaims:
    """Marked blocks the installer owns in a text file it shares with the user."""

    def __init__(
        self, path: Path, previous: dict[str, dict[str, Any]],
        retired_origins: dict[str, dict[str, Any]] | None = None,
    ):
        record = previous.get(str(path))
        prior = _prior_claims(path, previous)
        self.path = path
        self.live = _read(path)
        self.basis = self.live.encode("utf-8") if path.exists() else None
        self.text = self.live
        self.newline = "\r\n" if "\r\n" in self.live else "\n"
        self.prior_record = record
        self.prior: dict[str, str] = dict(prior.get("blocks", {}))
        self.prior_origin: dict[str, Any] | None = (
            copy.deepcopy(record["origin"]) if record and "origin" in record
            else _retired_origin(path, retired_origins)
        )
        self.block_separators: dict[str, str] = (
            dict(self.prior_origin.get("block_separators", {})) if self.prior_origin else {}
        )
        self.user_modified: bool = _check_user_modified(self.prior_origin, self.basis)
        self.released = set(prior.get("released", []))
        self.blocks: dict[str, str] = {}
        self.required: set[str] = set()
        self.wanted: set[str] = set()
        self.notes: list[str] = []
        self.kept: list[dict[str, str]] = []

    def user_text(self) -> str:
        """The live text without the installer's own unchanged blocks."""
        text = self.live
        for start, body in self.prior.items():
            head, live_body, tail = split_block(text, start, start.replace("BEGIN", "END", 1))
            if _same_lines(live_body, body):
                text = self._joined(head, tail, start=start)
        return text

    def _joined(self, head: str, tail: str, *, start: str | None = None) -> str:
        if not tail and start is not None and start in self.block_separators:
            sep = self.block_separators[start]
            return head[:-len(sep)] if sep and head.endswith(sep) else head
        if tail and head.endswith(self.newline * 2):
            return head + tail
        if not tail and head.endswith(self.newline * 2):
            return head[:-len(self.newline)]
        return head + tail

    def block(self, start: str, end: str, lines: list[str] | None, *, top: bool, required: bool = False) -> None:
        """A required block is written back whenever it is missing or edited. Lines a program or the user put inside it
        move below it unchanged and in order, so removing the block later keeps them."""
        self.wanted.add(start)
        mark = f"block:{start}"
        body = None if lines is None else "".join(line + self.newline for line in lines)
        head, live_body, tail = split_block(self.text, start, end)
        prior = self.prior.get(start)
        if required and body is not None:
            self.required.add(start)
            self.released.discard(mark)
            if live_body is not None:
                ours = {line.strip() for line in [*lines[1:], *(prior or "").splitlines()[1:]]}
                added = [line for line in live_body.splitlines() if line.strip() not in ours]
                if any(line.strip() not in ("", lines[0]) for line in added):
                    tail = "".join(line + self.newline for line in added) + tail
            prior = live_body
        if live_body is not None:
            if prior is not None and _same_lines(live_body, prior):
                if body is None:
                    self.text = self._joined(head, tail, start=start)
                    self.block_separators.pop(start, None)
                    return
                managed = start + self.newline + body + end + self.newline
                self.text = managed + self._joined(head, tail, start=start) if top else head + managed + tail
                self.blocks[start] = body
                return
            if prior is not None:
                self.released.add(mark)
                self.notes.append(f"{self.path}: text inside the {start!r} block was edited, "
                                  "so the harness no longer manages that block")
                return
            if mark in self.released:
                if body is not None and live_body != body:
                    self.notes.append(f"{self.path}: you manage the {start!r} block; the harness version was not applied")
                return
            raise BindingError(f"an agent-harness block exists in {self.path} without a matching ownership record")
        if prior is not None:
            self.released.add(mark)
        if mark in self.released:
            if body is not None:
                self.notes.append(f"{self.path}: the {start!r} block was removed, so the harness no longer adds it")
            return
        if body is None:
            return
        managed = start + self.newline + body + end + self.newline
        if top:
            self.text = managed + self.text
        else:
            text = self.text
            sep = ""
            if text and not text.endswith(("\n", "\r")):
                sep += self.newline
            if text and not (text + sep).endswith(self.newline * 2):
                sep += self.newline
            self.text = text + sep + managed
            self.block_separators[start] = sep
        self.blocks[start] = body

    def _restore_text_bytes(self, before_bytes: bytes) -> bytes:
        before_text = before_bytes.decode("utf-8")
        if (
            self.text == before_text
            or (not before_text.endswith(("\n", "\r"))
                and self.text.endswith(self.newline)
                and self.text[:-len(self.newline)] == before_text)
            or (before_text.endswith(self.newline * 2)
                and self.text + self.newline == before_text)
        ):
            return before_bytes
        return self.text.encode("utf-8")

    def finish(self, route: str, *, uninstall: bool = False) -> Mutation:
        if uninstall and self.basis is None:
            if self.prior:
                self.kept.append({"path": str(self.path), "reason": "already removed"})
            claims = {"values": {}, "items": {}, "blocks": {}, "released": []}
            return Mutation(self.path, (route,), content=None, basis=None, claims=claims, fmt="text",
                            notes=tuple(self.notes), kept=tuple(self.kept))
        removed_any = False
        for start, body in self.prior.items():
            if start not in self.wanted:
                head, live_body, tail = split_block(self.text, start, start.replace("BEGIN", "END", 1))
                if live_body is None:
                    continue
                if _same_lines(live_body, body):
                    self.text = self._joined(head, tail, start=start)
                    self.block_separators.pop(start, None)
                    removed_any = True
                elif uninstall:
                    self.kept.append({"path": str(self.path), "reason": f"block {start!r} edited since install"})
        released = sorted(self.released) if self.wanted else []
        claims = {"values": {}, "items": {}, "blocks": self.blocks, "released": released}
        if self.required:
            claims["required"] = sorted(self.required)
        for body in self.prior.values():
            if self.path.suffix == ".toml" and not _parses(body):
                raise BindingError(f"a recorded agent-harness block in {self.path} is not plain TOML settings, "
                                   "so its ownership is unclear; remove the marker lines or the block yourself")
        if self.path.suffix == ".toml":
            _check_toml_meaning(self.path, self.live, self.text, (*self.prior.values(), *self.blocks.values()),
                                self.blocks.values())
        if uninstall:
            if removed_any:
                if self.prior_origin is not None:
                    before = self.prior_origin.get("before", {"kind": "missing"})
                    if before["kind"] == "missing":
                        content_bytes = None if not self.text else self.text.encode("utf-8")
                    else:
                        content_bytes = self._restore_text_bytes(base64.b64decode(before["data"]))
                else:
                    if not self.text:
                        self.kept.append({"path": str(self.path),
                                          "reason": "no pre-install record; keeping empty file"})
                        content_bytes = b""
                    else:
                        content_bytes = self.text.encode("utf-8")
            elif self.prior_record is None and self.prior_origin is not None and self.basis is not None:
                before = self.prior_origin.get("before", {"kind": "missing"})
                if before["kind"] == "missing":
                    if not self.text and _can_delete_created(self.prior_origin, self.basis):
                        content_bytes = None
                    else:
                        content_bytes = self.basis
                        if not self.text or self.user_modified:
                            self.kept.append({
                                "path": str(self.path),
                                "reason": "file changed since install; harness entries removed and file kept",
                            })
                else:
                    before_bytes = base64.b64decode(before["data"])
                    content_bytes = self._restore_text_bytes(before_bytes) if not self.user_modified else self.basis
            else:
                content_bytes = self.basis
            return Mutation(self.path, (route,), content=content_bytes, basis=self.basis, claims=claims,
                            fmt="text", notes=tuple(self.notes), kept=tuple(self.kept))
        content = None if self.basis is None and not self.text else self.text.encode("utf-8")
        origin = None
        if self.prior_origin is not None:
            origin = copy.deepcopy(self.prior_origin)
        elif self.prior_record is None and (self.basis is not None or self.text):
            origin = {"existed": self.basis is not None, "before": _origin_snapshot(self.path, self.basis)}
        if origin is not None:
            if self.block_separators:
                origin["block_separators"] = dict(self.block_separators)
            else:
                origin.pop("block_separators", None)
            if self.user_modified:
                origin["user_modified"] = True
            elif content is not None:
                origin["written_sha256"] = _sha256(content)
                origin.pop("user_modified", None)
        return Mutation(self.path, (route,), content=content,
                        basis=self.basis, claims=claims, fmt="text", notes=tuple(self.notes), origin=origin)


def _parses(text: str) -> bool:
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return False
    return True


def _leaves(data: Any, prefix: tuple[str, ...] = ()) -> dict[tuple[str, ...], Any]:
    if not isinstance(data, dict) or not data and prefix:
        return {prefix: data}
    result: dict[tuple[str, ...], Any] = {}
    for key, value in data.items():
        result.update(_leaves(value, (*prefix, key)))
    return result


def _check_toml_meaning(path: Path, before: str, after: str, harness_bodies: Any, written: Any) -> None:
    """Refuse a change that would move, alter or drop any setting the harness does not own."""
    try:
        old, new = _leaves(tomllib.loads(before)), _leaves(tomllib.loads(after))
        harness = {key for body in harness_bodies for key in _leaves(tomllib.loads(body))}
        wanted = {key: value for body in written for key, value in _leaves(tomllib.loads(body)).items()}
    except tomllib.TOMLDecodeError as error:
        raise BindingError(f"the harness settings would make {path} invalid TOML") from error
    yours = lambda leaves: {key: value for key, value in leaves.items() if key not in harness}
    if yours(old) != yours(new) or any(new.get(key) != value for key, value in wanted.items()):
        raise BindingError(f"updating the harness block would change the meaning of your settings in {path}; "
                           "keep the agent-harness block at the very top with none of your lines inside or "
                           "directly under it, then run again")


TOOL_MARKETPLACE, TOOL_PLUGIN = "agent-harness-local", "agent-harness-tools"


def _tool_servers(revision: Path, provider: str) -> dict[str, dict[str, Any]]:
    """The shared tool servers for one app."""
    catalogue = json.loads((revision / "config" / "tool-servers.json").read_text(encoding="utf-8"))["servers"]
    servers = {}
    for name, server in catalogue.items():
        if provider not in server["apps"]:
            continue
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", name):
            raise BindingError(f"unsupported tool server name {name!r}")
        servers[name] = {"url": server["url"]}
    return servers


def _claude_tool_plugin(state: Path, route_id: str, servers: dict[str, dict[str, Any]]) -> list[Mutation]:
    root = state / "claude-plugins"
    marketplace = {"name": TOOL_MARKETPLACE, "owner": {"name": "agent-harness"},
                   "description": "Tool servers shared by every agent on this machine",
                   "plugins": [{"name": TOOL_PLUGIN, "source": f"./plugins/{TOOL_PLUGIN}"}]}
    plugin = {"name": TOOL_PLUGIN, "description": "Tool servers shared by every agent on this machine"}
    rendered = {name: {"type": "http", "url": spec["url"]}
                for name, spec in servers.items()}
    package = root / "plugins" / TOOL_PLUGIN
    return [
        _text(root / ".claude-plugin" / "marketplace.json", route_id, json.dumps(marketplace, indent=2) + "\n"),
        _text(package / ".claude-plugin" / "plugin.json", route_id, json.dumps(plugin, indent=2) + "\n"),
        _text(package / ".mcp.json", route_id, json.dumps({"mcpServers": rendered}, indent=2) + "\n"),
    ]


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    return "{ " + ", ".join(f"{key} = {_toml_value(item)}" for key, item in value.items()) + " }"


def _codex_tool_lines(existing: dict[str, Any], location: Path, servers: dict[str, dict[str, Any]],
                      notes: list[str]) -> list[str]:
    lines = []
    for name, spec in servers.items():
        if name in existing.get("mcp_servers", {}):
            notes.append(f"{location}: your own mcp_servers.{name} is kept; the harness version was not added")
            continue
        lines.extend(f"mcp_servers.{name}.{key} = {_toml_value(value)}" for key, value in spec.items())
    return lines


def _antigravity_tools(
    route: dict[str, Any], previous: dict[str, dict[str, Any]],
    servers: dict[str, dict[str, Any]],
    *, retired_origins: dict[str, dict[str, Any]] | None = None,
) -> Mutation:
    path = _absolute(route.get("tool_settings"), f"{route['id']} tool server settings")
    claims = _JsonClaims(path, previous, retired_origins)
    for name, spec in servers.items():
        claims.value(("mcpServers", name), {"serverUrl": spec["url"]})
    return claims.finish(route["id"])


# https://code.claude.com/docs/en/memory#choose-which-instruction-files-load
AGENTS_MD_OPTION = ("pluginConfigs", "cc-plugin-agents-md@builtin", "options", "instructionFiles")


def _claude_user_settings(path: Path) -> bool:
    """The harness sets the instruction-files option only in Claude's user settings; Claude ignores it in project files."""
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
    return path.resolve() == (home / "settings.json").resolve()

CODEX_BLOCK = ("# BEGIN agent-harness codex settings", "# END agent-harness codex settings")


def _provider_settings(
    route: dict[str, Any], live: Path, state: Path, previous: dict[str, dict[str, Any]],
    servers: dict[str, dict[str, Any]] | None = None,
    python: Path | None = None,
    guard: bool = False,
    retired_origins: dict[str, dict[str, Any]] | None = None,
) -> list[Mutation]:
    python = python or Path(sys.executable)
    if servers and route["provider"] not in ("claude", "codex"):
        servers = None
    extras.check_flags(route)
    if route["provider"] == "antigravity" and route_kind(route) == "t3":
        return []
    if "settings" not in route and "permission" not in route:
        if extras.wanted(route):
            raise BindingError(f"{route['id']} needs its observed settings file for helper settings")
        if servers:
            raise BindingError(f"{route['id']} needs its observed settings file for tool servers")
        return []
    route_id = route["id"]
    path = _absolute(route.get("settings"), f"{route_id} settings")
    config = route.get("permission")
    provider = route["provider"]
    if not (servers or (guard and provider == "claude") or extras.wanted(route) or isinstance(config, dict)):
        return []
    if provider == "codex":
        if not isinstance(config, dict) and not servers and not extras.wanted(route):
            raise BindingError(f"{route_id} has no verified native permission capability")
        return [_codex_settings(path, route_id, previous, config, servers or {},
                                route=route, live=live, python=python, retired_origins=retired_origins)]
    managed = provider == "claude" and (route.get("hooks") or route.get("helper_agents"))
    if not isinstance(config, dict) and not (provider == "claude" and config is None
                                             and (servers or managed or guard)):
        raise BindingError(f"{route_id} has no verified native permission capability")
    claims = _JsonClaims(path, previous, retired_origins)
    additions = []
    if provider == "claude":
        if config is not None:
            mode = config.get("mode")
            if mode not in ("auto", "default"):
                raise BindingError("record Claude Auto or its supervised default")
            disabled = claims.data.get("permissions", {})
            if mode == "auto" and isinstance(disabled, dict) and disabled.get("disableAutoMode") == "disable":
                raise BindingError("existing Claude settings disable Auto")
            claims.value(("permissions", "defaultMode"), mode)
        if guard:
            rules = merge_guard.claude_rules()
            claims.array(("permissions", "deny"), rules, enforced=rules)
        if _claude_user_settings(path):
            claims.value(AGENTS_MD_OPTION, "claude-md-and-agents-md")
        if servers:
            source = {"source": {"source": "directory", "path": str(state / "claude-plugins")}}
            claims.value(("extraKnownMarketplaces", TOOL_MARKETPLACE), source)
            claims.value(("enabledPlugins", f"{TOOL_PLUGIN}@{TOOL_MARKETPLACE}"), True)
            additions.extend(_claude_tool_plugin(state, route_id, servers))
        for event, entries in extras.claude_hook_entries(route, python, live).items():
            claims.array(("hooks", event), entries,
                         enforced=[entry for entry in entries if entry["matcher"] == extras.GUARD_MATCHER],
                         enforced_as=("guard hook", "set hooks to false on this route to turn the guard off"))
        explore = extras.claude_explore_agent(route, path, previous)
        if explore is not None:
            additions.append(_text(explore[0], route_id, explore[1]))
    elif provider == "antigravity":
        _antigravity_permissions(claims, config, live)
    additions.append(claims.finish(route_id))
    return additions


def _codex_settings(
    path: Path, route_id: str, previous: dict[str, dict[str, Any]],
    config: dict[str, Any] | None,
    servers: dict[str, dict[str, Any]] | None = None,
    *, route: dict[str, Any] | None = None, live: Path | None = None, python: Path | None = None,
    retired_origins: dict[str, dict[str, Any]] | None = None,
) -> Mutation:
    claims = _TextClaims(path, previous, retired_origins)
    try:
        existing = tomllib.loads(claims.user_text())
    except tomllib.TOMLDecodeError as error:
        raise BindingError(f"cannot preserve invalid Codex config {path}") from error
    lines: list[str] = []
    if isinstance(config, dict):
        permission_lines, notes = codex_permission_lines(existing, config)
        lines.extend(permission_lines)
        claims.notes.extend(f"{path}: {note}" for note in notes)
    user_text = claims.user_text()
    optional = _codex_tool_lines(existing, path, servers or {}, claims.notes)
    if route is not None and live is not None:
        optional.extend(extras.codex_lines(route, existing, path, python or Path(sys.executable), live,
                                           _toml_value, claims.notes))
    for line in optional:
        try:
            tomllib.loads(line + "\n" + user_text)
        except tomllib.TOMLDecodeError:
            claims.notes.append(f"{path}: your own table conflicts with the harness setting "
                                f"{line.split('=')[0].strip()}; it was not added")
        else:
            lines.append(line)
    claims.block(*CODEX_BLOCK, lines or None, top=True)
    return claims.finish(route_id)



def _t3_settings(
    route: dict[str, Any], previous: dict[str, dict[str, Any]],
    instructions: dict[Path, str], t3_instructions: dict[Path, list[str]],
    *, retired_origins: dict[str, dict[str, Any]] | None = None,
) -> list[Mutation]:
    if "t3_settings" not in route:
        return []
    route_id = route["id"]
    consumers = [route_id]
    path = _absolute(route["t3_settings"], f"{route_id} T3 server settings")
    editor = _JsonClaims(path, previous, retired_origins)
    editor.value(("defaultRuntimeMode",), "auto")
    editor.value(("requireConnectDeviceApproval",), True)
    if "t3_model_selection" in route:
        selection = route["t3_model_selection"]
        if (not isinstance(selection, dict) or not isinstance(selection.get("instanceId"), str)
                or not isinstance(selection.get("model"), str)
                or not isinstance(selection.get("options", []), (dict, list))):
            raise BindingError("record a resolved T3 model selection and its native options")
        options = selection.get("options", [])
        if isinstance(options, dict):
            options = [{"id": key, "value": value} for key, value in options.items()]
        if any(not isinstance(option, dict) or not isinstance(option.get("id"), str)
               or not isinstance(option.get("value"), (str, bool)) for option in options):
            raise BindingError("record supported native T3 model option selections")
        rendered_selection = dict(selection)
        if "options" in selection:
            rendered_selection["options"] = options
        editor.value(("defaultModelSelection",), rendered_selection)
    for instance, fields in route.get("t3_provider_bindings", {}).items():
        registered = editor.get(("providerInstances", instance))
        if registered is not _MISSING and not isinstance(registered, dict):
            raise BindingError(f"existing T3 provider instance {instance} must be an object")
        if (registered is _MISSING or "driver" not in registered) and instance not in {"codex", "claudeAgent"}:
            raise BindingError(f"T3 provider instance {instance} must be registered first")
        if instance in {"codex", "claudeAgent"}:
            # T3 supplies these default instances even when their settings are omitted.
            editor.value(("providerInstances", instance, "driver"), instance)
        observed = editor.get(("providerInstances", instance, "driver"))
        driver = instance if observed is _MISSING else observed
        arguments = None
        for field, value in fields.items():
            if field == "guidancePath":
                guidance_path = _absolute(value, "generated T3 guidance path")
                if driver != "codex" or guidance_path not in t3_instructions or guidance_path not in instructions:
                    raise BindingError("Codex guidance must name a generated T3 instruction binding")
                if "launchArgs" in fields:
                    raise BindingError("choose generated Codex guidance or explicit launchArgs")
                literal = json.dumps(instructions[guidance_path], ensure_ascii=False).replace("\x7f", r"\u007f")
                arguments = shlex.join(["-c", "developer_instructions=" + literal])
                consumers.extend(t3_instructions[guidance_path])
                continue
            if field == "launchArgs":
                if driver not in {"codex", "claudeAgent"}:
                    raise BindingError(f"T3 driver {driver} does not support launchArgs")
                if not isinstance(value, str) or "\x00" in value:
                    raise BindingError("T3 launch arguments must use the observed native string format")
                arguments = value
                continue
            if field not in {"binaryPath", "homePath", "shadowHomePath"}:
                raise BindingError(f"Unsupported managed T3 provider field {field}")
            target = _absolute(value, f"T3 {instance} {field}")
            editor.value(("providerInstances", instance, "config", field), str(target))
        if arguments is not None:
            editor.value(("providerInstances", instance, "config", "launchArgs"), arguments)
    return [replace(editor.finish(route_id), routes=tuple(dict.fromkeys(consumers)))]


def _owned_file(path: Path, routes: tuple[str, ...], content: str, previous: dict[str, dict[str, Any]],
                *, mode: int) -> Mutation:
    if (path.exists() or _is_link(path)) and str(path) not in previous:
        raise BindingError(f"{path} already exists but the harness did not create it; move it aside first")
    return Mutation(path, routes, content=content.encode("utf-8"), mode=mode)


def _codex_rules(route: dict[str, Any], previous: dict[str, dict[str, Any]]) -> Mutation:
    settings = _absolute(route["settings"], f"{route['id']} settings")
    path = settings.parent / "rules" / "agent-harness.rules"
    return _owned_file(path, (route["id"],), merge_guard.codex_rules(), previous, mode=0o644)


def _git_guard(
    guard: dict[str, Any], state: Path, previous: dict[str, dict[str, Any]],
    routes: tuple[str, ...],
    *, retired_origins: dict[str, dict[str, Any]] | None = None,
) -> list[Mutation]:
    """The pre-push guard files and the include block that enables them in the user's git config."""
    if "git_config" not in guard:
        return []
    config_path = _absolute(guard["git_config"], "git config file")
    mode = merge_guard.hook_mode(guard.get("git_hook"))
    base = state / "git-hooks"
    included = base / "gitconfig"
    claims = _TextClaims(config_path, previous, retired_origins)
    begin, end = merge_guard.GIT_CONFIG_BLOCK
    files: list[Mutation] = []
    if mode == "off":
        claims.notes.append(f"{config_path}: git is older than 2.54, so no git hook was installed; the tool "
                            "guard hooks and deny rules are the only push guard until git is upgraded")
        claims.block(begin, end, None, top=False)
    else:
        files.extend(_owned_file(path, routes, content, previous, mode=file_mode)
                     for path, content, file_mode in merge_guard.guard_files(base))
        claims.block(begin, end, ["[include]", f"\tpath = {merge_guard.quoted(included.as_posix())}"], top=False,
                     required=True)
    shared = claims.finish(routes[0])
    return [*files, replace(shared, routes=routes)]


def plan(
    revision_root: Path,
    binding_config: dict[str, Any],
    state_dir: Path,
    previous: dict[str, dict[str, Any]] | None = None,
    *,
    live_root: Path | None = None,
    uninstall: bool = False,
    retired_origins: dict[str, dict[str, Any]] | None = None,
) -> list[Mutation]:
    """Plan only routes already bound by host observation and validate shared targets."""
    state = _absolute(state_dir, "host state")
    previous = previous or {}
    retired_origins = retired_origins or {}
    routes = binding_config.get("routes", [])
    if not isinstance(routes, list):
        raise BindingError("provider route inventory must be a list")
    if not routes:
        if not uninstall:
            return []
        retired: list[Mutation] = []
        for location, record in previous.items():
            path = Path(location)
            if "claims" not in record:
                continue
            retiring = (
                _JsonClaims(path, previous, retired_origins) if record.get("format") == "json"
                else _TextClaims(path, previous, retired_origins)
            )
            route_id = record["routes"][0] if record.get("routes") else "uninstall"
            retired.append(replace(retiring.finish(route_id, uninstall=True), routes=tuple(record["routes"])))
        for location, record in retired_origins.items():
            if location in previous:
                continue
            path = Path(location)
            if not path.exists() and not path.is_symlink():
                continue
            retiring = (
                _JsonClaims(path, previous, retired_origins) if record.get("format") == "json"
                else _TextClaims(path, previous, retired_origins)
            )
            route_id = record["routes"][0] if record.get("routes") else "uninstall"
            retired.append(replace(retiring.finish(route_id, uninstall=True), routes=tuple(record.get("routes", []))))
        return retired
    revision = _absolute(revision_root, "staged source")
    release = None if live_root is None else _absolute(live_root, "release folder")
    # Shared files name the stable link, so a new release changes only where the link points.
    live = revision if release is None else state / "active"
    guard = binding_config.get("merge_guard")
    if guard is not None and (not isinstance(guard, dict) or not set(guard) <= {"git_config", "git_hook"}):
        raise BindingError("merge_guard accepts only git_config and git_hook")
    ids: set[str] = set()
    t3_instructions: dict[Path, list[str]] = {}
    full_policy_paths: set[Path] = set()
    for route in routes:
        if not isinstance(route, dict) or not isinstance(route.get("id"), str) or not route["id"]:
            raise BindingError("every observed provider route needs an ID")
        if route["id"] in ids or route.get("provider") not in PROVIDERS:
            raise BindingError(f"duplicate or unrecognized provider route {route['id']}")
        _check_route_evidence(route)
        if route.get("provider") == "antigravity" and guard is not None:
            _guard_hooks(route)
        ids.add(route["id"])
        if "instruction" in route and route_kind(route) == "t3":
            instruction_path = _absolute(route["instruction"], "T3 provider instruction path")
            t3_instructions.setdefault(instruction_path, []).append(route["id"])
    for route in routes:
        if "instruction" in route and (route_kind(route) != "t3" or route["provider"] == "antigravity"):
            full_policy_paths.add(_absolute(route["instruction"], f"{route['id']} instruction file"))
    policy = (revision / "policy" / "personal-policy.md").read_text(encoding="utf-8")
    python = _absolute(binding_config.get("python", sys.executable), "installer Python")
    instructions: dict[Path, str] = {}
    instruction_files: dict[Path, Mutation] = {}
    for route in routes:
        if "instruction" not in route:
            continue
        try:
            path = _absolute(route["instruction"], f"{route['id']} instruction file")
            if path not in instruction_files:
                dedicated = path in t3_instructions and path not in full_policy_paths
                if dedicated:
                    body = T3_POLICY.rstrip()
                else:
                    body = _policy(policy, live, state, binding_config, t3=path in t3_instructions)
                claims = _TextClaims(path, previous, retired_origins)
                if dedicated and not path.exists():
                    claims.prior.pop(BEGIN, None)
                    claims.released.discard(f"block:{BEGIN}")
                claims.block(BEGIN, END, body.splitlines(), top=False)
                instruction_files[path] = claims.finish(route["id"])
                instructions[path] = claims.text
        except BindingError as error:
            raise BindingError(f"{route['id']}: {error}") from error
    merged: dict[Path, Mutation] = {}
    for route in routes:
        route_id = route["id"]
        assignments = []
        try:
            if "instruction" in route:
                path = _absolute(route["instruction"], f"{route_id} instruction file")
                assignments.append(replace(instruction_files[path], routes=(route_id,)))
            tools = route.get("tool_servers", False)
            if not isinstance(tools, bool):
                raise BindingError("tool_servers must be true or false")
            servers = _tool_servers(revision, route["provider"]) if tools else None
            if tools and route["provider"] == "antigravity":
                assignments.append(_antigravity_tools(route, previous, servers, retired_origins=retired_origins))
            elif tools and route["provider"] not in ("claude", "codex"):
                raise BindingError(f"{route['provider']} has no tool server binding")
            assignments.extend(_provider_settings(route, live, state, previous, servers=servers, python=python,
                                                  guard=guard is not None, retired_origins=retired_origins))
            if guard is not None and route["provider"] == "codex" and "settings" in route:
                assignments.append(_codex_rules(route, previous))
            assignments.extend(_t3_settings(route, previous, instructions, t3_instructions,
                                            retired_origins=retired_origins))
            if guard is not None and route["provider"] == "antigravity":
                command = extras.script_command(python, live, "guard_commands.py", cmd_exe=os.name == "nt")
                assignments.extend(_antigravity_guard(route, previous, command, retired_origins=retired_origins))
            assignments.extend(_discovery(revision, live, route, previous))
        except BindingError as error:
            raise BindingError(f"{route_id}: {error}") from error
        for mutation in assignments:
            existing = merged.get(mutation.path)
            if existing is None:
                merged[mutation.path] = mutation
                continue
            if replace(existing, routes=mutation.routes) != mutation:
                raise BindingError(f"routes disagree about their shared binding at {mutation.path}")
            merged[mutation.path] = replace(existing, routes=(*existing.routes, route_id))
    if guard is not None:
        for mutation in _git_guard(guard, state, previous, tuple(sorted(ids)), retired_origins=retired_origins):
            if mutation.path in merged:
                raise BindingError(f"routes disagree about their shared binding at {mutation.path}")
            merged[mutation.path] = mutation
    if release is not None:
        if (live.exists() or _is_link(live)) and str(live) not in previous:
            raise BindingError(f"{live} already exists but the harness did not create it; move it aside first")
        # Place the active link first so Windows directory junctions into it see existing targets.
        merged = {live: Mutation(live, tuple(sorted(ids)), link=release), **merged}
    for location, record in previous.items():
        path = Path(location)
        if "claims" not in record or path in merged:
            continue
        retiring = (
            _JsonClaims(path, previous, retired_origins) if record.get("format") == "json"
            else _TextClaims(path, previous, retired_origins)
        )
        merged[path] = replace(retiring.finish(record["routes"][0]), routes=tuple(record["routes"]))
    return list(merged.values())
