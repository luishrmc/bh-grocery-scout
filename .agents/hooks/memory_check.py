#!/usr/bin/env python3
"""memory_check.py: validate memory line budgets and module SHA-256 source digests."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = json.loads((ROOT / ".agents" / "manifest.json").read_text())
LIMITS = MANIFEST["limits"]
MEMORY_DIR = ROOT / "utils" / "memory"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_line_budget(path: Path, max_lines: int) -> str | None:
    if not path.exists():
        return None
    count = len(path.read_text().splitlines())
    if count > max_lines:
        return f"{path.relative_to(ROOT)} exceeds line budget ({count} > {max_lines})"
    return None


def parse_sources(digest_text: str) -> list[tuple[str, str]]:
    pattern = re.compile(r"^\s*-\s+([^\s]+)\s+sha256=([0-9a-f]{64}|pending)\s*$", re.MULTILINE)
    return [(m.group(1), m.group(2)) for m in pattern.finditer(digest_text)]


def update_module_digest(module_name: str) -> int:
    digest_path = MEMORY_DIR / "modules" / f"{module_name}.md"
    if not digest_path.exists():
        print(f"[ERROR] Module digest not found: {digest_path}", file=sys.stderr)
        return 2

    text = digest_path.read_text()

    def repl(match: re.Match[str]) -> str:
        rel_path = match.group(1)
        target = ROOT / rel_path
        if not target.exists():
            return match.group(0)
        return f"  - {rel_path} sha256={sha256_file(target)}"

    updated = re.sub(
        r"^\s*-\s+([^\s]+)\s+sha256=([0-9a-f]{64}|pending)\s*$",
        repl,
        text,
        flags=re.MULTILINE,
    )
    digest_path.write_text(updated)
    print(f"[OK][memory-check] Updated SHA-256 hashes in {digest_path.relative_to(ROOT)}.")
    return 0


def run_checks() -> int:
    errors: list[str] = []

    for rel, limit_key in [
        ("INDEX.md", "index_max_lines"),
        ("known-issues.md", "known_issues_max_lines"),
    ]:
        err = check_line_budget(MEMORY_DIR / rel, LIMITS[limit_key])
        if err:
            errors.append(err)

    for handoff in (MEMORY_DIR / "handoff").glob("*.md"):
        err = check_line_budget(handoff, LIMITS["handoff_max_lines"])
        if err:
            errors.append(err)

    for digest in sorted((MEMORY_DIR / "modules").glob("*.md")):
        err = check_line_budget(digest, LIMITS["digest_max_lines"])
        if err:
            errors.append(err)
        for rel_src, recorded_hash in parse_sources(digest.read_text()):
            src_path = ROOT / rel_src
            if not src_path.exists():
                errors.append(f"{digest.relative_to(ROOT)} references missing file: {rel_src}")
            elif recorded_hash == "pending":
                errors.append(f"{digest.relative_to(ROOT)} has pending hash for {rel_src}")
            elif sha256_file(src_path) != recorded_hash:
                errors.append(f"Stale digest in {digest.relative_to(ROOT)} for {rel_src}")

    if errors:
        for err in errors:
            print(f"[FAIL][memory-check] {err}", file=sys.stderr)
        return 1

    print("[OK][memory-check] All memory budgets and SHA-256 digests verified.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate or update utils/memory/ digests.")
    parser.add_argument("--update", metavar="MODULE", help="Refresh SHA-256 hashes for MODULE")
    args = parser.parse_args()

    if args.update:
        return update_module_digest(args.update)
    return run_checks()


if __name__ == "__main__":
    sys.exit(main())
