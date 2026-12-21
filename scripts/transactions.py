"""Ownership and recovery for the installer’s file and link changes."""

from __future__ import annotations

import base64
import json
import os
import secrets
import shutil
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path


class Conflict(ValueError):
    pass


def is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _is_windows() -> bool:
    return os.name == "nt"


def _aside_path(path: Path, tx_id: str | None = None) -> Path:
    if tx_id is None:
        tx_id = secrets.token_hex(6)
    return path.with_name(f".{path.name}.harness-old-{tx_id}")


def _staging_path(parent: Path, tx_id: str) -> Path:
    return parent / f".harness-{tx_id}"


def _valid_staging_dir(stage: Path) -> bool:
    if is_link(stage) or not stage.is_dir():
        return False
    for entry in stage.iterdir():
        if entry.name != "entry":
            return False
        if is_link(entry) or stat.S_ISREG(entry.lstat().st_mode):
            continue
        if not (entry.is_dir() and not any(entry.iterdir())):
            return False
    return True


def _remove_staging_dir(stage: Path) -> None:
    if not (stage.exists() or is_link(stage)):
        return
    if not _valid_staging_dir(stage):
        raise Conflict(f"Temporary staging directory conflicts with a local edit: {stage}")
    entry = stage / "entry"
    if is_link(entry) or entry.is_file():
        _remove_entry(entry)
    elif entry.is_dir():
        entry.rmdir()
    stage.rmdir()


def _remove_entry(path: Path) -> None:
    if os.name == "nt" and (path.is_junction() or (path.is_symlink() and path.is_dir())):
        path.rmdir()
    else:
        path.unlink(missing_ok=True)


def _create_link(link: Path, target: Path) -> None:
    if os.name == "nt" and (target.is_dir() or not target.exists()):
        if target.is_dir():
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(target)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
        return
    link.symlink_to(target, target_is_directory=target.is_dir())


def _remove_empty_tree(path: Path) -> None:
    for entry in sorted(path.rglob("*"), reverse=True):
        if entry.is_dir() and not is_link(entry):
            entry.rmdir()
    path.rmdir()


def _file_mode(mode: int) -> int:
    if os.name == "nt":
        # Windows chmod controls only the read-only attribute.
        return 0o644 if mode & stat.S_IWRITE else 0o444
    return stat.S_IMODE(mode)


def snapshot(path: Path) -> dict:
    if is_link(path):
        target = os.readlink(path)
        if os.name == "nt":
            if target.startswith("\\\\?\\UNC\\"):
                target = "\\\\" + target[8:]
            else:
                target = target.removeprefix("\\\\?\\")
        return {"kind": "link", "target": target}
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        return {"kind": "missing"}
    if not stat.S_ISREG(mode):
        raise Conflict(f"Expected a file or link at {path}")
    return {
        "kind": "file",
        "data": base64.b64encode(path.read_bytes()).decode("ascii"),
        "mode": _file_mode(mode),
    }


def _content(value: dict) -> bytes | None:
    if value["kind"] == "file":
        return base64.b64decode(value["data"])
    return None


def desired(mutation, current: dict) -> dict:
    if mutation.link is not None:
        return {"kind": "link", "target": str(mutation.link)}
    if mutation.content is None:
        return {"kind": "missing"}
    return {
        "kind": "file",
        "data": base64.b64encode(mutation.content).decode("ascii"),
        "mode": _file_mode(getattr(mutation, "mode", None) or current.get("mode", 0o644)),
    }


PRIVATE_DIR_MODE = 0o700 if os.name != "nt" else 0o777


