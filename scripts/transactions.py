"""Ownership and recovery for the installer’s file and link changes."""

from __future__ import annotations

import base64
import errno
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


def is_link(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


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


def write(path: Path, value: dict, *, backup: Path | None = None, stage_dir: Path | None = None) -> None:
    if value["kind"] == "missing":
        _remove_entry(path)
        return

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


_CLEANUP_MARKER = b"cleanup"


def is_cleanup_marked(state: Path) -> bool:
    """True when installer.lock carries the uninstall cleanup marker written before metadata deletion."""
    lock_path = state / "installer.lock"
    try:
        with lock_path.open("rb") as stream:
            stream.seek(1)
            return stream.read(len(_CLEANUP_MARKER)) == _CLEANUP_MARKER
    except OSError:
        return False


class _StateLock:
    def __init__(self, state: Path, file):
        self.state = state
        self._file = file

    def mark_cleanup(self) -> None:
        """Persist a cleanup marker after byte 0 so a hard kill before rmdir remains retryable."""
        self._file.seek(1)
        self._file.write(_CLEANUP_MARKER)
        self._file.truncate(1 + len(_CLEANUP_MARKER))
        self._file.flush()
        os.fsync(self._file.fileno())

    def remove_dir(self) -> None:
        lock_path = self.state / "installer.lock"
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class _FileDispositionInfoEx(ctypes.Structure):
                _fields_ = [("Flags", wintypes.DWORD)]

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateFileW.argtypes = [
                wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
            ]
            kernel32.CreateFileW.restype = wintypes.HANDLE
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.SetFileInformationByHandle.argtypes = [
                wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
            ]
            kernel32.SetFileInformationByHandle.restype = wintypes.BOOL

            # Open and close a separate DELETE handle so POSIX unlink removes the
            # directory entry immediately while self._file keeps the lock open.
            share = 0x00000001 | 0x00000002 | 0x00000004
            delete_handle = kernel32.CreateFileW(str(lock_path), 0x00010000, share, None, 3, 0x80, None)
            invalid = ctypes.c_void_p(-1).value
            if delete_handle in (None, invalid):
                err = ctypes.get_last_error()
                raise OSError(err, os.strerror(err), str(lock_path))
            try:
                info = _FileDispositionInfoEx(0x00000001 | 0x00000002)
                if not kernel32.SetFileInformationByHandle(delete_handle, 21, ctypes.byref(info), ctypes.sizeof(info)):
                    err = ctypes.get_last_error()
                    raise OSError(err, os.strerror(err), str(lock_path))
            finally:
                kernel32.CloseHandle(delete_handle)
        else:
            lock_path.unlink(missing_ok=True)
        self.state.rmdir()


def _open_lock_file(path: Path):
    if os.name != "nt":
        return path.open("a+b")
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    access = 0x80000000 | 0x40000000 | 0x00010000
    share = 0x00000001 | 0x00000002 | 0x00000004
    handle = kernel32.CreateFileW(str(path), access, share, None, 4, 0x80, None)
    invalid = ctypes.c_void_p(-1).value
    if handle in (None, invalid):
        err = ctypes.get_last_error()
        raise OSError(err, os.strerror(err), str(path))
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
    except OSError:
        kernel32.CloseHandle(handle)
        raise
    return os.fdopen(fd, "r+b")


@contextmanager
def locked(state: Path):
    state.mkdir(parents=True, exist_ok=True, mode=PRIVATE_DIR_MODE)
    with _open_lock_file(state / "installer.lock") as file:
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
        yield _StateLock(state, file)


def _unclaimed(claims: dict) -> bool:
    return not any(claims.get(kind) for kind in ("values", "items", "blocks", "released"))


def _inside_state(path: Path, state: Path) -> bool:
    resolved_state = state.resolve()
    try:
        return path.resolve().is_relative_to(resolved_state)
    except OSError:
        return Path(os.path.abspath(path)).is_relative_to(resolved_state)


def _missing_dirs(changes: dict, state: Path) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for location, change in changes.items():
        if change["current"]["kind"] == "missing":
            continue
        missing: list[Path] = []
        current = Path(location).parent
        while current != current.parent and not current.exists() and not is_link(current):
            if _inside_state(current, state):
                break
            missing.append(current)
            current = current.parent
        for directory in reversed(missing):
            key = str(directory)
            if key not in seen:
                seen.add(key)
                found.append(key)
    return found


def prune_dirs(dirs: list[str], state: Path) -> list[str]:
    """Remove empty non-link directories recorded in dirs, deepest first; report unexpected failures."""
    failures: list[str] = []
    ordered = sorted(dict.fromkeys(dirs), key=lambda value: len(Path(value).parts), reverse=True)
    for location in ordered:
        directory = Path(location)
        if _inside_state(directory, state) or is_link(directory):
            continue
        if not directory.exists():
            continue
        if not directory.is_dir():
            continue
        try:
            directory.rmdir()
        except OSError as error:
            if error.errno in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST):
                continue
            if getattr(error, "winerror", None) == 145:
                continue
            failures.append(f"could not remove empty directory {location}: {error}")
    return failures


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


