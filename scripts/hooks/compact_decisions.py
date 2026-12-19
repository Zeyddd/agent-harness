#!/usr/bin/env python3
"""Print the worktree's DECISIONS.md after a compaction so the feature's criteria are back in context."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys

NAME = "DECISIONS.md"
LIMIT = 150
MAX_BYTES = 64 * 1024


def main() -> None:
    cwd = json.load(sys.stdin).get("cwd") or os.getcwd()
    top = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"],
                         capture_output=True, text=True, timeout=5)
    path = os.path.join(top.stdout.strip() if top.returncode == 0 and top.stdout.strip() else cwd, NAME)
    if not stat.S_ISREG(os.lstat(path).st_mode):
        return
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            return
        data = stream.read(MAX_BYTES + 1)
    lines = data[:MAX_BYTES].decode("utf-8", errors="replace").splitlines()
    print(f"{NAME} ({path}):")
    print("\n".join(lines[:LIMIT]))
    if len(data) > MAX_BYTES:
        print(f"[truncated: the file is larger than {MAX_BYTES} bytes; more in {path}]")
    elif len(lines) > LIMIT:
        print(f"[truncated: {len(lines) - LIMIT} more lines in {path}]")


try:
    main()
except Exception:
    pass
sys.exit(0)