@contextmanager
def staging_dir(parent: Path, prefix: str, *, path: Path | None = None):
    """A scratch folder in parent; on Windows it inherits parent's permissions so moved-out files stay readable."""
    if path is None and os.name != "nt":
        with tempfile.TemporaryDirectory(prefix=prefix, dir=parent) as scratch:
            yield Path(scratch)
        return
    if path is not None:
        if path.exists() or is_link(path):
            raise Conflict(f"Temporary staging directory already exists at {path}")
        scratch = path
    else:
        # Python 3.12.4+ makes mkdtemp folders private on Windows (CVE-2024-4030); files moved out keep that ACL.
        scratch = parent / f"{prefix}{secrets.token_hex(6)}"
    scratch.mkdir(mode=PRIVATE_DIR_MODE)
    try:
        yield scratch
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _required_dirs(root: Path, paths) -> set[Path]:
    dirs: set[Path] = set()
    for entry in paths:
        parent = Path(entry).parent
        while parent != root and parent.is_relative_to(root):
            dirs.add(parent)
            parent = parent.parent
    return dirs


def _swap_dir_link(staged: Path, path: Path, backup: Path | None = None) -> None:
    """Rename the old directory link aside before placing the new one.

    NTFS cannot atomically replace a junction, so path is briefly absent between the two renames;
    recover() handles both forward and reverse aside states from the journal.
    """
    aside = backup if backup is not None else _aside_path(path)
    if aside.exists() or is_link(aside):
        raise Conflict(f"Temporary link backup already exists at {aside}")
    os.replace(path, aside)
    try:
        os.replace(staged, path)
    except OSError:
        if not (path.exists() or is_link(path)) and is_link(aside):
            try:
                os.replace(aside, path)
            except OSError:
                pass
        raise
    _remove_entry(aside)


def _missing_ancestors(directory: Path) -> list[Path]:
    missing: list[Path] = []
    cur = directory
    while not cur.exists() and not is_link(cur):
        missing.append(cur)
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return missing


def remove_empty_dirs(dirs, *, exclude: tuple[Path, ...] = ()) -> list[str]:
    removed: list[str] = []
    for item in sorted(set(dirs), key=lambda p: len(Path(p).parts), reverse=True):
        path = Path(item)
        if any(path == root or path.is_relative_to(root) for root in exclude):
            continue
        if is_link(path) or not path.is_dir():
            continue
        try:
            path.rmdir()
        except OSError:
            continue
        removed.append(item)
    return removed


def write(path: Path, value: dict, *, backup: Path | None = None, stage_dir: Path | None = None,
          created_dirs: set[str] | None = None) -> None:
    if value["kind"] == "missing":
        _remove_entry(path)
        return

    if created_dirs is not None:
        for missing in _missing_ancestors(path.parent):
            created_dirs.add(str(missing))
    path.parent.mkdir(parents=True, exist_ok=True)
    with staging_dir(path.parent, ".harness-", path=stage_dir) as scratch:
        staged = scratch / "entry"
        if value["kind"] == "link":
            _create_link(staged, Path(value["target"]))
        else:
            with staged.open("xb") as stream:
                stream.write(base64.b64decode(value["data"]))
                stream.flush()
                os.fsync(stream.fileno())
            staged.chmod(value["mode"])
        if value["kind"] == "link" and not is_link(path) and path.is_dir():
            _remove_empty_tree(path)
        if _is_windows() and is_link(path) and (path.is_junction() or path.is_dir()):
            _swap_dir_link(staged, path, backup=backup)
        else:
            os.replace(staged, path)


