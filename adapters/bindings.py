"""Render provider bindings from host observations without writing live files."""

from __future__ import annotations

import json
import os
import re
import shlex
import stat
import sys
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from . import extras, merge_guard
from .settings import BindingError, JsonSettings, codex_permission_lines, split_block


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
    # the record format, notes about settings that were not applied, and entries kept during uninstall.
    basis: bytes | None = None
    claims: dict[str, Any] | None = None
    fmt: str | None = None
    notes: tuple[str, ...] = ()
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


def _antigravity_guard(route: dict[str, Any], previous: dict[str, dict[str, Any]], command: str) -> list[Mutation]:
    """The command guard as an Antigravity hook, which also runs in T3's Full access mode.

    https://antigravity.google/docs/hooks: global hooks live in ~/.gemini/config/hooks.json, plugins carry their own hooks.json.
    """
    route_id = route["id"]
    path = _guard_hooks(route)
    hook = {"PreToolUse": [{"matcher": "run_command", "hooks": [{"type": "command", "command": command, "timeout": 10}]}]}
    if route_kind(route) != "t3":
        claims, keys = _JsonClaims(path, previous), ("agent-harness-guard",)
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


def _item_mark(key: str, item: Any) -> str:
    return f"item:{key}:{json.dumps(item, sort_keys=True)}"


def _released_json_target(mark: str) -> tuple[bool, tuple[str, ...]] | None:
    if mark.startswith("item:"):
        rest = mark[len("item:"):]
        pos = rest.find("]:")
        return (True, tuple(json.loads(rest[:pos + 1]))) if pos != -1 else None
    if mark.startswith("block:"):
        return None
    return (False, tuple(json.loads(mark)))


def _prior_claims(path: Path, previous: dict[str, dict[str, Any]]) -> dict[str, Any]:
    record = previous.get(str(path))
    if record is None:
        return {}
    return record.get("claims", {})


