"""Remove only what the harness owns, restore changed files, and drop the state folder last."""

from __future__ import annotations

import base64
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for _entry in (str(ROOT), str(ROOT / "scripts")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from adapters.bindings import (  # noqa: E402
    _MISSING,
    _JsonClaims,
    _TextClaims,
    _check_toml_meaning,
    _parses,
    _same,
    _same_lines,
    _shown,
)
from adapters.settings import BindingError, JsonSettings, split_block  # noqa: E402
from transactions import Conflict, commit, load_json, locked, recover, snapshot  # noqa: E402


def _inside(location: str, folder: Path) -> bool:
    return Path(os.path.abspath(location)).is_relative_to(folder)


def _prune_empty_parents(editor: JsonSettings, parent_keys: tuple[str, ...]) -> None:
    while parent_keys:
        node = editor.data
        for part in parent_keys:
            if not isinstance(node, dict) or part not in node:
                return
            node = node[part]
        if isinstance(node, (dict, list)) and not node:
            editor.remove(parent_keys)
            parent_keys = parent_keys[:-1]
        else:
            break


def _retire_json(path: Path, location: str, record: dict, observed: dict, kept: list[dict]) -> dict:
    claims = _JsonClaims(path, {location: record})
    removed_any = False
    for key, prior_value in claims.prior_values.items():
        keys = tuple(json.loads(key))
        live_value = claims.get(keys)
        if _same(live_value, prior_value):
            claims.editor.remove(keys)
            _prune_empty_parents(claims.editor, keys[:-1])
            removed_any = True
        elif live_value is not _MISSING:
            kept.append({"path": location, "reason": f"{_shown(keys)} changed since install"})
    for key, prior_items in claims.prior_items.items():
        keys = tuple(json.loads(key))
        live_value = claims.get(keys)
        if live_value is _MISSING:
            continue
        if not isinstance(live_value, list):
            kept.append({"path": location, "reason": f"{_shown(keys)} is no longer an array"})
            continue
        removed_from_array = False
        for item in prior_items:
            index = next((i for i, existing in enumerate(live_value) if _same(existing, item)), None)
            if index is not None:
                claims.editor.remove_item(keys, index)
                live_value = claims.get(keys)
                removed_any = True
                removed_from_array = True
        if removed_from_array and not claims.get(keys):
            claims.editor.remove(keys)
            _prune_empty_parents(claims.editor, keys[:-1])
    if removed_any and not claims.editor.data:
        return {"kind": "missing"}
    if claims.editor.changed:
        data = claims.editor.render().encode("utf-8")
        return {"kind": "file", "data": base64.b64encode(data).decode("ascii"), "mode": observed["mode"]}
    return observed


def _retire_text(path: Path, location: str, record: dict, observed: dict, kept: list[dict]) -> dict:
    claims = _TextClaims(path, {location: record})
    removed_any = False
    for start, body in claims.prior.items():
        end = start.replace("BEGIN", "END", 1)
        head, live_body, tail = split_block(claims.text, start, end)
        if live_body is None:
            continue
        if _same_lines(live_body, body):
            claims.text = claims._joined(head, tail)
            removed_any = True
        else:
            kept.append({"path": location, "reason": f"block {start!r} edited since install"})
    if path.suffix == ".toml":
        for body in claims.prior.values():
            if not _parses(body):
                raise BindingError(
                    f"a recorded agent-harness block in {path} is not plain TOML settings, "
                    "so its ownership is unclear; remove the marker lines or the block yourself"
                )
        if removed_any:
            _check_toml_meaning(path, claims.live, claims.text, claims.prior.values(), ())
    if removed_any:
        if not claims.text:
            return {"kind": "missing"}
        data = claims.text.encode("utf-8")
        return {"kind": "file", "data": base64.b64encode(data).decode("ascii"), "mode": observed["mode"]}
    return observed


def plan_uninstall(state: Path, installation: dict) -> tuple[dict, dict, list[dict], list[str], bool]:
    """Compute (changes, result_record, kept, notes, remove_state_dir) without modifying disk."""
    owned = installation.get("owned", {})
    prior = installation.get("previous")
    is_first_install = bool(prior and not prior.get("owned") and prior.get("revision") is None)
    prior_changes = prior.get("changes", {}) if is_first_install else {}

    changes: dict[str, dict] = {}
    remaining_owned: dict[str, dict] = {}
    kept: list[dict] = []
    notes: list[str] = []

    for location, record in owned.items():
        path = Path(location)
        try:
            observed = snapshot(path)
        except Conflict as error:
            kept.append({"path": location, "reason": str(error)})
            remaining_owned[location] = record
            continue

        if "claims" not in record:
            if observed != record["current"]:
                reason = "already removed" if observed["kind"] == "missing" else "changed since install"
                kept.append({"path": location, "reason": reason})
                remaining_owned[location] = record
                continue
            if record["before"] != observed:
                changes[location] = {
                    "before": observed,
                    "current": record["before"],
                    "routes": list(record.get("routes", [])),
                }
            continue

        prior_change = prior_changes.get(location)
        if prior_change is not None and observed == prior_change["current"]:
            if prior_change["before"] != observed:
                changes[location] = {
                    "before": observed,
                    "current": prior_change["before"],
                    "routes": list(record.get("routes", [])),
                }
            continue

        if observed["kind"] == "missing":
            claims = record.get("claims", {})
            if any(claims.get(kind) for kind in ("values", "items", "blocks")):
                kept.append({"path": location, "reason": "already removed"})
            continue
        if observed["kind"] != "file":
            kept.append({"path": location, "reason": f"is {observed['kind']}, expected file"})
            remaining_owned[location] = record
            continue

        if record.get("format") == "json":
            proposed = _retire_json(path, location, record, observed, kept)
        else:
            proposed = _retire_text(path, location, record, observed, kept)
        if _inside(location, state) and any(
            entry["path"] == location and entry["reason"] != "already removed" for entry in kept
        ):
            remaining_owned[location] = record
        if proposed != observed:
            changes[location] = {
                "before": observed,
                "current": proposed,
                "routes": list(record.get("routes", [])),
            }

    kept_in_state = [entry["path"] for entry in kept if entry["reason"] != "already removed" and _inside(entry["path"], state)]
    remove_state = not kept_in_state
    if kept_in_state:
        notes.append(f"State folder kept because it holds edited owned path(s): {', '.join(kept_in_state)}")

    result = {
        "checkout": installation.get("checkout"),
        "revision": installation.get("revision"),
        "root": installation.get("root"),
        "routes": {} if not remaining_owned else installation.get("routes", {}),
        "owned": remaining_owned,
        "previous": None,
    }
    return changes, result, kept, notes, remove_state


def _stop_dirs(state: Path) -> set[Path]:
    stops = {Path.home().resolve(), state.resolve()}
    bindings = load_json(state / "bindings.json", {})
    if isinstance(bindings, dict):
        for route in bindings.get("routes", []):
            if not isinstance(route, dict):
                continue
            for key in ("instruction", "settings", "tool_settings", "t3_settings"):
                if isinstance(route.get(key), str):
                    stops.add(Path(route[key]).resolve().parent)
            if isinstance(route.get("skills"), str):
                stops.add(Path(route["skills"]).resolve())
        guard = bindings.get("merge_guard")
        if isinstance(guard, dict) and isinstance(guard.get("git_config"), str):
            stops.add(Path(guard["git_config"]).resolve().parent)
    return stops


def _prune_empty_dirs(changes: dict[str, dict], state: Path, stops: set[Path]) -> None:
    for location, change in changes.items():
        if change["current"]["kind"] != "missing" or change["before"]["kind"] == "missing":
            continue
        if _inside(location, state):
            continue
        parent = Path(location).parent
        while parent != parent.parent:
            if parent.is_symlink() or parent.resolve() in stops:
                break
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent


def _classify_report(changes: dict, installation: dict, kept: list[dict], notes: list[str],
                     state: Path, remove_state: bool, applied: bool) -> dict:
    owned = installation.get("owned", {})
    prior = installation.get("previous")
    is_first_install = bool(prior and not prior.get("owned") and prior.get("revision") is None)
    prior_changes = prior.get("changes", {}) if is_first_install else {}
    removed, restored, updated = [], [], []
    for location, change in changes.items():
        if change["current"]["kind"] == "missing":
            removed.append(location)
        elif "claims" not in owned.get(location, {}) or (
            location in prior_changes and change["before"] == prior_changes[location]["current"]
        ):
            restored.append(location)
        else:
            updated.append(location)
    return {
        "remove": removed,
        "restore": restored,
        "update": updated,
        "kept": kept,
        "remove_state_dir": str(state) if remove_state else None,
        "notes": notes,
        "applied": applied,
    }


def run(state: Path, apply: bool) -> int:
    pending_path = state / "pending.json"
    record_path = state / "installation.json"
    if not apply:
        if pending_path.exists():
            raise Conflict("An interrupted change is pending. Re-run with --apply at a quiet boundary.")
        if not record_path.exists():
            raise Conflict(f"No installation is recorded in {state}.")
        installation = load_json(record_path, {})
        changes, _, kept, notes, remove_state = plan_uninstall(state, installation)
        report = _classify_report(changes, installation, kept, notes, state, remove_state, applied=False)
        print(json.dumps(report, indent=2))
        return 0

    if not state.is_dir():
        raise Conflict(f"No installation is recorded in {state}.")

    notes: list[str] = []
    with locked(state):
        if pending_path.exists():
            if recover(state):
                notes.append("Recovered an interrupted change.")
        if not record_path.exists():
            raise Conflict(f"No installation is recorded in {state}.")
        installation = load_json(record_path, {})
        stops = _stop_dirs(state)
        changes, result, kept, plan_notes, remove_state = plan_uninstall(state, installation)
        notes.extend(plan_notes)
        commit(state, changes, result)
        _prune_empty_dirs(changes, state, stops)

    if remove_state:
        try:
            shutil.rmtree(state)
        except OSError as error:
            print(f"harness: could not remove state folder {state}: {error}", file=sys.stderr)
            return 1

    report = _classify_report(changes, installation, kept, notes, state, remove_state, applied=True)
    print(json.dumps(report, indent=2))
    return 0
