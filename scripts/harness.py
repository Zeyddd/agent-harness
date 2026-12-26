#!/usr/bin/env python3
"""Install a committed harness revision and inspect its local skill catalogue."""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shlex
import subprocess
import sys
import tarfile
from pathlib import Path

import catalogue
from transactions import (
    PRIVATE_DIR_MODE, Conflict, _remove_entry, commit, differences, history, is_link,
    load_json, locked, previous_revision, recover, remove_empty_dirs, save_json, snapshot, staging_dir,
)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

LIVE_PATHS = ("LICENSE", "THIRD_PARTY_NOTICES.md", "adapters", "catalogue", "config", "policy", "scripts", "skills")
REVISION = re.compile(r"[0-9a-f]{40,64}")


def default_state() -> Path:
    user_home = Path.home()
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", user_home / "AppData" / "Local")) / "agent-harness"
    if sys.platform == "darwin":
        return user_home / "Library" / "Application Support" / "agent-harness"
    return Path(os.environ.get("XDG_STATE_HOME", user_home / ".local" / "state")) / "agent-harness"


def git(checkout: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(checkout), *args], check=True, stdout=subprocess.PIPE, text=True
    ).stdout.strip()


def head_commit(checkout: Path) -> str:
    revision = git(checkout, "rev-parse", "--verify", "--end-of-options", "HEAD^{commit}")
    if not REVISION.fullmatch(revision):
        raise Conflict("Git did not return a full commit ID.")
    return revision


def validate(root: Path) -> None:
    entries = catalogue.catalog_index(root)
    selection = load_json(root / "catalogue" / "selected-skills.json")
    counts = selection["counts"]
    if len(entries) != counts["total_selected"]:
        raise Conflict("The staged catalogue does not contain exactly the declared selected skills.")
    if set(selection["commonly_advertised"]) != {key for key, entry in entries.items() if entry["routine_advertisement"]}:
        raise Conflict("The staged catalogue does not contain exactly the declared discovery entries.")
    for key, entry in entries.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", key):
            raise Conflict(f"Invalid skill ID {key!r}")
        skill = root / "skills" / key / "SKILL.md"
        if not skill.is_file() or not skill.resolve().is_relative_to(root):
            raise Conflict(f"Staged skill body is missing or outside the release: {key}")
        if entry["routing_policy"] not in {"automatic_on_demand", "intent_selected_mode", "strict_manual"}:
            raise Conflict(f"Invalid invocation class for {key}")


def extract_revision(checkout: Path, revision: str, scratch: Path) -> Path:
    archive = scratch / "revision.tar"
    root = scratch / "source"
    root.mkdir()
    git(checkout, "archive", "--format=tar", f"--output={archive}", revision, *LIVE_PATHS)
    with tarfile.open(archive) as source:
        for member in source:
            path = root / member.name
            if not path.resolve().is_relative_to(root) or Path(member.name).is_absolute():
                raise Conflict(f"Unsafe staged archive path: {member.name}")
            if member.issym():
                if not (path.parent / member.linkname).resolve().is_relative_to(root):
                    raise Conflict(f"Unsafe staged symlink: {member.name}")
                if os.name == "nt":
                    member = member.replace(linkname=member.linkname.replace("/", os.sep))
            elif not (member.isdir() or member.isfile()):
                raise Conflict(f"Unexpected staged archive asset: {member.name}")
            source.extract(member, root, filter="data")
    validate(root)
    return root


def binding_config(state: Path) -> dict:
    path = state / "bindings.json"
    config = load_json(path, {})
    if not isinstance(config, dict):
        raise Conflict(f"Invalid host mapping: {path}")
    route_ids = [route["id"] for route in config.get("routes", [])]
    if len(route_ids) != len(set(route_ids)):
        raise Conflict(f"Duplicate route ID in {path}")
    from adapters.bindings import with_defaults
    return with_defaults(config)


def running_checkout(requested: Path | None, installation: dict) -> Path:
    recorded = installation.get("checkout")
    if not (ROOT / ".git").exists():
        script = Path(recorded) / "scripts" / "harness.py" if recorded else Path("<your checkout>") / "scripts" / "harness.py"
        hint = f" Rerun the same command as python3 {shlex.quote(str(script))}, without --checkout."
        raise Conflict(f"{ROOT / 'scripts' / 'harness.py'} is an installed release copy, not a git checkout.{hint}")
    if requested is not None and Path(requested).expanduser().resolve() != ROOT:
        resolved = Path(requested).expanduser().resolve()
        raise Conflict(f"--checkout names {resolved}, but this script runs from {ROOT}. "
                       f"Rerun the same command as python3 {shlex.quote(str(resolved / 'scripts' / 'harness.py'))}, without --checkout.")
    return ROOT


