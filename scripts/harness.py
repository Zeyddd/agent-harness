#!/usr/bin/env python3
"""Install a committed harness revision and inspect its local skill catalogue."""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import secrets
import shutil
import shlex
import subprocess
import sys
import tarfile
import tempfile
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
    _check_no_tombstone(state)
    with locked(state):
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
                    shutil.rmtree(folder)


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
    _check_no_tombstone(state)
    with locked(state):
        installation = load_json(state / "installation.json", {})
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


TOMBSTONE_SUFFIX = ".removing"
UNINSTALL_MARKER = ".uninstall-marker.json"
HARNESS_STATE_FILES = ("active", "installation.json", "pending.json", "installer.lock", UNINSTALL_MARKER)
HARNESS_STATE_DIRS = ("releases",)
HARNESS_OWNED_SUBDIRS = ("claude-plugins", "git-hooks", "instructions")
USER_STATE_REASONS = {
    "bindings.json": "user host configuration (bootstrap does not record what it originally wrote)",
    "forge-accounts.json": "user forge project identities",
    "installer-deps": "JSONC parser kept so a future install works",
}


def _tombstone(state: Path) -> Path:
    return state.with_name(f"{state.name}{TOMBSTONE_SUFFIX}")


def _valid_marker(tombstone: Path, state: Path) -> dict | None:
    if is_link(tombstone) or not tombstone.is_dir():
        return None
    marker_path = tombstone / UNINSTALL_MARKER
    if is_link(marker_path) or not marker_path.is_file():
        return None
    try:
        marker = load_json(marker_path)
    except (OSError, ValueError):
        return None
    if (
        not isinstance(marker, dict)
        or marker.get("version") != 1
        or marker.get("state") != str(state)
        or not isinstance(marker.get("tx_id"), str)
        or not marker["tx_id"]
    ):
        return None
    return marker


def _check_no_tombstone(state: Path) -> None:
    tombstone = _tombstone(state)
    if tombstone.exists() or is_link(tombstone):
        if _valid_marker(tombstone, state) is not None:
            raise Conflict(
                f"An interrupted uninstall left {tombstone}. "
                f"Run harness.py --state-dir {shlex.quote(str(state))} uninstall --apply to finish it before continuing."
            )
        raise Conflict(
            f"{tombstone} exists without a valid uninstall marker; inspect and handle it manually before continuing."
        )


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


def _archive_entries(checkout: Path, revision: str) -> dict[str, tuple[str, bytes | str]] | None:
    if not checkout.is_dir() or resolve_commit(checkout, revision) is None:
        return None
    try:
        with tempfile.TemporaryFile() as buffer:
            result = subprocess.run(
                ["git", "-C", str(checkout), "archive", "--format=tar", revision, *LIVE_PATHS],
                stdout=buffer, stderr=subprocess.DEVNULL, check=False,
            )
            if result.returncode != 0:
                return None
            buffer.seek(0)
            entries: dict[str, tuple[str, bytes | str]] = {}
            with tarfile.open(fileobj=buffer, mode="r:") as source:
                for member in source:
                    name = member.name.strip("/")
                    if not name:
                        continue
                    if member.isdir():
                        entries[name] = ("dir", "")
                    elif member.issym():
                        target = member.linkname.replace("/", os.sep) if os.name == "nt" else member.linkname
                        entries[name] = ("link", target)
                    elif member.isfile():
                        stream = source.extractfile(member)
                        if stream is None:
                            return None
                        entries[name] = ("file", stream.read())
                    else:
                        return None
            return entries
    except (OSError, tarfile.TarError):
        return None


