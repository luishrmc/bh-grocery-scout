#!/usr/bin/env python3
"""PostToolUse hook: records edits to backend/, frontend/, or tests/ for the Stop gate."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DIRTY_FILE = ROOT / "out" / "dirty_files.json"
WATCHED_PREFIXES = ("backend/", "frontend/", "tests/")


def main() -> int:
    raw = sys.stdin.read().strip()
    event = json.loads(raw) if raw else {}

    args = event.get("toolCall", {}).get("args", {})
    path_str = str(args.get("Path", ""))
    try:
        rel = Path(path_str).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        rel = path_str

    if rel.startswith(WATCHED_PREFIXES):
        DIRTY_FILE.parent.mkdir(parents=True, exist_ok=True)
        existing = json.loads(DIRTY_FILE.read_text()) if DIRTY_FILE.exists() else []
        if rel not in existing:
            existing.append(rel)
            DIRTY_FILE.write_text(json.dumps(existing, indent=2))

    print("{}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