class _JsonClaims:
    """Values and array items the installer owns in another program's JSON settings file."""

    def __init__(self, path: Path, previous: dict[str, dict[str, Any]]):
        prior = _prior_claims(path, previous)
        self.path = path
        self.live = _read(path)
        self.basis = self.live.encode("utf-8") if path.exists() else None
        self.editor = JsonSettings(self.live, path)
        self.prior_values: dict[str, Any] = dict(prior.get("values", {}))
        self.prior_items: dict[str, list[Any]] = {key: list(items) for key, items in prior.get("items", {}).items()}
        self.prior_required: set[str] = set(prior.get("required", []))
        self.prior_enforced: dict[str, list[Any]] = {key: list(items) for key, items in prior.get("enforced", {}).items()}
        self.prior_origins: dict[str, Any] = dict(prior.get("origins", {}))
        raw_containers = prior.get("containers", {})
        if isinstance(raw_containers, dict):
            self.prior_containers: dict[str, str | None] = dict(raw_containers)
        else:
            self.prior_containers = {key: None for key in raw_containers}
        self.prior_has_created = "created" in prior
        self.created: bool | None = (
            bool(prior["created"]) if self.prior_has_created else (None if str(path) in previous else (self.basis is None))
        )
        self.released = set(prior.get("released", []))
        self.values: dict[str, Any] = {}
        self.items: dict[str, list[Any]] = {}
        self.enforced: dict[str, list[Any]] = {}
        self.origins: dict[str, Any] = {}
        self.wanted: set[str] = set()
        self.required: set[str] = set()
        self.notes: list[str] = []
        self.kept: list[dict[str, str]] = []
        self._kept_keys: set[str] = set()

    def _add_kept(self, entry: str, reason: str) -> None:
        if entry not in self._kept_keys:
            self._kept_keys.add(entry)
            self.kept.append({"path": str(self.path), "entry": entry, "reason": reason})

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
        key = json.dumps(list(keys))
        self.wanted.add(key)
        live = self.get(keys)
        if required:
            self.required.add(key)
            self.released.discard(key)
            if key in self.prior_origins:
                self.origins[key] = self.prior_origins[key]
            elif key not in self.prior_values:
                self.origins[key] = "added" if live is _MISSING else {"prior": live}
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
        key = json.dumps(list(keys))
        enforced = enforced or []
        self.wanted.add(key)
        live = self.get(keys)
        if live is not _MISSING and not isinstance(live, list):
            raise BindingError(f"existing {_shown(keys)} in {self.path} must be an array")
        prior = self.prior_items.get(key, [])
        prior_enforced = self.prior_enforced.get(key, [])
        prior_released = set(self.released)
        for item in prior:
            if not any(_same(item, wanted) for wanted in desired):
                was_enforced = any(_same(item, rule) for rule in prior_enforced)
                if was_enforced and self.prior_origins.get(_item_mark(key, item)) != "added":
                    self.note(keys, f"kept {json.dumps(item)} because its pre-install ownership is preserved or unknown")
                    continue
                self._drop(keys, item)
        present = self.get(keys)
        present = [] if present is _MISSING else present
        claimed, missing = [], []
        for item in desired:
            mark = _item_mark(key, item)
            ours = any(_same(item, earlier) for earlier in prior)
            is_enforced = any(_same(item, rule) for rule in enforced)
            if any(_same(item, existing) for existing in present):
                if ours or is_enforced:
                    self.released.discard(mark)
                    claimed.append(item)
                    if is_enforced:
                        if mark in self.prior_origins:
                            self.origins[mark] = self.prior_origins[mark]
                        elif not ours:
                            self.origins[mark] = "user"
            elif is_enforced:
                self.released.discard(mark)
                missing.append(item)
                claimed.append(item)
                if mark in self.prior_origins:
                    self.origins[mark] = self.prior_origins[mark]
                elif not ours:
                    self.origins[mark] = "added"
                if ours or mark in prior_released:
                    self.note(keys, f"{enforced_as[0]} {json.dumps(item)} was missing and was added back; "
                                    f"{enforced_as[1]}")
            elif ours:
                self.released.add(mark)
                self.note(keys, f"you removed {json.dumps(item)}, so the harness no longer adds it")
            elif mark in self.released:
                self.note(keys, f"you removed {json.dumps(item)}; it was not added again")
            else:
                missing.append(item)
                claimed.append(item)

        if missing:
            self.editor.array(keys, missing)
        if claimed:
            self.items[key] = claimed
        kept = [item for item in claimed if any(_same(item, rule) for rule in enforced)]
        if kept:
            self.enforced[key] = kept

    def _drop(self, keys: tuple[str, ...], item: Any) -> None:
        live = self.get(keys)
        if isinstance(live, list):
            index = next((i for i, existing in enumerate(live) if _same(existing, item)), None)
            if index is not None:
                self.editor.remove_item(keys, index)

    def _safe_get(self, keys: tuple[str, ...]) -> Any:
        node: Any = self.editor.data
        for key in keys:
            if not isinstance(node, dict) or key not in node:
                return _MISSING
            node = node[key]
        return node

    def finish(self, route: str, *, prune_empty: bool = False) -> Mutation:
        getter = self._safe_get if prune_empty else self.get
        containers = {**self.prior_containers, **self.editor.created_containers}
        removed_keys: list[tuple[str, ...]] = []
        for key, prior in self.prior_values.items():
            if key not in self.wanted:
                keys = tuple(json.loads(key))
                live = getter(keys)
                if live is _MISSING:
                    continue
                if not _same(live, prior):
                    if prune_empty:
                        self._add_kept(_shown(keys), "value changed")
                    elif not self.wanted:
                        self.released.add(key)
                    continue
                if key in self.prior_required:
                    origin = self.prior_origins.get(key)
                    if origin == "added":
                        self.editor.remove(keys)
                        removed_keys.append(keys)
                    elif isinstance(origin, dict) and "prior" in origin:
                        if not _same(live, origin["prior"]):
                            self.editor.replace(keys, origin["prior"])
                        if prune_empty:
                            self._add_kept(_shown(keys), "existed before install (restored)")
                    elif prune_empty:
                        self._add_kept(_shown(keys), "enforced value from an older install record (pre-install state unknown)")
                else:
                    self.editor.remove(keys)
                    removed_keys.append(keys)
        for key, prior in self.prior_items.items():
            if key not in self.wanted:
                keys = tuple(json.loads(key))
                live_before = getter(keys)
                if live_before is _MISSING:
                    continue
                if not isinstance(live_before, list):
                    if prune_empty:
                        self._add_kept(_shown(keys), "changed from list")
                    continue
                prior_enforced = self.prior_enforced.get(key, [])
                for item in prior:
                    if not any(_same(item, existing) for existing in live_before):
                        continue
                    if any(_same(item, rule) for rule in prior_enforced):
                        origin = self.prior_origins.get(_item_mark(key, item))
                        if origin == "added":
                            self._drop(keys, item)
                            removed_keys.append(keys)
                        elif origin == "user":
                            if prune_empty:
                                self._add_kept(_shown(keys), "existed before install")
                        elif prune_empty:
                            self._add_kept(_shown(keys), "enforced item from an older install record (pre-install state unknown)")
                    else:
                        self._drop(keys, item)
                        removed_keys.append(keys)
                if prune_empty:
                    live_after = self._safe_get(keys)
                    if isinstance(live_after, list) and live_after:
                        if key in containers:
                            self._add_kept(_shown(keys), "contains your added or edited entries")
                        else:
                            missing = any(not any(_same(p, e) for e in live_before) for p in prior)
                            unmatched = any(not any(_same(p, e) for p in prior) for e in live_after)
                            if missing and unmatched:
                                self._add_kept(_shown(keys), "entry changed")
        if prune_empty:
            for mark in sorted(self.released):
                target = _released_json_target(mark)
                if target is None:
                    continue
                is_item, keys = target
                live = self._safe_get(keys)
                if (isinstance(live, list) and live) if is_item else (live is not _MISSING):
                    reason = "previously changed or released entry kept" if is_item else "previously changed entry kept"
                    self._add_kept(_shown(keys), reason)
            for key in sorted(containers, key=lambda raw: len(json.loads(raw)), reverse=True):
                keys = tuple(json.loads(key))
                live = self._safe_get(keys)
                if live is _MISSING:
                    continue
                expected = containers[key]
                shown = _shown(keys)
                if expected is None:
                    if live in ({}, []):
                        self._add_kept(shown, "container type unknown (older install record)")
                    continue
                if (expected == "object" and not isinstance(live, dict)) or (expected == "array" and not isinstance(live, list)):
                    self._add_kept(shown, f"changed from {expected}")
                    continue
                if live in ({}, []):
                    if self.editor.has_comments(keys):
                        self._add_kept(shown, "contains comments")
                    else:
                        self.editor.remove(keys)
                elif not any(item == shown or item.startswith(shown + ".") for item in self._kept_keys):
                    self._add_kept(shown, "contains your added or edited entries")
            if self.created is None:
                for keys in removed_keys:
                    for depth in range(len(keys), 0, -1):
                        parent = keys[:depth]
                        parent_key = json.dumps(list(parent))
                        if parent_key not in containers and self._safe_get(parent) in ({}, []):
                            self._add_kept(_shown(parent), "empty container kept (older install record does not show whether the harness created it)")
        surviving = {
            key: expected for key, expected in sorted(containers.items())
            if self._safe_get(tuple(json.loads(key))) is not _MISSING
        }
        if self.wanted:
            released = sorted(self.released)
        else:
            released = []
            for mark in sorted(self.released):
                target = _released_json_target(mark)
                if target is None:
                    continue
                is_item, keys = target
                live = self._safe_get(keys)
                if (isinstance(live, list) and live) if is_item else (live is not _MISSING):
                    released.append(mark)
        claims: dict[str, Any] = {"values": self.values, "items": self.items, "blocks": {}, "released": released}
        if self.required:
            claims["required"] = sorted(self.required)
        if self.enforced:
            claims["enforced"] = self.enforced
        if self.origins:
            claims["origins"] = self.origins
        if self.created is not None:
            claims["created"] = self.created
        if surviving:
            claims["containers"] = surviving
        if not self.wanted and not prune_empty and released:
            claims["retired"] = True
        if prune_empty and self.created is True and not self.editor.data and not self.editor.has_comments():
            return Mutation(self.path, (route,), content=None, basis=self.basis,
                            claims=claims, fmt="json", notes=tuple(self.notes), kept=tuple(self.kept))
        if prune_empty:
            if self.created is True and not self.kept:
                self._add_kept("file", "contains your content or comments")
            elif self.created is None and not self.editor.data and not self.editor.has_comments() and self.path.exists():
                self._add_kept("file", "empty file kept (older install record does not show whether the harness created it)")
        content = None if self.basis is None and not self.editor.changed else self.editor.render()
        return Mutation(self.path, (route,), content=None if content is None else content.encode("utf-8"),
                        basis=self.basis, claims=claims, fmt="json", notes=tuple(self.notes), kept=tuple(self.kept))