def _inspect_release_dir(
    checkout: Path | None, rev_dir: Path, display_root: Path,
    *, archive_cache: dict[str, dict[str, tuple[str, bytes | str]] | None] | None = None,
) -> tuple[list[Path], list[dict[str, str]]]:
    if is_link(rev_dir) or not rev_dir.is_dir():
        return [], [{"path": str(display_root), "entry": "release", "reason": "not a regular release directory"}]
    if not REVISION.fullmatch(rev_dir.name):
        return [], [{"path": str(display_root), "entry": "release", "reason": "not a harness release directory"}]
    if ROOT == rev_dir:
        return [], [{
            "path": str(display_root),
            "entry": "release",
            "reason": "currently running from this release; re-run uninstall from the checkout",
        }]
    if archive_cache is not None and rev_dir.name in archive_cache:
        expected = archive_cache[rev_dir.name]
    else:
        expected = _archive_entries(checkout, rev_dir.name) if checkout is not None else None
        if archive_cache is not None:
            archive_cache[rev_dir.name] = expected
    if expected is None:
        return [], [{
            "path": str(display_root),
            "entry": "release",
            "reason": "cannot verify release contents against git revision",
        }]
    removable: list[Path] = []
    kept: list[dict[str, str]] = []
    for current, dirs, files in os.walk(rev_dir, followlinks=False):
        cur = Path(current)
        keep_dirs: list[str] = []
        for name in sorted(dirs):
            path = cur / name
            if is_link(path):
                rel = path.relative_to(rev_dir).as_posix()
                exp = expected.get(rel)
                if exp is not None and exp[0] == "link" and os.readlink(path) == exp[1]:
                    removable.append(path)
                else:
                    kept.append({
                        "path": str(display_root / rel),
                        "entry": "link",
                        "reason": "added inside release folder" if exp is None else "changed since install",
                    })
            else:
                keep_dirs.append(name)
        dirs[:] = keep_dirs
        for name in sorted(files):
            path = cur / name
            rel_path = path.relative_to(rev_dir)
            rel = rel_path.as_posix()
            if "__pycache__" in rel_path.parts and path.suffix in (".pyc", ".pyo") and not is_link(path):
                removable.append(path)
                continue
            exp = expected.get(rel)
            if exp is None:
                kept.append({"path": str(display_root / rel), "entry": "file", "reason": "added inside release folder"})
                continue
            if is_link(path):
                if exp[0] == "link" and os.readlink(path) == exp[1]:
                    removable.append(path)
                else:
                    kept.append({"path": str(display_root / rel), "entry": "link", "reason": "changed since install"})
                continue
            if path.is_file() and exp[0] == "file":
                try:
                    same = path.read_bytes() == exp[1]
                except OSError:
                    same = False
                if same:
                    removable.append(path)
                else:
                    kept.append({"path": str(display_root / rel), "entry": "file", "reason": "changed since install"})
                continue
            kept.append({"path": str(display_root / rel), "entry": "file", "reason": "changed since install"})
    return removable, kept


def _inspect_releases(
    checkout: Path | None, releases_dir: Path, display_root: Path,
    *, archive_cache: dict[str, dict[str, tuple[str, bytes | str]] | None] | None = None,
) -> tuple[list[Path], list[dict[str, str]], list[Path]]:
    if is_link(releases_dir) or not releases_dir.is_dir():
        return [], [], []
    removable: list[Path] = []
    kept: list[dict[str, str]] = []
    checked_dirs: list[Path] = []
    for entry in sorted(releases_dir.iterdir(), key=lambda p: p.name):
        rem, entry_kept = _inspect_release_dir(
            checkout, entry, display_root / entry.name, archive_cache=archive_cache,
        )
        removable.extend(rem)
        kept.extend(entry_kept)
        if not is_link(entry) and entry.is_dir():
            checked_dirs.append(entry)
    return removable, kept, checked_dirs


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
    return items