def differences(mutations, current: dict, *, conflicts: list[dict] | None = None):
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
            try:
                original = snapshot(mutation.path)
            except Conflict as error:
                if conflicts is None:
                    raise
                conflicts.append({"path": path, "reason": str(error)})
                continue
        owned = current.get(path)
        basis = getattr(mutation, "basis", None)
        claims = getattr(mutation, "claims", None)
        origin = getattr(mutation, "origin", None)
        if (basis is not None or claims is not None) and _content(original) != basis:
            raise Conflict(f"File changed while the update was being planned; run it again: {path}")
        if claims is None and owned and "claims" in owned:
            raise Conflict(f"Ownership record and plan disagree about {path}")
        if claims is None and owned and original != owned["current"]:
            if conflicts is None:
                raise Conflict(f"Managed file changed since the last apply: {path}")
            reason = "already removed" if original["kind"] == "missing" else "changed since install"
            conflicts.append({"path": path, "reason": reason})
            continue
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
                if origin is not None:
                    entry["origin"] = origin
            (deferred if converting else changes)[path] = entry
    for path, owned in current.items():
        if path in planned or "claims" in owned:
            continue
        try:
            observed = snapshot(Path(path))
        except Conflict as error:
            if conflicts is None:
                raise
            conflicts.append({"path": path, "reason": str(error)})
            continue
        if observed != owned["current"]:
            if conflicts is None:
                raise Conflict(f"Managed file changed since the last apply: {path}")
            reason = "already removed" if observed["kind"] == "missing" else "changed since install"
            conflicts.append({"path": path, "reason": reason})
            continue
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
    if journal.get("phase") == "cleanup":
        raise Conflict("An interrupted uninstall is waiting to remove the state folder. "
                       "Re-run harness.py uninstall --apply to finish.")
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
    if load_json(state / "installation.json") == journal["result"]:
        for stage in active_staging:
            _remove_staging_dir(stage)
        for path_str, backup in backups.items():
            change = changes.get(path_str)
            if change is None:
                continue
            if (backup.exists() or is_link(backup)) and snapshot(backup) == change["before"] and snapshot(Path(path_str)) == change["current"]:
                _remove_entry(backup)
        failures = prune_dirs(journal.get("prune_dirs", []), state)
        if failures:
            raise Conflict("\n".join(failures))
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
        failures = prune_dirs(journal.get("created_dirs", []), state)
        if failures:
            raise Conflict("\n".join(failures))
    journal_path.unlink()
    return True


def commit(state: Path, changes: dict, result: dict, *, prune_after: list[str] | None = None) -> None:
    prune_list = list(prune_after or [])
    if not changes and not prune_list:
        save_json(state / "installation.json", result)
        return
    copy_children = _index_copy_children(changes)
    tx_id = secrets.token_hex(6)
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
    newly_created = _missing_dirs(changes, state)
    if "created_dirs" in result:
        merged_dirs = list(dict.fromkeys([*result["created_dirs"], *newly_created]))
        result = {**result, "created_dirs": merged_dirs}
    journal = {"tx_id": tx_id, "changes": changes, "result": result, "created_dirs": newly_created}
    if prune_list:
        journal["prune_dirs"] = prune_list
    if backups:
        journal["backups"] = {key: str(value) for key, value in backups.items()}
    if staging:
        journal["staging"] = {key: str(value) for key, value in staging.items()}
    save_json(state / "pending.json", journal)
    try:
        for path_str, change in changes.items():
            path = Path(path_str)
            if not _copy_dir_matches(path, change, copy_children.get(path_str, {}), directions=("forward",)) and snapshot(path) != change["before"]:
                raise Conflict(f"File changed during apply: {path}")
            if change["current"] != change["before"]:
                stage_dir = staging.get(str(path.parent)) if change["current"]["kind"] != "missing" else None
                write(path, change["current"], backup=backups.get(path_str), stage_dir=stage_dir)
        save_json(state / "installation.json", result)
    except (OSError, ValueError):
        recover(state)
        raise
    if prune_list:
        failures = prune_dirs(prune_list, state)
        if failures:
            raise Conflict("\n".join(failures))
    (state / "pending.json").unlink()