def load_json(path: Path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def save_json(path: Path, value) -> None:
    data = (json.dumps(value, indent=2) + "\n").encode("utf-8")
    write(path, {"kind": "file", "data": base64.b64encode(data).decode(), "mode": 0o600})


@contextmanager
def locked(state: Path):
    state.mkdir(parents=True, exist_ok=True, mode=PRIVATE_DIR_MODE)
    with (state / "installer.lock").open("a+b") as file:
        file.seek(0)
        if not file.read(1):
            file.write(b"\0")
            file.flush()
        file.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _unclaimed(claims: dict) -> bool:
    return not any(claims.get(kind) for kind in ("values", "items", "blocks", "released"))


def _copy_dir_children(path: Path, current: dict, planned: set[str]) -> list[str] | None:
    if is_link(path) or not path.is_dir():
        return None
    children = []
    for entry in path.rglob("*"):
        if entry.is_dir() and not is_link(entry):
            continue
        key = str(entry)
        owned = current.get(key)
        if key in planned or owned is None or "claims" in owned or owned.get("before", {}).get("kind") != "missing":
            return None
        children.append(key)
    if not children:
        return None
    return children


def _link_ancestors_in(path: Path, changes: dict) -> list[tuple[Path, dict]]:
    found = []
    for parent in path.parents:
        change = changes.get(str(parent))
        if change and (change["before"]["kind"] == "link" or change["current"]["kind"] == "link"):
            found.append((parent, change))
    return found


def _uses_link_backup(change: dict) -> bool:
    return change["before"]["kind"] == "link" and change["current"]["kind"] != "missing"


def _is_copy_dir_change(change: dict) -> str | None:
    if change["before"]["kind"] == "missing" and change["current"]["kind"] == "link":
        return "forward"
    if change["before"]["kind"] == "link" and change["current"]["kind"] == "missing":
        return "reverse"
    return None


def _index_copy_children(changes: dict) -> dict[str, dict[str, dict]]:
    indexed: dict[str, dict[str, dict]] = {
        path_str: {}
        for path_str, change in changes.items()
        if _is_copy_dir_change(change) is not None
    }
    if not indexed:
        return indexed
    for path_str, change in changes.items():
        for parent in Path(path_str).parents:
            children = indexed.get(str(parent))
            if children is not None:
                children[path_str] = change
    return indexed


def _copy_dir_matches(
    path: Path,
    change: dict,
    children: dict[str, dict],
    *,
    directions: tuple[str, ...] = ("forward", "reverse"),
    staging: set[Path] | frozenset[Path] = frozenset(),
) -> bool:
    direction = _is_copy_dir_change(change)
    if direction not in directions or is_link(path) or not path.is_dir() or not children:
        return False
    for child in children.values():
        if direction == "forward":
            if child["before"]["kind"] == "missing" or child["current"]["kind"] != "missing":
                return False
        elif child["before"]["kind"] != "missing" or child["current"]["kind"] == "missing":
            return False
    required_dirs = _required_dirs(path, children)
    for entry in path.rglob("*"):
        if entry in staging and entry.is_dir() and not is_link(entry):
            continue
        if entry.parent in staging and entry.name == "entry":
            continue
        if entry.is_dir() and not is_link(entry):
            if entry not in required_dirs and any(not p.is_dir() or is_link(p) for p in entry.rglob("*")):
                return False
            continue
        child = children.get(str(entry))
        if child is None or snapshot(entry) not in (child["before"], child["current"]):
            return False
    return True


def _unlinked_staging_dirs(staging: dict[str, Path], changes: dict) -> list[Path]:
    return [
        stage
        for stage in staging.values()
        if not any(is_link(anc) for anc, _ in _link_ancestors_in(stage, changes))
    ]


def _covered_by_link_ancestor(path: Path, change: dict, changes: dict, *, allow_current: bool) -> bool:
    for anc, anc_change in _link_ancestors_in(path, changes):
        if not is_link(anc):
            continue
        if (
            allow_current
            and change["current"]["kind"] == "missing"
            and anc_change["current"]["kind"] == "link"
            and snapshot(anc) == anc_change["current"]
        ):
            return True
        if (
            change["before"]["kind"] == "missing"
            and anc_change["before"]["kind"] == "link"
            and snapshot(anc) == anc_change["before"]
        ):
            return True
    return False


def differences(mutations, current: dict):
    planned = {str(mutation.path) for mutation in mutations}
    changes = {}
    deferred = {}
    for mutation in mutations:
        path = str(mutation.path)
        if path in changes or path in deferred:
            raise Conflict(f"Multiple planned changes for {path}")
        converting = mutation.link is not None and not is_link(mutation.path) and mutation.path.is_dir()
        if converting:
            children = _copy_dir_children(mutation.path, current, planned)
            if children is None:
                raise Conflict(f"Expected a file or link at {path}")
            for child in children:
                observed = snapshot(Path(child))
                if observed != current[child]["current"]:
                    raise Conflict(f"Managed file changed since the last apply: {child}")
            original = {"kind": "missing"}
        else:
            original = snapshot(mutation.path)
        owned = current.get(path)
        basis = getattr(mutation, "basis", None)
        claims = getattr(mutation, "claims", None)
        if (basis is not None or claims is not None) and _content(original) != basis:
            raise Conflict(f"File changed while the update was being planned; run it again: {path}")
        if claims is None and owned and "claims" in owned:
            raise Conflict(f"Ownership record and plan disagree about {path}")
        if claims is None and owned and original != owned["current"]:
            raise Conflict(f"Managed file changed since the last apply: {path}")
        proposed = desired(mutation, original)
        if mutation.content is None and claims is not None and original["kind"] == "missing":
            proposed = original
        record_changed = claims is not None and (
            (owned is None and not _unclaimed(claims)) or owned is not None and (
                owned.get("claims") != claims or owned.get("format") != mutation.fmt
                or owned.get("routes") != list(mutation.routes)))
        if claims is None and owned is not None and owned.get("routes") != list(mutation.routes):
            record_changed = True
        if proposed != original or record_changed:
            entry = {
                "before": original,
                "current": proposed,
                "routes": list(mutation.routes),
            }
            if claims is not None:
                entry |= {"claims": claims, "format": mutation.fmt}
            (deferred if converting else changes)[path] = entry
    for path, owned in current.items():
        if path in planned or "claims" in owned:
            continue
        observed = snapshot(Path(path))
        if observed != owned["current"]:
            raise Conflict(f"Managed file changed since the last apply: {path}")
        if owned["before"] != observed:
            changes[path] = {
                "before": observed,
                "current": owned["before"],
                "routes": sorted(owned["routes"]),
            }
    changes.update(deferred)
    return changes


def recover(state: Path) -> bool:
    journal_path = state / "pending.json"
    journal = load_json(journal_path)
    if journal is None:
        return False
    changes = journal["changes"]
    backups = {key: Path(value) for key, value in journal.get("backups", {}).items()}
    staging = {key: Path(value) for key, value in journal.get("staging", {}).items()}
    tx_id = journal.get("tx_id") or secrets.token_hex(6)
    copy_children = _index_copy_children(changes)
    active_staging = _unlinked_staging_dirs(staging, changes)
    staging_set = set(active_staging)

    def ensure_staging(parent: Path) -> Path:
        parent_str = str(parent)
        stage = staging.get(parent_str)
        if stage is None:
            stage = _staging_path(parent, tx_id)
            if stage.exists() or is_link(stage):
                raise Conflict(f"Temporary staging directory already exists at {stage}")
            staging[parent_str] = stage
            journal["tx_id"] = tx_id
            journal["staging"] = {key: str(value) for key, value in staging.items()}
            save_json(journal_path, journal)
        return stage

    for stage in active_staging:
        if (stage.exists() or is_link(stage)) and not _valid_staging_dir(stage):
            raise Conflict(f"Temporary staging directory conflicts with a local edit: {stage}")
    journal_result = journal.get("result")
    journal_tx = journal_result.get("tx_id") if isinstance(journal_result, dict) else None
    installed = load_json(state / "installation.json")
    if journal_tx:
        committed = isinstance(installed, dict) and installed.get("tx_id") == journal_tx
    else:
        committed = installed == journal_result
    if committed:
        for stage in active_staging:
            _remove_staging_dir(stage)
        for path_str, backup in backups.items():
            change = changes.get(path_str)
            if change is None:
                continue
            if (backup.exists() or is_link(backup)) and snapshot(backup) == change["before"] and snapshot(Path(path_str)) == change["current"]:
                _remove_entry(backup)
    else:
        for path_str, change in changes.items():
            path = Path(path_str)
            if _covered_by_link_ancestor(path, change, changes, allow_current=True):
                continue
            if _copy_dir_matches(path, change, copy_children.get(path_str, {}), staging=staging_set):
                continue
            live = snapshot(path)
            backup = backups.get(path_str)
            if backup is not None and (backup.exists() or is_link(backup)):
                saved = snapshot(backup)
                forward_ok = saved == change["before"] and live in ({"kind": "missing"}, change["current"])
                reverse_ok = saved == change["current"] and live in ({"kind": "missing"}, change["before"])
                if not (forward_ok or reverse_ok):
                    raise Conflict(f"Interrupted update conflicts with a local edit: {path}")
            elif live not in (change["before"], change["current"]):
                raise Conflict(f"Interrupted update conflicts with a local edit: {path}")
        for stage in active_staging:
            _remove_staging_dir(stage)
        for path_str, change in reversed(list(changes.items())):
            path = Path(path_str)
            if _covered_by_link_ancestor(path, change, changes, allow_current=False):
                continue
            backup = backups.get(path_str)
            if backup is not None and (backup.exists() or is_link(backup)):
                live = snapshot(path)
                saved = snapshot(backup)
                if saved == change["before"]:
                    if live["kind"] == "missing":
                        os.replace(backup, path)
                    elif live == change["current"]:
                        _remove_entry(path)
                        os.replace(backup, path)
                elif saved == change["current"]:
                    if live["kind"] == "missing":
                        stage_dir = ensure_staging(path.parent) if change["before"]["kind"] != "missing" else None
                        write(path, change["before"], backup=backup, stage_dir=stage_dir)
                        _remove_entry(backup)
                    elif live == change["before"]:
                        _remove_entry(backup)
                continue
            direction = _is_copy_dir_change(change)
            if direction is not None and _copy_dir_matches(path, change, copy_children.get(path_str, {})):
                if direction == "reverse":
                    write(path, change["before"], stage_dir=ensure_staging(path.parent))
                continue
            if snapshot(path) != change["before"]:
                stage_dir = ensure_staging(path.parent) if change["before"]["kind"] != "missing" else None
                if _is_windows() and _uses_link_backup(change):
                    if backup is None:
                        backup = _aside_path(path, tx_id)
                        if backup.exists() or is_link(backup):
                            raise Conflict(f"Temporary link backup already exists at {backup}")
                        backups[path_str] = backup
                        journal["tx_id"] = tx_id
                        journal["backups"] = {key: str(value) for key, value in backups.items()}
                        save_json(journal_path, journal)
                    write(path, change["before"], backup=backup, stage_dir=stage_dir)
                else:
                    write(path, change["before"], stage_dir=stage_dir)
        journal_dirs = journal.get("created_dirs", [])
        if journal_dirs:
            remove_empty_dirs(journal_dirs, exclude=(state,))
    journal_path.unlink()
    return True


def commit(state: Path, changes: dict, result: dict) -> None:
    if not changes:
        save_json(state / "installation.json", result)
        return
    copy_children = _index_copy_children(changes)
    tx_id = secrets.token_hex(6)
    result = {**result, "tx_id": tx_id}
    backups: dict[str, Path] = {}
    staging: dict[str, Path] = {}
    for path_str, change in changes.items():
        path = Path(path_str)
        if change["before"]["kind"] == "missing" and any(
            is_link(anc) and anc_change["before"]["kind"] == "link" and anc_change["current"]["kind"] == "missing"
            for anc, anc_change in _link_ancestors_in(path, changes)
        ):
            continue
        if _copy_dir_matches(path, change, copy_children.get(path_str, {}), directions=("forward",)):
            continue
        if snapshot(path) != change["before"]:
            raise Conflict(f"File changed after planning: {path}")
        if _is_windows() and _uses_link_backup(change):
            backup = _aside_path(path, tx_id)
            if backup.exists() or is_link(backup):
                raise Conflict(f"Temporary link backup already exists at {backup}")
            backups[path_str] = backup
    for path_str, change in changes.items():
        if change["current"] == change["before"]:
            continue
        parent = Path(path_str).parent
        parent_str = str(parent)
        if parent_str in staging:
            continue
        stage = _staging_path(parent, tx_id)
        if not any(is_link(anc) for anc, _ in _link_ancestors_in(stage, changes)):
            if stage.exists() or is_link(stage):
                raise Conflict(f"Temporary staging directory already exists at {stage}")
        staging[parent_str] = stage
    new_dirs: set[str] = set()
    for path_str, change in changes.items():
        if change["current"] != change["before"] and change["current"]["kind"] != "missing":
            for missing in _missing_ancestors(Path(path_str).parent):
                new_dirs.add(str(missing))
    if new_dirs:
        result = {**result, "created_dirs": sorted(set(result.get("created_dirs", [])) | new_dirs)}
    journal = {"tx_id": tx_id, "changes": changes, "result": result}
    if backups:
        journal["backups"] = {key: str(value) for key, value in backups.items()}
    if staging:
        journal["staging"] = {key: str(value) for key, value in staging.items()}
    if new_dirs:
        journal["created_dirs"] = sorted(new_dirs)
    save_json(state / "pending.json", journal)
    try:
        for path_str, change in changes.items():
            path = Path(path_str)
            if not _copy_dir_matches(path, change, copy_children.get(path_str, {}), directions=("forward",)) and snapshot(path) != change["before"]:
                raise Conflict(f"File changed during apply: {path}")
            if change["current"] != change["before"]:
                stage_dir = staging.get(str(path.parent)) if change["current"]["kind"] != "missing" else None
                write(path, change["current"], backup=backups.get(path_str), stage_dir=stage_dir,
                      created_dirs=new_dirs)
        if new_dirs:
            merged_dirs = sorted(set(result.get("created_dirs", [])) | new_dirs)
            if merged_dirs != result.get("created_dirs"):
                result = {**result, "created_dirs": merged_dirs}
        save_json(state / "installation.json", result)
    except (OSError, ValueError):
        recover(state)
        raise
    (state / "pending.json").unlink()


def previous_revision(installation: dict) -> str | None:
    if "previous_revision" in installation:
        return installation["previous_revision"] or None
    prior = installation.get("previous")
    if isinstance(prior, dict):
        return prior.get("revision") or None
    return None


def _has_active_claims(claims: dict) -> bool:
    return any(claims.get(kind) for kind in ("values", "items", "blocks", "released"))


def _has_leftover_evidence(claims: dict) -> bool:
    return claims.get("created") is True or bool(claims.get("containers")) or bool(claims.get("released"))


def history(prior: dict, changes: dict, *, checkout: str, revision: str, root: Path, routes: dict) -> dict:
    owned = prior.get("owned", {}).copy()
    retired = {
        path: entry for path, entry in prior.get("retired_evidence", {}).items()
        if path not in owned and (Path(path).exists() or is_link(Path(path)))
    }
    for path, change in changes.items():
        if "claims" in change:
            claims = change["claims"]
            if change["current"]["kind"] == "missing":
                owned.pop(path, None)
                retired.pop(path, None)
            elif not claims.get("retired") and _has_active_claims(claims):
                owned[path] = {"routes": change["routes"], "format": change["format"], "claims": claims}
                retired.pop(path, None)
            elif _has_leftover_evidence(claims):
                clean = {k: v for k, v in claims.items() if k != "retired"}
                owned.pop(path, None)
                retired[path] = {"routes": change["routes"], "format": change["format"], "claims": clean}
            else:
                owned.pop(path, None)
                retired.pop(path, None)
            continue
        existing = owned.get(path)
        before = existing["before"] if existing else change["before"]
        if change["current"] == before:
            owned.pop(path, None)
        else:
            owned[path] = {**change, "before": before}
    prior_revision = prior.get("revision")
    prev_rev = prior_revision if changes and prior_revision and prior_revision != revision else previous_revision(prior)
    record = {
        "checkout": checkout,
        "revision": revision,
        "root": str(root),
        "routes": routes,
        "owned": owned,
        "previous_revision": prev_rev,
    }
    if retired:
        record["retired_evidence"] = retired
    created_dirs = [d for d in prior.get("created_dirs", []) if Path(d).is_dir() and not is_link(Path(d))]
    if created_dirs:
        record["created_dirs"] = sorted(set(created_dirs))
    return record