def _kept_state_files(
    folder: Path, display_root: Path, *, kept_active: bool = False, known_removing: set[Path] = frozenset(),
) -> list[dict[str, str]]:
    if not folder.is_dir() or is_link(folder):
        return []
    kept: list[dict[str, str]] = []
    for entry in sorted(folder.iterdir(), key=lambda p: p.name):
        shown = display_root / entry.name
        if entry.name in HARNESS_STATE_FILES:
            if entry.name == "active" and kept_active:
                kept.append({"path": str(shown), "reason": "changed since install", "how_to_delete": _how_to_delete(shown)})
            continue
        if entry.name in HARNESS_STATE_DIRS:
            if is_link(entry) or not entry.is_dir():
                kept.append({"path": str(shown), "reason": "not created as a regular harness directory", "how_to_delete": _how_to_delete(shown)})
            continue
        if entry.name in HARNESS_OWNED_SUBDIRS and entry.is_dir() and not is_link(entry):
            for child in sorted(entry.rglob("*"), key=lambda p: str(p)):
                if child.is_dir() and not is_link(child):
                    continue
                display_child = display_root / child.relative_to(folder)
                if display_child in known_removing:
                    continue
                kept.append({"path": str(display_child), "reason": "edited or user file inside state directory", "how_to_delete": _how_to_delete(display_child)})
            continue
        kept.append({
            "path": str(shown),
            "reason": USER_STATE_REASONS.get(entry.name, "not created by the harness"),
            "how_to_delete": _how_to_delete(shown),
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
        if reason.startswith(("existed before install", "enforced ", "empty file kept", "container type unknown")):
            print(f"Kept: {item['path']} ({item['entry']}: {reason})")
        elif reason.startswith(("added inside", "cannot verify release")):
            print(f"Kept: {item['path']} ({item['entry']}: {reason})")
        else:
            print(f"Kept because you changed it: {item['path']} ({item['entry']}: {reason})")
    for item in kept_state:
        print(f"Kept user file: {item['path']} ({item['reason']}). To delete: {item['how_to_delete']}")


def _print_next_steps(next_steps: list[str]) -> None:
    for step in next_steps:
        print(f"Note: {step}")


def _cleanup_state_dir(
    tombstone: Path, state: Path, marker: dict,
    *, archive_cache: dict[str, dict[str, tuple[str, bytes | str]] | None] | None = None,
) -> list[dict[str, str]]:
    extra_kept: list[dict[str, str]] = []
    active = tombstone / "active"
    if marker.get("remove_active") and (active.exists() or is_link(active)):
        expected_active = marker.get("active_expected")
        try:
            matches = expected_active is None or snapshot(active) == expected_active
        except Conflict:
            matches = False
        if matches:
            _remove_entry(active)
        else:
            extra_kept.append({"path": str(state / "active"), "entry": "file", "reason": "changed since install"})
    if marker.get("remove_releases"):
        checkout = Path(marker["checkout"]) if marker.get("checkout") else None
        removable, release_kept, checked_dirs = _inspect_releases(
            checkout, tombstone / "releases", state / "releases", archive_cache=archive_cache,
        )
        for path in removable:
            _remove_entry(path)
        for rev_dir in checked_dirs:
            _remove_empty_tree_safe(rev_dir)
        _remove_empty_tree_safe(tombstone / "releases")
        extra_kept.extend(release_kept)
    for name in marker.get("remove_dirs", []):
        if name == "releases":
            continue
        entry = tombstone / name
        if entry.is_dir() and not is_link(entry):
            shutil.rmtree(entry)
    for name in HARNESS_OWNED_SUBDIRS:
        entry = tombstone / name
        if entry.is_dir() and not is_link(entry):
            _remove_empty_tree_safe(entry)
    for name in ("installation.json", "pending.json", "installer.lock", UNINSTALL_MARKER):
        entry = tombstone / name
        if entry.exists() or is_link(entry):
            entry.unlink(missing_ok=True)
    return extra_kept


def _finish_state_cleanup(
    state: Path, tombstone: Path, marker: dict,
    *, archive_cache: dict[str, dict[str, tuple[str, bytes | str]] | None] | None = None,
) -> list[dict[str, str]]:
    """Single state-cleanup path for both normal uninstall and interrupted-tombstone retry."""
    if not (tombstone.exists() or is_link(tombstone)):
        os.replace(state, tombstone)
    remove_empty_dirs(marker.get("planned_dirs", []), exclude=(state, tombstone))
    extra_kept = _cleanup_state_dir(tombstone, state, marker, archive_cache=archive_cache)
    final_kept = _merge_kept(marker.get("kept", []), extra_kept)
    if any(tombstone.iterdir()):
        if state.exists() or is_link(state):
            raise Conflict(f"Both {state} and {tombstone} exist; kept user files remain in {tombstone}.")
        os.replace(tombstone, state)
    else:
        tombstone.rmdir()
    return final_kept


def do_uninstall(state: Path, args: argparse.Namespace) -> None:
    tombstone = _tombstone(state)
    if tombstone.exists() or is_link(tombstone):
        marker = _valid_marker(tombstone, state)
        if marker is None:
            raise Conflict(
                f"{tombstone} exists without a valid uninstall marker; nothing was deleted. "
                "Inspect and handle it manually."
            )
        if state.exists() or is_link(state):
            raise Conflict(
                f"Both {state} and {tombstone} exist; nothing was deleted. Inspect them before continuing."
            )
        kept = marker.get("kept", [])
        kept_state = marker.get("kept_state_files", [])
        next_steps = marker.get("next_steps", [])
        print(json.dumps({
            "interrupted_uninstall": True,
            "tombstone": str(tombstone),
            "planned_dirs": marker.get("planned_dirs", []),
            "state_items": _state_items_to_remove(tombstone, kept_active=not marker.get("remove_active")),
            "kept": kept,
            "kept_state_files": kept_state,
            "next_steps": next_steps,
            "apply_requested": args.apply,
        }, indent=2))
        if not args.apply:
            print("An interrupted uninstall is pending; re-run with --apply to finish it.")
            _print_kept(kept, kept_state)
            _print_next_steps(next_steps)
            return
        if (tombstone / "pending.json").exists():
            raise Conflict(f"{tombstone / 'pending.json'} exists inside an interrupted uninstall; inspect it before continuing.")
        final_kept = _finish_state_cleanup(state, tombstone, marker)
        print(json.dumps({"applied": True, "finished_tombstone": str(tombstone)}))
        _print_kept(final_kept, kept_state)
        _print_next_steps(next_steps)
        return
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

    with locked(state):
        if (state / "pending.json").exists():
            if not args.apply:
                raise Conflict("An interrupted change is pending. Use restore --apply or re-run with --apply at a quiet boundary.")
            if recover(state):
                print("Recovered an interrupted installation.")
        installation = load_json(state / "installation.json", {})
        if not installation:
            print("Nothing to remove.")
            return
        previous = {**installation.get("retired_evidence", {}), **installation.get("owned", {})}
        kept: list[dict[str, str]] = []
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
        checkout_str = installation.get("checkout", "")
        checkout = Path(checkout_str) if checkout_str else None
        archive_cache: dict[str, dict[str, tuple[str, bytes | str]] | None] = {}
        _, release_kept, _ = _inspect_releases(
            checkout, state / "releases", state / "releases", archive_cache=archive_cache,
        )
        kept = _merge_kept(kept, release_kept)
        kept_active = (state / "active") in kept_paths
        state_items = _state_items_to_remove(state, kept_active=kept_active)
        kept_state = _kept_state_files(state, state, kept_active=kept_active, known_removing=removing_set)
        next_steps: list[str] = []
        remove_dirs: list[str] = []
        if (state / "installer-deps").is_dir() and not is_link(state / "installer-deps"):
            next_steps.append(
                f"To remove the JSONC parser too, run: {_how_to_delete(state / 'installer-deps')} "
                f"(to reinstall it later: {_deps_reinstall_command(state)})"
            )
        notes: list[str] = []
        if "created_dirs" not in installation or any(
            "claims" in rec and "created" not in rec["claims"] for rec in previous.values()
        ):
            notes.append(
                "This install record predates uninstall creation metadata; any empty files, containers or "
                "folders it left behind were kept conservatively."
            )
        print(json.dumps({
            "planned_removals": planned_removals,
            "planned_updates": planned_updates,
            "planned_dirs": planned_dirs,
            "state_items": state_items,
            "kept": kept,
            "kept_state_files": kept_state,
            "next_steps": next_steps,
            "notes": notes,
            "apply_requested": args.apply,
        }, indent=2))
        if not args.apply:
            _print_kept(kept, kept_state)
            _print_next_steps(next_steps)
            for note in notes:
                print(f"Note: {note}")
            return
        kept_owned = {location: record for location, record in previous.items() if Path(location) in kept_paths}
        result = history(
            {**installation, "owned": filtered_previous}, changes,
            checkout=checkout_str,
            revision=installation.get("revision", ""),
            root=Path(installation.get("root") or state),
            routes={},
        )
        if kept_owned:
            result["owned"] = {**result["owned"], **kept_owned}
        commit(state, changes, result)
        remaining_dirs = [
            d for d in result.get("created_dirs", [])
            if Path(d).is_dir() and not is_link(Path(d)) and not (Path(d) == state or Path(d).is_relative_to(state))
        ]
        remove_empty_dirs(remaining_dirs, exclude=(state, tombstone))
        active_record = previous.get(str(state / "active"))
        marker = {
            "version": 1,
            "tx_id": secrets.token_hex(6),
            "state": str(state),
            "checkout": checkout_str,
            "kept": kept,
            "kept_state_files": kept_state,
            "next_steps": next_steps,
            "remove_active": not kept_active and ((state / "active").exists() or is_link(state / "active")),
            "active_expected": active_record["current"] if active_record else None,
            "remove_dirs": remove_dirs,
            "remove_releases": (state / "releases").is_dir() and not is_link(state / "releases"),
            "planned_dirs": remaining_dirs,
        }
        save_json(state / UNINSTALL_MARKER, marker)
    final_kept = _finish_state_cleanup(state, tombstone, marker, archive_cache=archive_cache)
    print(json.dumps({"applied": True}))
    _print_kept(final_kept, kept_state)
    _print_next_steps(next_steps)
    for note in notes:
        print(f"Note: {note}")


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
                                       resolve, args.apply, args.merge_method, args.allow_protected_target)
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
        print("harness: dry run; every check passed, add --apply to merge", file=sys.stderr)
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
    safe = commands.add_parser("safe-merge", help="Merge a PR/MR only when CI passed and an independent model reviewed it")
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