def history(
    prior: dict, changes: dict, *, checkout: str, revision: str, root: Path, routes: dict,
    mutations=None,
) -> dict:
    owned = prior.get("owned", {}).copy()
    has_retired_origins = "retired_origins" in prior
    retired_origins = {
        key: dict(value) for key, value in prior.get("retired_origins", {}).items()
    }
    for path, change in changes.items():
        if "claims" in change:
            claims = change["claims"]
            if any(claims.get(kind) for kind in ("values", "items", "blocks", "released")):
                entry = {"routes": change["routes"], "format": change["format"], "claims": claims}
                origin = change.get("origin")
                if origin is None:
                    origin = owned.get(path, {}).get("origin")
                if origin is None:
                    origin = retired_origins.get(path, {}).get("origin")
                if origin is not None:
                    entry["origin"] = origin
                owned[path] = entry
                retired_origins.pop(path, None)
            else:
                origin = change.get("origin")
                if origin is None:
                    origin = owned.get(path, {}).get("origin")
                if origin is None:
                    origin = retired_origins.get(path, {}).get("origin")
                owned.pop(path, None)
                if origin is not None:
                    retired_origins[path] = {
                        "origin": origin,
                        "format": change["format"],
                        "routes": list(change["routes"]),
                    }
                    has_retired_origins = True
            continue
        existing = owned.get(path)
        before = existing["before"] if existing else change["before"]
        if change["current"] == before:
            owned.pop(path, None)
        else:
            owned[path] = {**change, "before": before}
    if mutations is not None:
        for mutation in mutations:
            path = str(mutation.path)
            origin = getattr(mutation, "origin", None)
            if path in changes or origin is None:
                continue
            if path in owned and "claims" in owned[path]:
                if owned[path].get("origin") != origin:
                    owned[path] = {**owned[path], "origin": origin}
            elif path in retired_origins and retired_origins[path].get("origin") != origin:
                retired_origins[path] = {**retired_origins[path], "origin": origin}
    has_created_dirs = "created_dirs" in prior or not prior.get("owned")
    prior_dirs = list(prior.get("created_dirs", []))
    previous = (
        {
            "checkout": prior.get("checkout", checkout),
            "revision": prior.get("revision"),
            "root": prior.get("root"),
            "routes": prior.get("routes", {}),
            "owned": prior.get("owned", {}),
            "changes": changes,
            **({"created_dirs": prior_dirs} if has_created_dirs else {}),
            **({"retired_origins": dict(prior.get("retired_origins", {}))} if "retired_origins" in prior else {}),
        }
        if changes
        else prior.get("previous")
    )
    record = {
        "checkout": checkout,
        "revision": revision,
        "root": str(root),
        "routes": routes,
        "owned": owned,
        "previous": previous,
    }
    if has_created_dirs:
        record["created_dirs"] = list(prior_dirs)
    if has_retired_origins:
        record["retired_origins"] = retired_origins
    return record


def restore(state: Path, installation: dict) -> None:
    prior = installation.get("previous")
    if not prior:
        raise Conflict("No previous installation is recorded.")
    changes = {
        path: {"before": change["current"], "current": change["before"],
               "routes": change.get("routes", [])}
        for path, change in reversed(list(prior["changes"].items()))
        if change["before"] != change["current"]
    }
    target = {key: value for key, value in prior.items() if key != "changes"} | {"previous": None}
    to_prune: list[str] = []
    if "created_dirs" in installation and "created_dirs" in prior:
        prior_set = set(prior["created_dirs"])
        to_prune = [d for d in installation["created_dirs"] if d not in prior_set]
    commit(state, changes, target, prune_after=to_prune)
