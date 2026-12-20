"""Remove only what the harness owns, restore changed files, and drop the state folder last."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for _entry in (str(ROOT), str(ROOT / "scripts")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from adapters.bindings import plan, with_migrated_origins  # noqa: E402
from harness import LIVE_PATHS, REVISION  # noqa: E402
from transactions import (  # noqa: E402
    Conflict,
    commit,
    differences,
    is_cleanup_marked,
    is_link,
    load_json,
    locked,
    prune_dirs,
    recover,
    save_json,
    snapshot,
    write,
)

CONTROL_FILES = {"installation.json", "bindings.json", "installer.lock", "pending.json"}
CONTROL_DIRS = {"installer-deps", "releases"}


def _inside(location: str, folder: Path) -> bool:
    resolved_folder = folder.resolve()
    path = Path(location)
    if path == folder:
        return True
    try:
        candidate = path.parent.resolve() / path.name if is_link(path) else path.resolve()
    except OSError:
        candidate = Path(os.path.abspath(location))
    return candidate.is_relative_to(resolved_folder)


def _check_release(release_dir: Path, checkout: str | None, *, allow_missing: bool = False) -> list[dict]:
    if is_link(release_dir) or not release_dir.is_dir():
        return [{"path": str(release_dir), "reason": "release path is not a regular directory"}]
    if not checkout or not Path(checkout).is_dir():
        return [{"path": str(release_dir), "reason": f"cannot verify release: checkout {checkout!r} is missing"}]
    revision = release_dir.name
    try:
        archive = subprocess.run(
            ["git", "-C", checkout, "archive", "--format=tar", revision, *LIVE_PATHS],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return [{"path": str(release_dir), "reason": f"cannot verify release against commit {revision[:12]}"}]

    expected_files: dict[str, tuple[str, bytes | str]] = {}
    expected_dirs: set[str] = set()
    with tarfile.open(fileobj=io.BytesIO(archive)) as source:
        for member in source:
            rel = Path(member.name).as_posix().rstrip("/")
            if not rel or "__pycache__" in Path(rel).parts:
                continue
            if member.isdir():
                expected_dirs.add(rel)
            elif member.issym():
                linkname = member.linkname.replace("/", os.sep) if os.name == "nt" else member.linkname
                expected_files[rel] = ("link", linkname)
            elif member.isfile():
                extracted = source.extractfile(member)
                expected_files[rel] = ("file", extracted.read() if extracted is not None else b"")

    actual_files: dict[str, tuple[str, bytes | str]] = {}
    actual_dirs: set[str] = set()
    for current, dirs, files in os.walk(release_dir):
        cur = Path(current)
        kept_dirs = []
        for name in dirs:
            if name == "__pycache__":
                continue
            entry = cur / name
            rel = entry.relative_to(release_dir).as_posix()
            if is_link(entry):
                actual_files[rel] = ("link", os.readlink(entry))
            else:
                actual_dirs.add(rel)
                kept_dirs.append(name)
        dirs[:] = kept_dirs
        for name in files:
            entry = cur / name
            rel = entry.relative_to(release_dir).as_posix()
            if is_link(entry):
                actual_files[rel] = ("link", os.readlink(entry))
            elif entry.is_file():
                actual_files[rel] = ("file", entry.read_bytes())

    findings: list[dict] = []
    for rel in sorted(set(expected_files) | set(actual_files)):
        full = str(release_dir / rel)
        if rel not in expected_files:
            findings.append({"path": full, "reason": "extra file inside installed release"})
        elif rel not in actual_files:
            if not allow_missing:
                findings.append({"path": full, "reason": "missing from installed release"})
        elif actual_files[rel] != expected_files[rel]:
            findings.append({"path": full, "reason": "modified inside installed release"})
    for rel in sorted(actual_dirs - expected_dirs):
        findings.append({"path": str(release_dir / rel), "reason": "extra directory inside installed release"})
    return findings


def _inspect_state(
    state: Path, installation: dict, changes: dict, kept: list[dict], *, allow_missing_release: bool = False,
) -> list[dict]:
    findings: list[dict] = []
    already_kept = {entry["path"] for entry in kept if entry["reason"] != "already removed"}
    releases_dir = state / "releases"
    if releases_dir.exists():
        if is_link(releases_dir) or not releases_dir.is_dir():
            findings.append({"path": str(releases_dir), "reason": "unexpected item inside state folder"})
        else:
            for entry in sorted(releases_dir.iterdir()):
                if REVISION.fullmatch(entry.name):
                    findings.extend(
                        _check_release(entry, installation.get("checkout"), allow_missing=allow_missing_release)
                    )
                else:
                    findings.append({"path": str(entry), "reason": "unexpected item inside releases folder"})

    if not state.is_dir():
        return findings

    for top in sorted(state.iterdir()):
        if top.name in CONTROL_FILES or top.name in CONTROL_DIRS:
            continue
        if is_link(top) or not top.is_dir():
            location = str(top)
            if location in changes and changes[location]["current"]["kind"] == "missing":
                continue
            if location not in already_kept:
                reason = (
                    "file inside state folder still contains content after uninstall"
                    if location in changes
                    else "unexpected item inside state folder"
                )
                findings.append({"path": location, "reason": reason})
            continue
        for current, dirs, files in os.walk(top):
            cur = Path(current)
            kept_dirs = []
            for name in dirs:
                entry = cur / name
                if is_link(entry):
                    location = str(entry)
                    if location not in changes or changes[location]["current"]["kind"] != "missing":
                        if location not in already_kept:
                            findings.append({"path": location, "reason": "unexpected link inside state folder"})
                else:
                    kept_dirs.append(name)
            dirs[:] = kept_dirs
            for name in files:
                entry = cur / name
                location = str(entry)
                if location in changes and changes[location]["current"]["kind"] == "missing":
                    continue
                if location not in already_kept:
                    reason = (
                        "file inside state folder still contains content after uninstall"
                        if location in changes
                        else "unexpected file inside state folder"
                    )
                    findings.append({"path": location, "reason": reason})
    return findings


def plan_uninstall(
    state: Path,
    installation: dict,
    *,
    cleanup_pending: bool = False,
) -> tuple[dict, dict, list[dict], list[str], bool]:
    """Compute (changes, result_record, kept, notes, remove_state_dir) without modifying disk."""
    previous = with_migrated_origins(installation)
    retired_origins = installation.get("retired_origins") or {}
    kept: list[dict] = []
    notes: list[str] = []

    mutations = plan(state, {"routes": []}, state, previous, uninstall=True, retired_origins=retired_origins)
    for mutation in mutations:
        kept.extend(mutation.kept)
        notes.extend(mutation.notes)
    changes = differences(mutations, previous, conflicts=kept)

    if "created_dirs" not in installation:
        notes.append("Installation record does not list created directories; leaving empty directories untouched.")

    state_findings = _inspect_state(
        state, installation, changes, kept, allow_missing_release=cleanup_pending,
    )
    kept.extend(state_findings)

    kept_in_state = sorted({
        entry["path"]
        for entry in kept
        if entry["reason"] != "already removed" and _inside(entry["path"], state)
    })
    remove_state = not kept_in_state
    if kept_in_state:
        notes.append(f"State folder kept because it holds modified or unexpected path(s): {', '.join(kept_in_state)}")

    kept_paths = {entry["path"] for entry in kept if entry["reason"] != "already removed"}
    remaining_owned: dict[str, dict] = {}
    for location, record in previous.items():
        if location not in changes and location in kept_paths:
            remaining_owned[location] = record
        elif "claims" in record and _inside(location, state) and location in kept_paths:
            remaining_owned[location] = record

    remaining_retired = {
        location: record
        for location, record in retired_origins.items()
        if location in kept_paths and _inside(location, state)
    }

    result = {
        "checkout": installation.get("checkout"),
        "revision": installation.get("revision"),
        "root": installation.get("root"),
        "routes": {} if not remaining_owned else installation.get("routes", {}),
        "owned": remaining_owned,
        "previous": None,
    }
    if "created_dirs" in installation:
        result["created_dirs"] = list(installation["created_dirs"])
    if remaining_retired:
        result["retired_origins"] = remaining_retired
    return changes, result, kept, notes, remove_state


def _classify_report(
    changes: dict,
    installation: dict,
    kept: list[dict],
    notes: list[str],
    state: Path,
    remove_state: bool,
    applied: bool,
) -> dict:
    previous = installation.get("owned", {})
    removed, restored, updated = [], [], []
    for location, change in changes.items():
        if change["current"]["kind"] == "missing":
            removed.append(location)
        elif "claims" not in previous.get(location, {}):
            restored.append(location)
        else:
            origin = previous.get(location, {}).get("origin", {})
            before = origin.get("before")
            if before is not None and change["current"] == before:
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


def _cleanup_state_locked(state: Path, lock) -> None:
    """Delete state contents while holding the lock, restoring recovery records if final removal fails."""
    pending_path = state / "pending.json"
    if not pending_path.exists():
        save_json(pending_path, {"phase": "cleanup"})
    for child in sorted(state.iterdir()):
        if child.name in CONTROL_FILES:
            continue
        if is_link(child):
            write(child, {"kind": "missing"})
        elif child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    lock.mark_cleanup()
    recovery = {
        path: snapshot(path)
        for path in (state / "bindings.json", pending_path, state / "installation.json")
        if path.exists()
    }
    try:
        (state / "bindings.json").unlink(missing_ok=True)
        (state / "installation.json").unlink(missing_ok=True)
        pending_path.unlink(missing_ok=True)
        lock.remove_dir()
    except OSError:
        for path, snap in recovery.items():
            if not path.exists():
                try:
                    write(path, snap)
                except OSError:
                    pass
        if not pending_path.exists():
            try:
                save_json(pending_path, {"phase": "cleanup"})
            except OSError:
                pass
        raise


def _cleanup_report(state: Path, notes: list[str], *, applied: bool) -> dict:
    return {
        "remove": [],
        "restore": [],
        "update": [],
        "kept": [],
        "remove_state_dir": str(state),
        "notes": notes,
        "applied": applied,
    }


def _finish_marked_cleanup(state: Path, lock, pending_path: Path) -> int:
    remaining = [
        p for p in sorted(state.iterdir())
        if p.name not in CONTROL_FILES
    ]
    if remaining:
        raise Conflict(
            f"Interrupted uninstall left unexpected path(s) in {state}: "
            + ", ".join(str(p) for p in remaining)
        )
    lock.mark_cleanup()
    (state / "bindings.json").unlink(missing_ok=True)
    (state / "installation.json").unlink(missing_ok=True)
    pending_path.unlink(missing_ok=True)
    lock.remove_dir()
    print(json.dumps(_cleanup_report(state, ["Resumed interrupted state-folder cleanup."], applied=True), indent=2))
    return 0


def run(state: Path, apply: bool) -> int:
    pending_path = state / "pending.json"
    record_path = state / "installation.json"
    if not apply:
        if pending_path.exists():
            journal = load_json(pending_path, {})
            if isinstance(journal, dict) and journal.get("phase") == "cleanup":
                raise Conflict("An interrupted uninstall is waiting to remove the state folder. "
                               "Re-run with --apply to finish.")
            raise Conflict("An interrupted change is pending. Re-run with --apply at a quiet boundary.")
        if is_cleanup_marked(state):
            raise Conflict("An interrupted uninstall is waiting to remove the state folder. "
                           "Re-run with --apply to finish.")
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
    with locked(state) as lock:
        cleanup_pending = False
        if pending_path.exists():
            journal = load_json(pending_path, {})
            if isinstance(journal, dict) and journal.get("phase") == "cleanup":
                cleanup_pending = True
                notes.append("Resumed interrupted state-folder cleanup.")
            elif recover(state):
                notes.append("Recovered an interrupted change.")
        if not record_path.exists():
            if cleanup_pending or is_cleanup_marked(state):
                return _finish_marked_cleanup(state, lock, pending_path)
            raise Conflict(f"No installation is recorded in {state}.")
        installation = load_json(record_path, {})
        changes, result, kept, plan_notes, remove_state = plan_uninstall(
            state, installation, cleanup_pending=cleanup_pending
        )
        notes.extend(plan_notes)
        commit(state, changes, result)
        if "created_dirs" in installation:
            failures = prune_dirs(installation["created_dirs"], state)
            if failures:
                if remove_state or cleanup_pending:
                    save_json(pending_path, {"phase": "cleanup"})
                for failure in failures:
                    print(f"harness: {failure}", file=sys.stderr)
                return 1
        if cleanup_pending and not remove_state:
            save_json(pending_path, {"phase": "cleanup"})
        if remove_state:
            try:
                _cleanup_state_locked(state, lock)
            except OSError as error:
                print(f"harness: could not remove state folder {state}: {error}", file=sys.stderr)
                return 1

    report = _classify_report(changes, installation, kept, notes, state, remove_state, applied=True)
    print(json.dumps(report, indent=2))
    return 0
