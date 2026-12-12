#!/usr/bin/env python3
"""boundary_guard.py: verify modified git files stay within an agent's write globs."""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = json.loads((ROOT / ".agents" / "manifest.json").read_text())


def matches_any(rel_path: str, patterns: list[str]) -> bool:
    for pattern in patterns:
        if pattern.endswith("/**"):
            prefix = pattern[:-3].rstrip("/")
            if rel_path == prefix or rel_path.startswith(prefix + "/"):
                return True
        if fnmatch.fnmatch(rel_path, pattern):
            return True
    return False


def changed_files() -> list[str]:
    proc = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    paths: list[str] = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        entry = line[3:].strip()
        if " -> " in entry:
            entry = entry.split(" -> ", 1)[1]
        paths.append(entry)
    return paths


def main() -> int:
    parser = argparse.ArgumentParser(description="Check agent write-scope boundaries.")
    parser.add_argument("action", choices=["check"])
    parser.add_argument("--agent", required=True)
    args = parser.parse_args()

    agents = {a["name"]: a for a in MANIFEST["agents"]}
    if args.agent not in agents:
        print(f"[ERROR] Unknown agent '{args.agent}'.", file=sys.stderr)
        return 2

    allowed_globs = agents[args.agent].get("write", [])
    protected_globs = MANIFEST.get("protected", [])
    allow_protected = os.environ.get("ALLOW_PROTECTED") == "1"

    violations: list[str] = []
    for path in changed_files():
        if matches_any(path, protected_globs) and not allow_protected:
            violations.append(f"protected file modified without ALLOW_PROTECTED=1: {path}")
        elif not matches_any(path, allowed_globs):
            violations.append(f"out-of-scope file for {args.agent}: {path}")

    if violations:
        for item in violations:
            print(f"[BLOCK][boundary-guard] {item}", file=sys.stderr)
        return 1

    print(f"[OK][boundary-guard] {args.agent} write scope verified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