def resolve_commit(checkout: Path, revision: str) -> str | None:
    if not isinstance(revision, str) or not REVISION.fullmatch(revision):
        return None
    result = subprocess.run(
        ["git", "-C", str(checkout), "cat-file", "-e", f"{revision}^{{commit}}"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    )
    return revision if result.returncode == 0 else None


def _install_revision(
    state: Path, checkout: Path, installation: dict, revision: str,
    config: dict, apply: bool, *, clear_previous: bool = False,
    warn_uncommitted: bool = True,
) -> None:
    from adapters.bindings import plan

    roots = state / "releases"
    live_root = roots / revision
    routes = {route["id"] for route in config["routes"]}

    with staging_dir(state, "stage-") as tmp:
        staged = extract_revision(checkout, revision, tmp)
        previous = installation.get("owned", {})
        retired = installation.get("retired_evidence", {})
        plan_previous = {**retired, **previous} if retired else previous
        mutations = plan(staged, config, state, plan_previous, live_root=live_root)
        changes = differences(mutations, previous)
        affected = {route for change in changes.values() for route in change["routes"]}
        notes = [note for mutation in mutations for note in mutation.notes]
        if warn_uncommitted and git(checkout, "status", "--porcelain", "--", "policy/personal-policy.md"):
            notes.insert(0, "policy/personal-policy.md has uncommitted changes. The installer uses committed files "
                            "only, so that edit will not be installed until you commit it.")
        print(json.dumps({
            "revision": revision,
            "affected_routes": sorted(affected),
            "planned_paths": list(changes),
            "notes": notes,
            "apply_requested": bool(apply and routes),
        }, indent=2))
        if not apply or not routes:
            return
        roots.mkdir(exist_ok=True, mode=PRIVATE_DIR_MODE)
        if live_root.exists() or is_link(live_root):
            if is_link(live_root) or not live_root.is_dir():
                raise Conflict(f"Invalid release destination: {live_root}")
            verify_release(live_root, staged)
        else:
            staged.replace(live_root)
        applied_routes = {route_id: {"revision": revision, "root": str(live_root)} for route_id in routes}
        result = history(
            installation, changes, checkout=str(checkout), revision=revision,
            root=live_root, routes=applied_routes,
        )
        if clear_previous:
            result["previous_revision"] = None
        commit(state, changes, result)
        try:
            prune_releases(state, result)
            cleanup_error = None
        except OSError as error:
            cleanup_error = str(error)
        print(json.dumps({"revision": revision, "applied": True}))
        if cleanup_error:
            print(f"Old releases were not pruned: {cleanup_error}", file=sys.stderr)
        print("Refresh affected provider sessions at a quiet boundary; preserve their conversations.")


def apply_revision(state: Path, args: argparse.Namespace) -> None:
    with locked(state):
        _check_not_uninstalling(state, load_json(state / "installation.json", {}))
        config = binding_config(state)
        if (state / "pending.json").exists():
            if not args.apply:
                raise Conflict("An interrupted change is pending. Use restore --apply or re-run with --apply at a quiet boundary.")
            if recover(state):
                print("Recovered an interrupted installation.")
        installation = load_json(state / "installation.json", {})
        checkout = running_checkout(args.checkout, installation)
        revision = head_commit(checkout)
        config = binding_config(state)
        if not config.get("routes"):
            raise Conflict(f"No observed routes recorded in {state / 'bindings.json'}.")
        _install_revision(state, checkout, installation, revision, config, args.apply)


def verify_release(active: Path, staged: Path) -> None:
    def files(root):
        return {path.relative_to(root) for path in root.rglob("*")
                if (path.is_file() or path.is_symlink()) and "__pycache__" not in path.parts}

    paths = files(staged)
    if files(active) != paths:
        raise Conflict(f"Previously staged files diverged in {active}")
    for path in paths:
        old, new = active / path, staged / path
        if old.is_symlink() != new.is_symlink():
            raise Conflict(f"Previously staged file diverged: {old}")
        if old.is_symlink():
            same = os.readlink(old) == os.readlink(new)
        else:
            same = old.read_bytes() == new.read_bytes()
        if not same:
            raise Conflict(f"Previously staged file diverged: {old}")


def prune_releases(state: Path, installation: dict) -> None:
    roots = state / "releases"
    if not roots.is_dir():
        return
    keep = {installation.get("root")}
    prev_rev = previous_revision(installation)
    if prev_rev:
        keep.add(str(roots / prev_rev))
    keep.update(info["root"] for info in installation.get("routes", {}).values())
    for owned in installation.get("owned", {}).values():
        for version in (owned.get("before", {}), owned.get("current", {})):
            if version.get("kind") == "link":
                target = Path(version["target"])
                if target.is_relative_to(roots):
                    keep.add(str(roots / target.relative_to(roots).parts[0]))
    for folder in roots.iterdir():
        if folder.is_dir() and not is_link(folder) and REVISION.fullmatch(folder.name):
            if str(folder) not in keep:
                # Leave this process's own revision until a later run from a retained release.
                if ROOT != folder:
                    _remove_tree(folder)


def behind_note(installation: dict) -> str | None:
    checkout, revision = installation.get("checkout"), installation.get("revision")
    if not checkout or not revision:
        return None
    if not Path(checkout).is_dir():
        return "can't tell whether the installed harness is behind main: checkout is missing"
    fresh = True
    try:
        subprocess.run(["git", "-C", checkout, "fetch", "--no-tags", "origin"], check=True, timeout=5,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        fresh = False
    try:
        count = int(git(Path(checkout), "rev-list", "--count", f"{revision}..origin/main"))
        head = git(Path(checkout), "rev-parse", "--short", "origin/main")
    except (OSError, subprocess.CalledProcessError, ValueError):
        return None
    if not count:
        return None if fresh else "couldn't reach GitHub; can't tell whether the installed harness is behind main"
    stale = "" if fresh else " (fetch failed, may be stale)"
    noun = "commit" if count == 1 else "commits"
    return (
        f"installed {revision[:7]}, main {head}: {count} {noun} behind{stale}; "
        f"change into {checkout} and run git pull --ff-only, then python3 scripts/harness.py install --apply"
    )


def status(state: Path) -> None:
    config = binding_config(state)
    installation = load_json(state / "installation.json", {})
    routes = []
    for route in config.get("routes", []):
        public = {key: route[key] for key in ("id", "provider", "instruction", "skills", "settings",
                  "version", "account_status", "permission_status", "execution_host",
                  "efforts", "model_ids", "t3_delegation", "reload", "t3_settings", "t3_model_selection", "t3_provider_bindings") if key in route}
        public["installation"] = installation.get("routes", {}).get(route["id"], "pending")
        routes.append(public)
    print(json.dumps({
        "host": platform.node(),
        "platform": f"{platform.system()} {platform.machine()}",
        "checkout": installation.get("checkout"),
        "last_applied_revision": installation.get("revision"),
        "recovery_pending": (state / "pending.json").is_file(),
        "observed_routes": routes,
    }, indent=2))
    note = behind_note(installation)
    if note:
        print(f"harness: {note}", file=sys.stderr)


def do_restore(state: Path, args: argparse.Namespace) -> None:
    with locked(state):
        installation = load_json(state / "installation.json", {})
        _check_not_uninstalling(state, installation)
        pending = (state / "pending.json").exists()
        prev_rev = previous_revision(installation)
        if pending:
            print(json.dumps({"interrupted_update": True, "previous_revision": prev_rev}, indent=2))
            if args.apply:
                if recover(state):
                    print("Recovered an interrupted installation.")
                prune_releases(state, load_json(state / "installation.json", {}))
            return
        if not prev_rev:
            raise Conflict(
                "No interrupted update or previous revision is recorded. "
                "To install a specific commit, fetch it if this checkout does not have it, "
                "then run git checkout <sha> and python3 scripts/harness.py install --apply."
            )
        checkout = running_checkout(None, installation)
        if not resolve_commit(checkout, prev_rev):
            raise Conflict(
                f"Previous revision {prev_rev} is not in {checkout}. "
                f"Fetch the missing history first (for example, git fetch --unshallow or git fetch origin {prev_rev}), "
                f"or use a checkout that contains it, then run git checkout {prev_rev} and python3 scripts/harness.py install --apply."
            )
        config = binding_config(state)
        if not config.get("routes"):
            raise Conflict(f"No observed routes recorded in {state / 'bindings.json'}.")
        _install_revision(state, checkout, installation, prev_rev, config, args.apply,
                          clear_previous=True, warn_uncommitted=False)


HARNESS_STATE_FILES = ("active", "installation.json", "pending.json", "installer.lock")
HARNESS_STATE_DIRS = ("releases",)
HARNESS_OWNED_SUBDIRS = ("claude-plugins", "git-hooks", "instructions")
SKILL_EDIT_NOTE = "Edits inside installed skills are deleted by uninstall and by updates; copy a skill out first."
USER_STATE_REASONS = {
    "bindings.json": "user host configuration (bootstrap does not record what it originally wrote)",
    "forge-accounts.json": "user forge project identities",
    "installer-deps": "JSONC parser kept so a future install works",
}


def _check_not_uninstalling(state: Path, installation: dict) -> None:
    if isinstance(installation, dict) and "uninstall" in installation:
        raise Conflict(
            f"An interrupted uninstall is pending in {state}. "
            f"Run harness.py --state-dir {shlex.quote(str(state))} uninstall --apply to finish it before continuing."
        )


def _remove_tree(path: Path) -> None:
    """Remove a directory tree without following symlinks or Windows junctions."""
    if is_link(path):
        _remove_entry(path)
        return
    if not path.is_dir():
        path.unlink(missing_ok=True)
        return
    for child in list(path.iterdir()):
        _remove_tree(child)
    path.rmdir()


def _is_harness_staging_dir(path: Path) -> bool:
    if is_link(path) or not path.is_dir() or not path.name.startswith("stage-"):
        return False
    return {child.name for child in path.iterdir()} <= {"revision.tar", "source"}


def _how_to_delete(path: Path) -> str:
    if os.name == "nt":
        return f'Remove-Item -LiteralPath "{path}"'
    flag = "-r " if path.is_dir() and not is_link(path) else ""
    return f"rm {flag}{shlex.quote(str(path))}"


def _deps_reinstall_command(state: Path) -> str:
    deps = state / "installer-deps"
    if os.name == "nt":
        return f'python -m pip install --target "{deps}" -r adapters/requirements-jsonc.txt'
    return f"python3 -m pip install --target {shlex.quote(str(deps))} -r adapters/requirements-jsonc.txt"


def _state_items_to_remove(folder: Path, *, kept_active: bool = False) -> list[str]:
    items: list[str] = []
    for name in HARNESS_STATE_FILES:
        if name == "active" and kept_active:
            continue
        entry = folder / name
        if entry.exists() or is_link(entry):
            items.append(str(entry))
    for name in HARNESS_STATE_DIRS:
        entry = folder / name
        if entry.is_dir() and not is_link(entry):
            items.append(str(entry))
    if folder.is_dir() and not is_link(folder):
        for entry in sorted(folder.iterdir(), key=lambda p: p.name):
            if _is_harness_staging_dir(entry):
                items.append(str(entry))
    return items


def _kept_state_files(
    folder: Path, *, kept_active: bool = False, known_removing: set[Path] = frozenset(),
) -> list[dict[str, str]]:
    if not folder.is_dir() or is_link(folder):
        return []
    kept: list[dict[str, str]] = []
    for entry in sorted(folder.iterdir(), key=lambda p: p.name):
        if entry.name in HARNESS_STATE_FILES:
            if entry.name == "active" and kept_active:
                kept.append({"path": str(entry), "reason": "changed since install", "how_to_delete": _how_to_delete(entry)})
            continue
        if entry.name in HARNESS_STATE_DIRS:
            if is_link(entry) or not entry.is_dir():
                kept.append({"path": str(entry), "reason": "not created as a regular harness directory", "how_to_delete": _how_to_delete(entry)})
            continue
        if _is_harness_staging_dir(entry):
            continue
        if entry.name in HARNESS_OWNED_SUBDIRS and entry.is_dir() and not is_link(entry):
            for child in sorted(entry.rglob("*"), key=lambda p: str(p)):
                if child.is_dir() and not is_link(child):
                    continue
                if child in known_removing:
                    continue
                kept.append({"path": str(child), "reason": "edited or user file inside state directory", "how_to_delete": _how_to_delete(child)})
            continue
        kept.append({
            "path": str(entry),
            "reason": USER_STATE_REASONS.get(entry.name, "not created by the harness"),
            "how_to_delete": _how_to_delete(entry),
        })
    return kept


def _kept_in_created_dirs(
    planned_dirs: list[str], known_removing: set[Path], already_kept: list[dict[str, str]],
) -> list[dict[str, str]]:
    dir_set = {Path(d) for d in planned_dirs}
    kept_paths = {Path(item["path"]) for item in already_kept}
    found: list[dict[str, str]] = []
    for folder in sorted(dir_set, key=lambda p: str(p)):
        if is_link(folder) or not folder.is_dir():
            continue
        for child in sorted(folder.iterdir(), key=lambda p: p.name):
            if child in dir_set or child in kept_paths or child in known_removing:
                continue
            if child.is_dir() and not is_link(child):
                leaf_items = [p for p in child.rglob("*") if not p.is_dir() or is_link(p)]
                if leaf_items and all(p in known_removing for p in leaf_items):
                    continue
                kind = "directory"
            else:
                kind = "file"
            found.append({"path": str(child), "entry": kind, "reason": "added inside harness-created directory"})
    return found


def _empty_untracked_dirs(planned_removals: list[str], planned_dirs: list[str], state: Path) -> list[dict[str, str]]:
    """List directories outside state and planned_dirs that become empty after uninstalling a legacy record."""
    tracked = {Path(d) for d in planned_dirs}
    removed = {Path(p) for p in planned_removals}
    candidates: set[Path] = set()
    for p in removed:
        parent = p.parent
        while parent != parent.parent and not (parent == state or parent.is_relative_to(state)):
            if parent not in tracked:
                candidates.add(parent)
            parent = parent.parent
    empty: set[Path] = set()
    for folder in sorted(candidates, key=lambda p: len(p.parts), reverse=True):
        if is_link(folder) or not folder.is_dir():
            continue
        children = list(folder.iterdir())
        if all(child in removed or child in empty or child in tracked for child in children):
            empty.add(folder)
    return [
        {"path": str(folder), "entry": "directory", "reason": "empty folder kept (older install record does not show whether the harness created it)"}
        for folder in sorted(empty, key=str)
    ]


def _remove_empty_tree_safe(root: Path) -> None:
    if is_link(root) or not root.is_dir():
        return
    for entry in sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if not is_link(entry) and entry.is_dir():
            try:
                entry.rmdir()
            except OSError:
                pass
    try:
        root.rmdir()
    except OSError:
        pass


def _merge_kept(base: list[dict[str, str]], extra: list[dict[str, str]]) -> list[dict[str, str]]:
    result = list(base)
    seen = {(item["path"], item["entry"]) for item in result}
    for item in extra:
        key = (item["path"], item["entry"])
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


def _print_kept(kept: list[dict[str, str]], kept_state: list[dict[str, str]]) -> None:
    for item in kept:
        reason = item["reason"]
        if reason.startswith(("existed before install", "enforced ", "empty file kept", "empty container kept", "empty folder kept", "container type unknown", "added inside")):
            print(f"Kept: {item['path']} ({item['entry']}: {reason})")
        else:
            print(f"Kept because you changed it: {item['path']} ({item['entry']}: {reason})")
    for item in kept_state:
        print(f"Kept user file: {item['path']} ({item['reason']}). To delete: {item['how_to_delete']}")


def _print_next_steps(next_steps: list[str]) -> None:
    for step in next_steps:
        print(f"Note: {step}")


def _installer_deps_steps(state: Path) -> list[str]:
    if (state / "installer-deps").is_dir() and not is_link(state / "installer-deps"):
        return [
            f"To remove the JSONC parser too, run: {_how_to_delete(state / 'installer-deps')} "
            f"(to reinstall it later: {_deps_reinstall_command(state)})"
        ]
    return []


def _finish_uninstall(state: Path, plan: dict) -> list[dict[str, str]]:
    """Remove harness state entries, empty created dirs, and installation.json last (lock removed after unlock)."""
    extra_kept: list[dict[str, str]] = []
    active = state / "active"
    if plan.get("remove_active") and (active.exists() or is_link(active)):
        expected_active = plan.get("active_expected")
        try:
            matches = expected_active is None or snapshot(active) == expected_active
        except Conflict:
            matches = False
        if matches:
            _remove_entry(active)
        else:
            extra_kept.append({"path": str(active), "entry": "file", "reason": "changed since install"})
    releases = state / "releases"
    if releases.is_dir() and not is_link(releases):
        _remove_tree(releases)
    for name in HARNESS_OWNED_SUBDIRS:
        entry = state / name
        if entry.is_dir() and not is_link(entry):
            _remove_empty_tree_safe(entry)
    pending = state / "pending.json"
    if pending.exists() or is_link(pending):
        pending.unlink(missing_ok=True)
    if state.is_dir() and not is_link(state):
        for entry in list(state.iterdir()):
            if _is_harness_staging_dir(entry):
                _remove_tree(entry)
    remove_empty_dirs(plan.get("planned_dirs", []), exclude=(state,))
    inst = state / "installation.json"
    if inst.exists() or is_link(inst):
        inst.unlink(missing_ok=True)
    return _merge_kept(plan.get("kept", []), extra_kept)


def _remove_lock_and_empty_state(state: Path) -> None:
    try:
        (state / "installer.lock").unlink(missing_ok=True)
    except OSError:
        pass
    try:
        state.rmdir()
    except OSError:
        pass


def _print_uninstall_preview(payload: dict, kept: list[dict[str, str]], kept_state: list[dict[str, str]],
                             next_steps: list[str], notes: list[str]) -> None:
    print(json.dumps(payload, indent=2))
    _print_kept(kept, kept_state)
    _print_next_steps(next_steps)
    for note in notes:
        print(f"Note: {note}")


def do_uninstall(state: Path, args: argparse.Namespace) -> None:
    if not state.exists() and not is_link(state):
        print("Nothing to remove.")
        return
    if not (state / "installation.json").exists() and not (state / "pending.json").exists():
        entries = sorted(p.name for p in state.iterdir()) if state.is_dir() and not is_link(state) else []
        if not entries:
            print("Nothing to remove.")
            return
        print(json.dumps({
            "planned_removals": [],
            "planned_updates": [],
            "planned_dirs": [],
            "state_items": [],
            "kept": [],
            "kept_state_files": [
                {"path": str(state / name), "reason": USER_STATE_REASONS.get(name, "no installation record; ownership unknown"),
                 "how_to_delete": _how_to_delete(state / name)}
                for name in entries
            ],
            "apply_requested": args.apply,
        }, indent=2))
        print(f"Nothing to remove. No installation record found in {state}; nothing was deleted.")
        return

    from adapters.bindings import plan

    remove_lock = False
    with locked(state):
        installation = load_json(state / "installation.json", {})
        recovered = False
        def _show_interrupted(saved: dict) -> None:
            _print_uninstall_preview({
                "interrupted_uninstall": True,
                "planned_dirs": saved.get("planned_dirs", []),
                "state_items": _state_items_to_remove(state, kept_active=not saved.get("remove_active")),
                "kept": saved.get("kept", []),
                "kept_state_files": saved.get("kept_state_files", []),
                "next_steps": saved.get("next_steps", []),
                "notes": saved.get("notes", []),
                "apply_requested": False,
            }, saved.get("kept", []), saved.get("kept_state_files", []),
               saved.get("next_steps", []), saved.get("notes", []))
            print("An interrupted uninstall is pending; re-run with --apply to finish it.")

        if (state / "pending.json").exists():
            if not args.apply:
                if isinstance(installation, dict) and "uninstall" in installation:
                    _show_interrupted(installation["uninstall"])
                    return
                raise Conflict("An interrupted change is pending. Use restore --apply or re-run with --apply at a quiet boundary.")
            was_uninstalling = isinstance(installation, dict) and "uninstall" in installation
            recovered = recover(state)
            if recovered and not was_uninstalling:
                print("Recovered an interrupted installation.")
            installation = load_json(state / "installation.json", {})
        if isinstance(installation, dict) and "uninstall" in installation:
            saved = installation["uninstall"]
            if not args.apply:
                _show_interrupted(saved)
                return
            kept_state = saved.get("kept_state_files", [])
            next_steps = saved.get("next_steps", [])
            notes = saved.get("notes", [])
            final_kept = _finish_uninstall(state, saved)
            remove_lock = True
            print(json.dumps({"applied": True, "finished_uninstall": True}))
            _print_kept(final_kept, kept_state)
            _print_next_steps(next_steps)
            for note in notes:
                print(f"Note: {note}")
        elif not installation:
            if not recovered:
                print("Nothing to remove.")
                return
            kept_state = _kept_state_files(state)
            next_steps = _installer_deps_steps(state)
            state_items = _state_items_to_remove(state)
            _finish_uninstall(state, {"remove_active": True, "kept": [], "planned_dirs": []})
            remove_lock = True
            print(json.dumps({
                "applied": True,
                "state_items": state_items,
                "kept": [],
                "kept_state_files": kept_state,
                "next_steps": next_steps,
            }, indent=2))
            _print_kept([], kept_state)
            _print_next_steps(next_steps)
        else:
            previous = {**installation.get("retired_evidence", {}), **installation.get("owned", {})}
            kept = []
            filtered_previous: dict[str, dict] = {}
            kept_paths: set[Path] = set()
            for location, record in previous.items():
                if "claims" in record:
                    filtered_previous[location] = record
                    continue
                path = Path(location)
                try:
                    observed = snapshot(path)
                except Conflict:
                    kept.append({"path": location, "entry": "file", "reason": "is no longer a file or link"})
                    kept_paths.add(path)
                    continue
                if observed == {"kind": "missing"}:
                    continue
                if observed != record["current"]:
                    kept.append({"path": location, "entry": "file", "reason": "changed since install"})
                    kept_paths.add(path)
                    continue
                filtered_previous[location] = record
            mutations = plan(state, {"routes": []}, state, filtered_previous, prune_empty=True)
            for mutation in mutations:
                kept = _merge_kept(kept, list(mutation.kept))
            changes = differences(mutations, filtered_previous)
            planned_removals = [p for p, c in changes.items() if c["current"]["kind"] == "missing"]
            planned_updates = [p for p, c in changes.items() if c["current"]["kind"] != "missing"]
            planned_dirs = [
                d for d in installation.get("created_dirs", [])
                if Path(d).is_dir() and not is_link(Path(d)) and not (Path(d) == state or Path(d).is_relative_to(state))
            ]
            removing_set = {Path(p) for p in planned_removals} | {Path(p) for p in planned_updates}
            kept = _merge_kept(kept, _kept_in_created_dirs(planned_dirs, removing_set, kept))
            legacy_record = "created_dirs" not in installation or any(
                "claims" in rec and "created" not in rec["claims"] for rec in previous.values()
            )
            if legacy_record:
                kept = _merge_kept(kept, _empty_untracked_dirs(planned_removals, planned_dirs, state))
            kept_active = (state / "active") in kept_paths
            state_items = _state_items_to_remove(state, kept_active=kept_active)
            kept_state = _kept_state_files(state, kept_active=kept_active, known_removing=removing_set)
            next_steps = _installer_deps_steps(state)
            notes = [SKILL_EDIT_NOTE]
            if legacy_record:
                notes.append(
                    "This install record predates uninstall creation metadata; any empty files, containers or "
                    "folders it left behind were kept conservatively."
                )
            payload = {
                "planned_removals": planned_removals,
                "planned_updates": planned_updates,
                "planned_dirs": planned_dirs,
                "state_items": state_items,
                "kept": kept,
                "kept_state_files": kept_state,
                "next_steps": next_steps,
                "notes": notes,
                "apply_requested": args.apply,
            }
            if not args.apply:
                _print_uninstall_preview(payload, kept, kept_state, next_steps, notes)
                return
            active_record = previous.get(str(state / "active"))
            uninstall_plan = {
                "planned_dirs": planned_dirs,
                "kept": kept,
                "kept_state_files": kept_state,
                "next_steps": next_steps,
                "notes": notes,
                "remove_active": not kept_active and ((state / "active").exists() or is_link(state / "active")),
                "active_expected": active_record["current"] if active_record else None,
            }
            result = {
                "checkout": installation.get("checkout", ""),
                "revision": installation.get("revision", ""),
                "root": str(installation.get("root") or state),
                "routes": {},
                "owned": {},
                "previous_revision": None,
                "uninstall": uninstall_plan,
            }
            commit(state, changes, result)
            final_kept = _finish_uninstall(state, uninstall_plan)
            remove_lock = True
            print(json.dumps({**payload, "kept": final_kept, "applied": True}))
            _print_kept(final_kept, kept_state)
            _print_next_steps(next_steps)
            for note in notes:
                print(f"Note: {note}")
    if remove_lock:
        _remove_lock_and_empty_state(state)


def safe_merge_command(state: Path, args: argparse.Namespace) -> int:
    import model_family
    import safe_merge
    from forge import ForgeError, selected_account

    try:
        client, host, account = selected_account(state, args.project, args.client, args.host, args.account)
        remote = subprocess.run(["git", "-C", str(args.repo_dir), "remote", "get-url", "origin"],
                                capture_output=True, text=True, check=False).stdout.strip() or None
        repo, number = safe_merge.parse_reference(args.reference, client, host, args.repo, remote)
        resolve = model_family.resolver(load_json(ROOT / "config" / "roles.json", {}))
        report, ready = safe_merge.run(safe_merge.forge_api(client, host, account), client, repo, number,
                                       resolve, args.apply, args.merge_method, args.allow_protected_target,
                                       tuple(args.accept), args.head)
    except (ForgeError, safe_merge.MergeRefused) as error:
        print(f"harness: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    if report["merged"]:
        note = safe_merge.cleanup_worktree(str(args.repo_dir), report["head_branch"], report["head"], repo, host)
        if note:
            print(f"harness: {note}", file=sys.stderr)
    if not ready:
        print("harness: not merged; fix the failed checks above", file=sys.stderr)
    elif not args.apply:
        print("harness: dry run; every check passed or was accepted, add --apply to merge", file=sys.stderr)
    return 0 if ready else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="harness")
    parser.add_argument("--state-dir", type=Path, default=default_state())
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("install", "restore", "uninstall"):
        command = commands.add_parser(name)
        command.add_argument("--apply", action="store_true", help="Apply at an observed quiet task boundary")
        if name == "install":
            command.add_argument("--checkout", type=Path)
    commands.add_parser("status")
    verify = commands.add_parser("verify", help="Check this install is intact, or compare it with another host")
    verify.add_argument("--compare-hosts", metavar="SSH_HOST", help="Compare with this ssh host, read-only")
    forge = commands.add_parser("forge", help="Run a forge API request under a verified existing account")
    forge.add_argument("--client", choices=("gh", "glab"))
    forge.add_argument("--host")
    forge.add_argument("--account")
    forge.add_argument("--project", help="Select a project from local forge-accounts.json")
    forge.add_argument("api_args", nargs=argparse.REMAINDER)
    safe = commands.add_parser("safe-merge", help="Merge a PR/MR only when CI passed and an independent model approved it, or a missing review was accepted")
    safe.add_argument("reference", help="Pull or merge request URL, or its number")
    safe.add_argument("--client", choices=("gh", "glab"))
    safe.add_argument("--host")
    safe.add_argument("--account")
    safe.add_argument("--project", help="Select a project from local forge-accounts.json")
    safe.add_argument("--repo", help="owner/name or group/project when the reference is a number")
    safe.add_argument("--repo-dir", type=Path, default=Path.cwd(), help="Local clone whose origin remote names the repository when the reference is a number")
    safe.add_argument("--merge-method", choices=("default", "merge", "squash", "rebase"), default="default")
    safe.add_argument("--apply", action="store_true", help="Merge; without it only report the decision")
    safe.add_argument("--allow-protected-target", action="store_true",
                      help="Allow a merge into dev, develop, prod or production; only for when the owner explicitly asked for that merge")
    safe.add_argument("--accept", action="append", default=[], metavar="CHECK",
                      help="Merge despite this failing check (independent-review, reviewed-head or verdict), only for what the owner was told is missing; repeatable, needs --head")
    safe.add_argument("--head", metavar="SHA", help="Full sha of the commit the owner was shown; refused when the head differs")
    watch = commands.add_parser("watch-prs", help="Wait on the PRs/MRs you opened until one needs you")
    watch.add_argument("urls", nargs="+", help="Pull or merge request URLs")
    watch.add_argument("--interval", type=int, default=60, help="Seconds between polls")
    watch.add_argument("--timeout", type=int, help="Give up after this many minutes (exit 2)")
    watch.add_argument("--project", help="Project in forge-accounts.json to use; default is the one named after the repository")
    watch.add_argument("--once", action="store_true", help="Print the status once and exit")
    skills = commands.add_parser("skills").add_subparsers(dest="skill_command", required=True)
    search = skills.add_parser("search")
    search.add_argument("query", nargs="*")
    search.add_argument("--limit", type=int, default=5)
    listed = skills.add_parser("list", help="List every catalogue skill, optionally by category")
    listed.add_argument("--category")
    listed.add_argument("--categories", action="store_true", help="List category names with counts")
    show = skills.add_parser("show")
    show.add_argument("id")
    args = parser.parse_args(argv)
    state = args.state_dir.expanduser().resolve()
    deps = state / "installer-deps"
    if deps.is_dir():
        sys.path.insert(0, str(deps))
    from adapters import settings

    settings.INSTALLER_DEPS = deps
    try:
        if args.command == "skills":
            entries = catalogue.catalog_index(ROOT)
            if args.skill_command == "search":
                if args.limit < 1:
                    parser.error("--limit must be a positive integer")
                results = catalogue.search(entries, " ".join(args.query), args.limit, ROOT)
                print(json.dumps([catalogue.brief(entry) for entry in results], indent=2))
            elif args.skill_command == "list":
                if args.categories:
                    print(json.dumps(catalogue.categories(entries), indent=2))
                else:
                    print(json.dumps(catalogue.listing(entries, args.category), indent=2))
            else:
                result = catalogue.show(ROOT, catalogue.select(entries, args.id))
                body = result.pop("body")
                print(json.dumps(result, indent=2))
                print()
                print(body, end="" if body.endswith("\n") else "\n")
        elif args.command == "status":
            status(state)
        elif args.command == "verify":
            if args.compare_hosts:
                from compare_hosts import run

                return run(args.compare_hosts, state)
            from verify_install import main as verify_main

            return verify_main(["--state", str(state)])
        elif args.command == "forge":
            from forge import run_request, selected_account

            selected = selected_account(state, args.project, args.client, args.host, args.account)
            return run_request(*selected, args.api_args)
        elif args.command == "watch-prs":
            from watch_prs import run

            return run(args.urls, state, args.interval, args.timeout, args.once, args.project)
        elif args.command == "safe-merge":
            return safe_merge_command(state, args)
        elif args.command == "restore":
            do_restore(state, args)
        elif args.command == "uninstall":
            do_uninstall(state, args)
        else:
            apply_revision(state, args)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print(f"harness: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    raise SystemExit(main())