def _same_lines(live: str | None, recorded: str) -> bool:
    """A block is unchanged when only its line endings differ (an editor on Windows rewrites them as CRLF)."""
    return live is not None and live.replace("\r\n", "\n") == recorded.replace("\r\n", "\n")


class _TextClaims:
    """Marked blocks the installer owns in a text file it shares with the user."""

    def __init__(self, path: Path, previous: dict[str, dict[str, Any]]):
        prior = _prior_claims(path, previous)
        self.path = path
        self.live = _read(path)
        self.basis = self.live.encode("utf-8") if path.exists() else None
        self.text = self.live
        self.newline = "\r\n" if "\r\n" in self.live else "\n"
        self.prior: dict[str, str] = dict(prior.get("blocks", {}))
        self.prior_required: set[str] = set(prior.get("required", []))
        self.prior_origins: dict[str, Any] = dict(prior.get("origins", {}))
        self.created: bool | None = (
            bool(prior["created"]) if "created" in prior else (None if str(path) in previous else (self.basis is None))
        )
        self.released = set(prior.get("released", []))
        self.blocks: dict[str, str] = {}
        self.required: set[str] = set()
        self.origins: dict[str, Any] = {}
        self.wanted: set[str] = set()
        self.notes: list[str] = []
        self.kept: list[dict[str, str]] = []
        self._kept_keys: set[str] = set()

    def _add_kept(self, entry: str, reason: str) -> None:
        if entry not in self._kept_keys:
            self._kept_keys.add(entry)
            self.kept.append({"path": str(self.path), "entry": entry, "reason": reason})

    def user_text(self) -> str:
        """The live text without the installer's own unchanged blocks."""
        text = self.live
        for start, body in self.prior.items():
            head, live_body, tail = split_block(text, start, start.replace("BEGIN", "END", 1))
            if _same_lines(live_body, body):
                text = self._joined(head, tail)
        return text

    def _joined(self, head: str, tail: str) -> str:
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
            if mark in self.prior_origins:
                self.origins[mark] = self.prior_origins[mark]
            elif start not in self.prior:
                self.origins[mark] = "added" if live_body is None else {"prior": live_body}
            if live_body is not None:
                ours = {line.strip() for line in [*lines[1:], *(prior or "").splitlines()[1:]]}
                added = [line for line in live_body.splitlines() if line.strip() not in ours]
                if any(line.strip() not in ("", lines[0]) for line in added):
                    tail = "".join(line + self.newline for line in added) + tail
            prior = live_body
        if live_body is not None:
            if prior is not None and _same_lines(live_body, prior):
                if body is None:
                    self.text = self._joined(head, tail)
                    return
                managed = start + self.newline + body + end + self.newline
                self.text = managed + self._joined(head, tail) if top else head + managed + tail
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
            if text and not text.endswith(("\n", "\r")):
                text += self.newline
            if text and not text.endswith(self.newline * 2):
                text += self.newline
            self.text = text + managed
        self.blocks[start] = body

    def finish(self, route: str, *, prune_empty: bool = False) -> Mutation:
        for start, body in self.prior.items():
            if start not in self.wanted:
                end = start.replace("BEGIN", "END", 1)
                head, live_body, tail = split_block(self.text, start, end)
                if live_body is None:
                    continue
                if _same_lines(live_body, body):
                    if start in self.prior_required:
                        origin = self.prior_origins.get(f"block:{start}")
                        if origin == "added":
                            self.text = self._joined(head, tail)
                        elif isinstance(origin, dict) and "prior" in origin:
                            if not _same_lines(live_body, origin["prior"]):
                                self.text = head + start + self.newline + origin["prior"] + end + self.newline + tail
                            if prune_empty:
                                self._add_kept(start, "existed before install (restored)")
                        elif prune_empty:
                            self._add_kept(start, "enforced block from an older install record (pre-install state unknown)")
                    else:
                        self.text = self._joined(head, tail)
                elif prune_empty:
                    self._add_kept(start, "block edited")
                elif not self.wanted:
                    self.released.add(f"block:{start}")
        if prune_empty:
            for mark in sorted(self.released):
                if mark.startswith("block:"):
                    start = mark[len("block:"):]
                    _, live_body, _ = split_block(self.text, start, start.replace("BEGIN", "END", 1))
                    if live_body is not None:
                        self._add_kept(start, "previously edited block kept")
        if self.wanted:
            released = sorted(self.released)
        else:
            released = sorted(
                mark for mark in self.released
                if mark.startswith("block:") and split_block(
                    self.text, mark[len("block:"):], mark[len("block:"):].replace("BEGIN", "END", 1)
                )[1] is not None
            )
        claims: dict[str, Any] = {"values": {}, "items": {}, "blocks": self.blocks, "released": released}
        if self.required:
            claims["required"] = sorted(self.required)
        if self.origins:
            claims["origins"] = self.origins
        if self.created is not None:
            claims["created"] = self.created
        if not self.wanted and not prune_empty and released:
            claims["retired"] = True
        for body in self.prior.values():
            if self.path.suffix == ".toml" and not _parses(body):
                raise BindingError(f"a recorded agent-harness block in {self.path} is not plain TOML settings, "
                                   "so its ownership is unclear; remove the marker lines or the block yourself")
        if self.path.suffix == ".toml":
            _check_toml_meaning(self.path, self.live, self.text, (*self.prior.values(), *self.blocks.values()),
                                self.blocks.values())
        if prune_empty and self.created is True and not self.text.strip():
            return Mutation(self.path, (route,), content=None, basis=self.basis,
                            claims=claims, fmt="text", notes=tuple(self.notes), kept=tuple(self.kept))
        if prune_empty:
            if self.created is True and not self.kept:
                self._add_kept("file", "contains your content")
            elif self.created is None and not self.text.strip() and self.path.exists():
                self._add_kept("file", "empty file kept (older install record does not show whether the harness created it)")
        content = None if self.basis is None and not self.text else self.text.encode("utf-8")
        return Mutation(self.path, (route,), content=content,
                        basis=self.basis, claims=claims, fmt="text", notes=tuple(self.notes), kept=tuple(self.kept))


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


