"""Run the bundled Watch Skill wheel through a versioned uv environment."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess

parser = argparse.ArgumentParser()
parser.add_argument("--extras", default="", help="Optional comma-separated OCR, Whisper, index or loop extras")
parser.add_argument("arguments", nargs=argparse.REMAINDER)
args = parser.parse_args()
extras = {"perceive", *(name for name in args.extras.lower().split(",") if name)}
if extras - {"perceive", "ocr", "whisper", "index", "loop"}:
    parser.error("unrecognized optional dependency")
local_uv = Path.home() / ".local" / "bin" / ("uv.exe" if os.name == "nt" else "uv")
uv = shutil.which("uv") or (str(local_uv) if local_uv.is_file() else None)
if not uv:
    parser.exit(1, "Install uv or use the isolated pip instructions in SKILL.md.\n")
wheel = Path(__file__).resolve().parent / "engine" / "watch_skill-1.4.3-py3-none-any.whl"
requirement = "watch-skill[" + ",".join(sorted(extras)) + "] @ " + wheel.as_uri()
environment = os.environ.copy()
environment.setdefault("WATCHSKILL_OFFLINE", "true")
environment.setdefault("WATCHSKILL_COST_POLICY", "offline_only")
result = subprocess.run([uv, "tool", "run", "--python", ">=3.11,<3.14", "--from", requirement,
                         "watch-skill", *(args.arguments or ["--help"])], env=environment)
raise SystemExit(result.returncode)
