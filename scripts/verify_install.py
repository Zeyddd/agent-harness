"""Read-only check that everything the last install wrote on this machine is still in place."""

from __future__ import annotations

import argparse
import base64
import json
import re
import shlex
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from adapters.bindings import BEGIN, _same_lines  # noqa: E402
from adapters.settings import BindingError, split_block  # noqa: E402
from harness import default_state  # noqa: E402
from transactions import Conflict, snapshot  # noqa: E402

MISSING = object()


def load_settings(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".jsonc":
        import json5

        return json5.loads(text)
    return json.loads(text)


def lookup(data, keys):
    for key in keys:
        if not isinstance(data, dict) or key not in data:
            return MISSING
        data = data[key]
    return data


def same(left, right) -> bool:
    if left is MISSING or right is MISSING:
        return left is right
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def check_owned(path: Path, record: dict) -> str | None:
    expected = record["current"]
    try:
        actual = snapshot(path)
    except Conflict:
        return "is no longer a file or link"
    if actual["kind"] != expected["kind"]:
        return f"is {actual['kind']}, expected {expected['kind']}"
    if expected["kind"] == "link":
        if actual["target"] != expected["target"]:
            return "points somewhere else"
        if not path.exists():
            return "is a broken link"
    elif expected["kind"] == "file" and base64.b64decode(actual["data"]) != base64.b64decode(expected["data"]):
        return "content changed"
    return None


FIX = "re-run the install to put it back"


def missing_launch_files(keys: list, value) -> list[str]:
    if keys[-1:] != ["launchArgs"] or not isinstance(value, str):
        return []
    try:
        words = shlex.split(value)
    except ValueError:
        return []
    return [f"launch argument {'.'.join(keys)} names {word}, which is missing; {FIX}"
            for flag, word in zip(words, words[1:])
            if flag == "--append-system-prompt-file" and not Path(word).exists()]


def check_claims(path: Path, record: dict) -> tuple[list[str], list[str]]:
    """Return (problems, keys you changed since the install). A missing item the install enforces is a problem."""
    claims = record["claims"]
    if not path.exists():
        active = any(claims.get(kind) for kind in ("values", "items", "blocks"))
        return (["file is missing"] if active else []), []
    problems, yours = [], []
    if record["format"] == "json":
        try:
            data = load_settings(path)
        except (ValueError, ImportError) as error:
            return [f"cannot be read ({type(error).__name__})"], []
        for key, value in claims["values"].items():
            if same(lookup(data, json.loads(key)), value):
                problems.extend(missing_launch_files(json.loads(key), value))
            else:
                if key in claims.get("required", []):
                    problems.append(f"required entry {'.'.join(json.loads(key))} is missing or changed; {FIX}")
                else:
                    yours.append(".".join(json.loads(key)))
        for key, items in claims["items"].items():
            present = lookup(data, json.loads(key))
            present = present if isinstance(present, list) else []
            missing = [item for item in items if not any(same(item, other) for other in present)]
            lost = [item for item in missing if any(same(item, rule) for rule in claims.get("enforced", {}).get(key, []))]
            if lost:
                problems.append(f"{len(lost)} enforced item(s) of {'.'.join(json.loads(key))} are missing; {FIX}")
            if len(missing) > len(lost):
                yours.append(f"{'.'.join(json.loads(key))} ({len(missing) - len(lost)} harness items removed)")
    else:
        text = path.read_text(encoding="utf-8")
        if path.suffix.lower() == ".toml":
            try:
                tomllib.loads(text)
            except tomllib.TOMLDecodeError:
                problems.append("is not valid TOML")
        for start, body in claims["blocks"].items():
            try:
                _, live, _ = split_block(text, start, start.replace("BEGIN", "END", 1))
            except BindingError:
                problems.append(f"{start!r} block is malformed or duplicated")
                continue
            if live is not None and _same_lines(live, body):
                continue
            if start in claims.get("required", []):
                problems.append(f"required {start!r} block is {'missing' if live is None else 'edited'}; {FIX}")
            else:
                yours.append(f"{start!r} block {'removed' if live is None else 'edited'}")
        for start in claims.get("retired", []):
            try:
                _, live, _ = split_block(text, start, start.replace("BEGIN", "END", 1))
            except BindingError:
                problems.append(f"old {start!r} block is malformed or duplicated")
                continue
            if live is not None:
                label = "old harness policy block" if start == BEGIN else f"old harness {start!r} block"
                yours.append(f"{label} kept because it was edited; delete it by hand if you no longer want it")
    return problems, yours


ROLE_SOURCES = {
    "partner": ("partner",),
    "quick_code": ("quick_code", "primary"),
    "quick_non_code": ("quick_non_code", "primary"),
    "implementation": ("implementation", "primary"),
    "verification": ("verification", "primary"),
    "long_running": ("long_running", "primary"),
    "review": ("review", "default"),
    "high_stakes_review": ("long_running", "on_request_only"),
    "long_running_backup": ("long_running", "backup"),
}
REFRESH = "update the record in bindings.json by hand (the installer does not rewrite it)"


def model_id(label: str) -> str:
    return re.sub(r"[\s.\-]+", "-", label.strip().lower())


def stale_records(bindings: dict, roles: dict) -> list[str]:
    problems = []
    for name, record in bindings.get("resolved_roles", {}).items():
        node = roles.get("roles", {})
        for key in ROLE_SOURCES.get(name, ()):
            node = node.get(key, {}) if isinstance(node, dict) else {}
        label = node.get("model_label") if isinstance(node, dict) else None
        if label and isinstance(record, dict) and model_id(str(record.get("model"))) != model_id(label):
            problems.append(f"resolved_roles.{name} records {record.get('model')} but config/roles.json says "
                            f"{label}; {REFRESH}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=default_state(), help="the agent-harness state directory")
    args = parser.parse_args(argv)
    record_path = args.state / "installation.json"
    if not record_path.exists():
        print(f"No installation is recorded in {args.state}.")
        return 1
    installation = json.loads(record_path.read_text(encoding="utf-8"))
    if not installation.get("root"):
        print(f"No installation is recorded in {args.state}.")
        return 1
    release = Path(installation["root"])
    failures: list[str] = []
    notes: list[str] = []
    if not release.is_dir():
        failures.append(f"installed release folder is missing: {release}")
    owned = installation.get("owned", {})
    whole = shared = 0
    for location, record in owned.items():
        path = Path(location)
        if "claims" in record:
            shared += 1
            problems, yours = check_claims(path, record)
            failures.extend(f"{path}: {problem}" for problem in problems)
            notes.extend(f"{path}: {key}" for key in yours)
        else:
            whole += 1
            problem = check_owned(path, record)
            if problem:
                failures.append(f"{path}: {problem}")
    bindings_path, roles_path = args.state / "bindings.json", release / "config" / "roles.json"
    if bindings_path.is_file() and roles_path.is_file():
        try:
            failures.extend(f"{bindings_path}: {problem}" for problem in stale_records(
                json.loads(bindings_path.read_text(encoding="utf-8")), json.loads(roles_path.read_text(encoding="utf-8"))))
        except ValueError:
            failures.append(f"{bindings_path} or {roles_path} is not valid JSON")
    print(f"Revision {installation.get('revision', '?')[:12]}: "
          f"{whole} harness files and links, {shared} shared settings files checked.")
    for line in notes:
        print(f"CHANGED BY YOU (left alone on the next install)  {line}")
    for line in failures:
        print(f"FAIL  {line}")
    print("OK" if not failures else f"{len(failures)} problem(s); run the install preview to see the repair.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
