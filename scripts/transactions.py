"""Ownership and recovery for the installer’s file and link changes."""

from __future__ import annotations

import base64
import errno
import json
import os
import secrets
import shutil
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path


class Conflict(ValueError):
    pass


def _file_mode(mode: int) -> int:
    if os.name == "nt":
        # Windows chmod controls only the read-only attribute.
        return 0o644 if mode & stat.S_IWRITE else 0o444
    return stat.S_IMODE(mode)


def is_link(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def snapshot(path: Path) -> dict:
    if path.is_symlink():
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
def staging_dir(parent: Path, prefix: str):
    """A scratch folder in parent; on Windows it inherits parent's permissions so moved-out files stay readable."""
    if os.name != "nt":
        with tempfile.TemporaryDirectory(prefix=prefix, dir=parent) as scratch:
            yield Path(scratch)
        return
    # Python 3.12.4+ makes mkdtemp folders private on Windows (CVE-2024-4030); files moved out keep that ACL.
    scratch = parent / f"{prefix}{secrets.token_hex(6)}"
    scratch.mkdir()
    try:
        yield scratch
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def write(path: Path, value: dict) -> None:
    if value["kind"] == "missing":
        if path.is_symlink() and os.name == "nt" and path.is_dir():
            path.rmdir()
        else:
            path.unlink(missing_ok=True)
        return

    path.parent.mkdir(parents=True, exist_ok=True)
    with staging_dir(path.parent, ".harness-") as scratch:
        staged = scratch / "entry"
        if value["kind"] == "link":
            target = Path(value["target"])
            staged.symlink_to(target, target_is_directory=target.is_dir())
        else:
            with staged.open("xb") as stream:
                stream.write(base64.b64decode(value["data"]))
                stream.flush()
                os.fsync(stream.fileno())
            staged.chmod(value["mode"])
        if os.name == "nt" and path.is_symlink() and path.is_dir():
            path.rmdir()
        os.replace(staged, path)


def load_json(path: Path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def save_json(path: Path, value) -> None:
    data = (json.dumps(value, indent=2) + "\n").encode("utf-8")
    write(path, {"kind": "file", "data": base64.b64encode(data).decode(), "mode": 0o600})


class _StateLock:
    def __init__(self, state: Path, file):
        self.state = state
        self._file = file

    def remove_dir(self) -> None:
        lock_path = self.state / "installer.lock"
        if os.name == "nt":
            import ctypes
            import msvcrt
            from ctypes import wintypes

            class _FileDispositionInfoEx(ctypes.Structure):
                _fields_ = [("Flags", wintypes.DWORD)]

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.SetFileInformationByHandle.argtypes = [
                wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
            ]
            kernel32.SetFileInformationByHandle.restype = wintypes.BOOL
            info = _FileDispositionInfoEx(0x00000001 | 0x00000002)
            handle = msvcrt.get_osfhandle(self._file.fileno())
            if not kernel32.SetFileInformationByHandle(handle, 21, ctypes.byref(info), ctypes.sizeof(info)):
                err = ctypes.get_last_error()
                raise OSError(err, os.strerror(err), str(lock_path))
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


def differences(mutations, current: dict, *, conflicts: list[dict] | None = None):
    changes = {}
    for mutation in mutations:
        path = str(mutation.path)
        if path in changes:
            raise Conflict(f"Multiple planned changes for {path}")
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
                or owned.get("routes") != list(mutation.routes)
                or (origin is not None and owned.get("origin") != origin)))
        if claims is None and owned is not None and owned.get("routes") != list(mutation.routes):
            record_changed = True
        if proposed != original or record_changed:
            changes[path] = {
                "before": original,
                "current": proposed,
                "routes": list(mutation.routes),
            }
            if claims is not None:
                changes[path] |= {"claims": claims, "format": mutation.fmt}
                if origin is not None:
                    changes[path]["origin"] = origin
    planned = {str(mutation.path) for mutation in mutations}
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
    return changes


def recover(state: Path) -> bool:
    journal_path = state / "pending.json"
    journal = load_json(journal_path)
    if journal is None:
        return False
    if journal.get("phase") == "cleanup":
        raise Conflict("An interrupted uninstall is waiting to remove the state folder. "
                       "Re-run harness.py uninstall --apply to finish.")
    if load_json(state / "installation.json") != journal["result"]:
        changes = journal["changes"]
        for path, change in changes.items():
            if snapshot(Path(path)) not in (change["before"], change["current"]):
                raise Conflict(f"Interrupted update conflicts with a local edit: {path}")
        for path, change in reversed(list(changes.items())):
            if snapshot(Path(path)) != change["before"]:
                write(Path(path), change["before"])
        prune_dirs(journal.get("created_dirs", []), state)
    journal_path.unlink()
    return True


def commit(state: Path, changes: dict, result: dict) -> None:
    if not changes:
        save_json(state / "installation.json", result)
        return
    for path, change in changes.items():
        if snapshot(Path(path)) != change["before"]:
            raise Conflict(f"File changed after planning: {path}")
    newly_created = _missing_dirs(changes, state)
    if "created_dirs" in result:
        merged_dirs = list(dict.fromkeys([*result["created_dirs"], *newly_created]))
        result = {**result, "created_dirs": merged_dirs}
    save_json(state / "pending.json", {"changes": changes, "result": result, "created_dirs": newly_created})
    try:
        for path, change in changes.items():
            if snapshot(Path(path)) != change["before"]:
                raise Conflict(f"File changed during apply: {path}")
            if change["current"] != change["before"]:
                write(Path(path), change["current"])
        save_json(state / "installation.json", result)
    except (OSError, ValueError):
        recover(state)
        raise
    (state / "pending.json").unlink()


def history(prior: dict, changes: dict, *, checkout: str, revision: str, root: Path, routes: dict) -> dict:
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
    commit(state, changes, target)
    if "created_dirs" in installation and "created_dirs" in prior:
        prior_set = set(prior["created_dirs"])
        to_prune = [d for d in installation["created_dirs"] if d not in prior_set]
        prune_dirs(to_prune, state)
