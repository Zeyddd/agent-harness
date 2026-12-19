"""Ownership and recovery for the installer’s file and link changes."""

from __future__ import annotations

import base64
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


def differences(mutations, current: dict):
    changes = {}
    for mutation in mutations:
        path = str(mutation.path)
        if path in changes:
            raise Conflict(f"Multiple planned changes for {path}")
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
            changes[path] = {
                "before": original,
                "current": proposed,
                "routes": list(mutation.routes),
            }
            if claims is not None:
                changes[path] |= {"claims": claims, "format": mutation.fmt}
    planned = {str(mutation.path) for mutation in mutations}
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
    return changes


def recover(state: Path) -> bool:
    journal_path = state / "pending.json"
    journal = load_json(journal_path)
    if journal is None:
        return False
    if load_json(state / "installation.json") != journal["result"]:
        changes = journal["changes"]
        for path, change in changes.items():
            if snapshot(Path(path)) not in (change["before"], change["current"]):
                raise Conflict(f"Interrupted update conflicts with a local edit: {path}")
        for path, change in reversed(list(changes.items())):
            if snapshot(Path(path)) != change["before"]:
                write(Path(path), change["before"])
    journal_path.unlink()
    return True


def commit(state: Path, changes: dict, result: dict) -> None:
    if not changes:
        save_json(state / "installation.json", result)
        return
    for path, change in changes.items():
        if snapshot(Path(path)) != change["before"]:
            raise Conflict(f"File changed after planning: {path}")
    save_json(state / "pending.json", {"changes": changes, "result": result})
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
    for path, change in changes.items():
        if "claims" in change:
            claims = change["claims"]
            if any(claims.get(kind) for kind in ("values", "items", "blocks", "released")):
                owned[path] = {"routes": change["routes"], "format": change["format"], "claims": claims}
            else:
                owned.pop(path, None)
            continue
        existing = owned.get(path)
        before = existing["before"] if existing else change["before"]
        if change["current"] == before:
            owned.pop(path, None)
        else:
            owned[path] = {**change, "before": before}
    return {
        "checkout": checkout,
        "revision": revision,
        "root": str(root),
        "routes": routes,
        "owned": owned,
        "previous": (
            {
                "checkout": prior.get("checkout", checkout),
                "revision": prior.get("revision"),
                "root": prior.get("root"),
                "routes": prior.get("routes", {}),
                "owned": prior.get("owned", {}),
                "changes": changes,
            }
            if changes
            else prior.get("previous")
        ),
    }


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
    commit(
        state,
        changes,
        {key: value for key, value in prior.items() if key != "changes"} | {"previous": None},
    )
