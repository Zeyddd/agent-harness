"""Read-only facts about one machine's harness install, printed as JSON.

Standard library only, so the same file can be piped to `python3 -` over ssh.
"""

import base64
import hashlib
import json
import os
import re
import shlex
import stat
import sys
from pathlib import Path


def state_dir() -> Path:
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "agent-harness"
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local")) / "agent-harness"
    return Path(os.environ.get("XDG_STATE_HOME", home / ".local" / "state")) / "agent-harness"


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


PYTHON_PATH = re.compile(r"(?<![\w.$~-])/[^\s\"'\\,\]:]*/python3(?:\.\d+)?(?![\w.-])")
QUOTED = re.compile(r"'(\$(?:STATE|PYTHON)[^']*|~/[^']*)'")
WINDOWS_SEPARATOR = re.compile(r'\\\\|\\(?!")')


def spellings(value: str) -> list[str]:
    """A path as it appears raw, inside POSIX shell quotes, and JSON-escaped inside them, longest first."""
    quoted = shlex.quote(value)
    inner = quoted[1:-1] if quoted.startswith("'") else value
    powershell = value.replace("'", "''")
    return sorted({json.dumps(inner)[1:-1], inner, powershell, value}, key=len, reverse=True)


def normalise(text: str, state, home: str, revision: str | None = None, python: str | None = None) -> str:
    """Replace host-specific values with placeholders so identical intent compares equal."""
    state, home = str(state), str(home)
    if os.name == "nt":
        # Windows paths appear raw and JSON-escaped; compare them in the POSIX spelling the other hosts use.
        text = re.sub(r"/{1,2}\?/", "", WINDOWS_SEPARATOR.sub("/", text))
        state, home = Path(state).as_posix(), Path(home).as_posix()
        python = Path(python).as_posix() if python else None
    for spelling in spellings(state):
        text = text.replace(spelling, "$STATE")
    for spelling in spellings(python) if python else ():
        text = re.sub(re.escape(spelling) + r"(?![\w.-])", "$PYTHON", text)
    text = PYTHON_PATH.sub("$PYTHON", text)
    for spelling in spellings(home):
        text = text.replace(spelling, "~")
    text = QUOTED.sub(r"\1", text)
    return text.replace(revision, "$REV") if revision else text


def collect(state: Path | None = None) -> dict:
    home, state = str(Path.home()), state or state_dir()
    installation = read_json(state / "installation.json") or {}
    bindings = read_json(state / "bindings.json") or {}
    revision = installation.get("revision")

    def normal(text: str) -> str:
        return normalise(text, state, home, revision, bindings.get("python"))

    def canonical(value) -> str:
        return normal(json.dumps(value, sort_keys=True))

    claims = {}
    for location, record in installation.get("owned", {}).items():
        if "claims" not in record:
            continue
        data = record["claims"]
        claims[normal(location)] = {
            "values": {key: canonical(value) for key, value in data.get("values", {}).items()},
            "items": {key: canonical(value) for key, value in data.get("items", {}).items()},
            "blocks": {normal(key): digest(normal(body)) for key, body in data.get("blocks", {}).items()},
        }

    def mode(bits: int) -> str:
        # Windows has no POSIX modes: it reports 666 for every writable file whatever was recorded.
        return "-" if os.name == "nt" else f"{bits:o}"

    def live_state(path: Path) -> str:
        try:
            if path.is_symlink() or path.is_junction():
                return "link:" + normal(os.readlink(path))
            if not stat.S_ISREG(path.stat().st_mode):
                return "other"
            text = path.read_bytes().decode("utf-8", errors="replace")
            return f"file:{mode(stat.S_IMODE(path.stat().st_mode))}:{digest(normal(text))}"
        except OSError:
            return "missing"

    def recorded_state(version: dict) -> str:
        kind = version.get("kind")
        if kind == "link":
            return "link:" + normal(str(version.get("target")))
        if kind == "file":
            text = base64.b64decode(version.get("data", "")).decode("utf-8", errors="replace")
            return f"file:{mode(version.get('mode', 0))}:{digest(normal(text))}"
        return "missing"

    files = {}
    for location, record in installation.get("owned", {}).items():
        if "claims" in record:
            continue
        files[normal(location)] = {"recorded": recorded_state(record.get("current", {})),
                                   "live": live_state(Path(location))}

    skills = {}
    for route in bindings.get("routes", []):
        folder = route.get("skills")
        if not folder:
            continue
        path = Path(folder)
        names = sorted(item.name for item in path.iterdir() if (item / "SKILL.md").exists()) if path.is_dir() else []
        skills[normal(folder)] = {"names": names}

    runtime = read_json(Path.home() / ".t3" / "userdata" / "server-runtime.json") or {}
    t3 = runtime.get("serverVersion")
    if not t3:
        try:
            t3 = (Path.home() / ".t3" / "userdata" / "desktop-last-started-version").read_text(encoding="utf-8").strip()
        except OSError:
            t3 = None
    return {
        "os": "windows" if os.name == "nt" else sys.platform,
        "revision": revision,
        "release_present": bool(installation.get("root")) and Path(installation["root"]).is_dir(),
        "route_revisions": sorted({info.get("revision") for info in installation.get("routes", {}).values()}),
        "claims": claims,
        "files": files,
        "skills": skills,
        "t3_version": t3,
        "forge_accounts_present": (state / "forge-accounts.json").is_file(),
    }


if __name__ == "__main__":
    print(json.dumps(collect()))
