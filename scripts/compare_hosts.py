"""Compare this machine's harness install with another host's over ssh, read-only."""

from __future__ import annotations

import base64
import json
import subprocess
import zlib
from pathlib import Path

import host_facts

SCRIPT = Path(host_facts.__file__).resolve()
SHORT = 70


def remote_facts(host: str) -> dict:
    # Passed inline (Windows does not reliably forward ssh stdin to python) and compressed to stay under
    # cmd.exe's 8191-character command line.
    encoded = base64.b64encode(zlib.compress(SCRIPT.read_bytes(), 9)).decode("ascii")
    code = f"\"import base64,zlib;exec(zlib.decompress(base64.b64decode('{encoded}')))\""
    for python in ("python3", "py -3"):
        result = subprocess.run(["ssh", "-o", "BatchMode=yes", "--", host, f"{python} -c {code}"],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300, check=False)
        # Windows has no python3 on PATH (or only the Store alias); its launcher is py.
        if result.returncode == 0 or result.stdout.strip():
            break
    if result.returncode != 0:
        raise OSError(f"ssh {host} failed ({result.returncode}): {result.stderr.strip()[:300]}")
    return json.loads(result.stdout)


def shown(value) -> str:
    text = value if isinstance(value, str) else json.dumps(value)
    return text if len(text) <= SHORT else text[:SHORT] + "..."


def scalar(label: str, here, there, names: tuple[str, str]) -> list[str]:
    if here == there:
        return []
    return [f"{label}: {names[0]}={shown(here)}  {names[1]}={shown(there)}"]


def mapping(label: str, here: dict, there: dict, names: tuple[str, str], detail=shown) -> list[str]:
    lines = []
    for key in sorted(here.keys() | there.keys()):
        if key not in there:
            lines.append(f"{label} {key}: only on {names[0]}")
        elif key not in here:
            lines.append(f"{label} {key}: only on {names[1]}")
        elif here[key] != there[key]:
            lines.append(f"{label} {key}: differs ({detail(here[key])} vs {detail(there[key])})")
    return lines


def portable(state: str, here: dict, there: dict) -> str:
    """Windows has no POSIX file modes, so a mode only counts when both hosts have one."""
    if "windows" in (here.get("os"), there.get("os")) and state.startswith("file:"):
        return "file:" + state.rsplit(":", 1)[1]
    return state


def compare(here: dict, there: dict, names: tuple[str, str]) -> list[str]:
    lines = []
    for label in ("revision", "release_present", "route_revisions", "t3_version", "forge_accounts_present"):
        lines += scalar(label, here[label], there[label], names)
    for path in sorted(here["claims"].keys() | there["claims"].keys()):
        a, b = here["claims"].get(path), there["claims"].get(path)
        if a is None or b is None:
            lines.append(f"claims {path}: only on {names[0] if b is None else names[1]}")
            continue
        for part in ("values", "items", "blocks"):
            lines += mapping(f"claims {path} {part}", a[part], b[part], names)
    for path in sorted(here.get("files", {}).keys() | there.get("files", {}).keys()):
        a, b = here.get("files", {}).get(path), there.get("files", {}).get(path)
        if a is None or b is None:
            lines.append(f"files {path}: only on {names[0] if b is None else names[1]}")
            continue
        for part in ("recorded", "live"):
            lines += scalar(f"files {path} {part}", portable(a[part], here, there), portable(b[part], here, there), names)
        if a["recorded"] != a["live"]:
            lines.append(f"files {path}: on {names[0]} the live file differs from what the install recorded")
        if b["recorded"] != b["live"]:
            lines.append(f"files {path}: on {names[1]} the live file differs from what the install recorded")
    for path in sorted(here["skills"].keys() | there["skills"].keys()):
        a, b = here["skills"].get(path), there["skills"].get(path)
        if a is None or b is None:
            lines.append(f"skills {path}: only on {names[0] if b is None else names[1]}")
            continue
        extra, missing = sorted(set(a["names"]) - set(b["names"])), sorted(set(b["names"]) - set(a["names"]))
        if extra:
            lines.append(f"skills {path}: only on {names[0]}: {', '.join(extra)}")
        if missing:
            lines.append(f"skills {path}: only on {names[1]}: {', '.join(missing)}")
    return lines


def run(host: str, state: Path | None = None) -> int:
    differences = compare(host_facts.collect(state), remote_facts(host), ("here", host))
    for line in differences:
        print(f"DIFF  {line}")
    print("Hosts match." if not differences else f"{len(differences)} difference(s) between here and {host}.")
    return 1 if differences else 0