def _antigravity_tools(route: dict[str, Any], previous: dict[str, dict[str, Any]],
                       servers: dict[str, dict[str, Any]]) -> Mutation:
    path = _absolute(route.get("tool_settings"), f"{route['id']} tool server settings")
    claims = _JsonClaims(path, previous)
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
                                route=route, live=live, python=python)]
    managed = provider == "claude" and (route.get("hooks") or route.get("helper_agents"))
    if not isinstance(config, dict) and not (provider == "claude" and config is None
                                             and (servers or managed or guard)):
        raise BindingError(f"{route_id} has no verified native permission capability")
    claims = _JsonClaims(path, previous)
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
) -> Mutation:
    claims = _TextClaims(path, previous)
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
) -> list[Mutation]:
    if "t3_settings" not in route:
        return []
    route_id = route["id"]
    consumers = [route_id]
    path = _absolute(route["t3_settings"], f"{route_id} T3 server settings")
    editor = _JsonClaims(path, previous)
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


def _git_guard(guard: dict[str, Any], state: Path, previous: dict[str, dict[str, Any]],
               routes: tuple[str, ...]) -> list[Mutation]:
    """The pre-push guard files and the include block that enables them in the user's git config."""
    if "git_config" not in guard:
        return []
    config_path = _absolute(guard["git_config"], "git config file")
    mode = merge_guard.hook_mode(guard.get("git_hook"))
    base = state / "git-hooks"
    included = base / "gitconfig"
    claims = _TextClaims(config_path, previous)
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
    prune_empty: bool = False,
) -> list[Mutation]:
    """Plan only routes already bound by host observation and validate shared targets."""
    revision = _absolute(revision_root, "staged source")
    state = _absolute(state_dir, "host state")
    release = None if live_root is None else _absolute(live_root, "release folder")
    # Shared files name the stable link, so a new release changes only where the link points.
    live = revision if release is None else state / "active"
    previous = previous or {}
    guard = binding_config.get("merge_guard")
    if guard is not None and (not isinstance(guard, dict) or not set(guard) <= {"git_config", "git_hook"}):
        raise BindingError("merge_guard accepts only git_config and git_hook")
    routes = binding_config.get("routes", [])
    if not isinstance(routes, list):
        raise BindingError("provider route inventory must be a list")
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
    policy = (revision / "policy" / "personal-policy.md").read_text(encoding="utf-8") if routes else ""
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
                claims = _TextClaims(path, previous)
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
                assignments.append(_antigravity_tools(route, previous, servers))
            elif tools and route["provider"] not in ("claude", "codex"):
                raise BindingError(f"{route['provider']} has no tool server binding")
            assignments.extend(_provider_settings(route, live, state, previous, servers=servers, python=python,
                                                  guard=guard is not None))
            if guard is not None and route["provider"] == "codex" and "settings" in route:
                assignments.append(_codex_rules(route, previous))
            assignments.extend(_t3_settings(route, previous, instructions, t3_instructions))
            if guard is not None and route["provider"] == "antigravity":
                command = extras.script_command(python, live, "guard_commands.py", cmd_exe=os.name == "nt")
                assignments.extend(_antigravity_guard(route, previous, command))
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
    if guard is not None and routes:
        for mutation in _git_guard(guard, state, previous, tuple(sorted(ids))):
            if mutation.path in merged:
                raise BindingError(f"routes disagree about their shared binding at {mutation.path}")
            merged[mutation.path] = mutation
    if release is not None and routes:
        if (live.exists() or _is_link(live)) and str(live) not in previous:
            raise BindingError(f"{live} already exists but the harness did not create it; move it aside first")
        # Place the active link first so Windows directory junctions into it see existing targets.
        merged = {live: Mutation(live, tuple(sorted(ids)), link=release), **merged}
    for location, record in previous.items():
        path = Path(location)
        if "claims" not in record or path in merged:
            continue
        retiring = _JsonClaims(path, previous) if record.get("format") == "json" else _TextClaims(path, previous)
        merged[path] = replace(retiring.finish(record["routes"][0], prune_empty=prune_empty), routes=tuple(record["routes"]))
    return list(merged.values())
