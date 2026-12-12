#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT_DIR"

if [[ "${SCOUT_GATE_MODE:-strict}" == "warn" ]]; then
    echo "[WARN][verify-iteration] SCOUT_GATE_MODE=warn active (Phase 1A spike mode)."
    exit 0
fi

STATE_FILE="utils/memory/iteration-state.json"
if [[ ! -f "$STATE_FILE" ]]; then
    echo "[FAIL][verify-iteration] Missing $STATE_FILE" >&2
    exit 1
fi

HEAD_SHA="$(git rev-parse HEAD 2>/dev/null || echo 'uncommitted')"

python3 - "$STATE_FILE" "$HEAD_SHA" <<'PY'
import json
import re
import subprocess
import sys
from pathlib import Path

state = json.loads(Path(sys.argv[1]).read_text())
head_sha = sys.argv[2]
iter_id = state.get("iteration_id")
checkpoints = state.get("checkpoints", {})
if not iter_id:
    print("[FAIL][verify-iteration] Missing iteration_id in iteration-state.json", file=sys.stderr)
    sys.exit(1)

if head_sha != "uncommitted" and state.get("base_commit") != head_sha:
    print(
        f"[FAIL][verify-iteration] Stale iteration-state.json: base_commit={state.get('base_commit')} != HEAD={head_sha}",
        file=sys.stderr,
    )
    sys.exit(1)

for role in ("planner-architect-agent", "test-runner-agent", "critic-agent"):
    entry = checkpoints.get(role, {})
    if entry.get("status") != "completed" or entry.get("iteration_id") != iter_id:
        print(f"[FAIL][verify-iteration] Missing completed checkpoint for {role} ({iter_id})", file=sys.stderr)
        sys.exit(1)

impl_ok = any(
    checkpoints.get(r, {}).get("status") == "completed"
    and checkpoints.get(r, {}).get("iteration_id") == iter_id
    for r in ("backend-agent", "frontend-agent", "ui-design-architect")
)
if not impl_ok:
    print("[FAIL][verify-iteration] No implementer agent completed checkpoint", file=sys.stderr)
    sys.exit(1)

# Scan backend/ and frontend/ for leftover debug tags (constructed dynamically to avoid self-match)
debug_re = re.compile(r"\[DEBUG" + r"-[A-Za-z0-9_-]+\]")
for folder in ("backend", "frontend"):
    base = Path(folder)
    if base.is_dir():
        for p in sorted(base.rglob("*")):
            if p.suffix in {".py", ".js", ".html", ".css"}:
                if debug_re.search(p.read_text(errors="ignore")):
                    print(f"[FAIL][verify-iteration] Leftover debug tag in {p}", file=sys.stderr)
                    sys.exit(1)

# Scan staged files for secrets, DB artifacts, or >5MB blobs
staged = subprocess.run(
    ["git", "diff", "--staged", "--name-only"],
    capture_output=True,
    text=True,
    check=True,
).stdout.splitlines()

secret_re = re.compile(r"(?:AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")
for rel in staged:
    if rel.endswith((".db", ".db-wal", ".db-shm", ".pem", ".key")) or rel.startswith((".env", ".venv/", "out/")):
        print(f"[FAIL][verify-iteration] Forbidden staged artifact: {rel}", file=sys.stderr)
        sys.exit(1)
    p = Path(rel)
    if p.is_file() and p.stat().st_size > 5_242_880:
        print(f"[FAIL][verify-iteration] Staged file exceeds 5MB limit: {rel}", file=sys.stderr)
        sys.exit(1)

if staged:
    diff_text = subprocess.run(
        ["git", "diff", "--staged", "-U0"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    for line in diff_text.splitlines():
        if line.startswith("+") and not line.startswith("+++") and secret_re.search(line):
            print("[FAIL][verify-iteration] Potential secret detected in staged diff.", file=sys.stderr)
            sys.exit(1)

print(f"[OK][verify-iteration] Checkpoints & hygiene verified for {iter_id} (base={head_sha[:8]})")
PY

python3 .agents/hooks/memory_check.py

STAGED_FILES="$(git diff --staged --name-only)"
if [[ -n "$STAGED_FILES" ]]; then
    TMP_INDEX_DIR="$(mktemp -d)"
    trap 'rm -rf "$TMP_INDEX_DIR"' EXIT
    git checkout-index --prefix="$TMP_INDEX_DIR/" -a
    python3 "$TMP_INDEX_DIR/.agents/hooks/design_audit_gate.py"
    if [[ -x "$ROOT_DIR/.venv/bin/pytest" ]]; then
        (cd "$TMP_INDEX_DIR" && "$ROOT_DIR/.venv/bin/pytest" -q)
    else
        (cd "$TMP_INDEX_DIR" && pytest -q)
    fi
else
    python3 .agents/hooks/design_audit_gate.py
    if [[ -x ".venv/bin/pytest" ]]; then
        .venv/bin/pytest -q
    else
        pytest -q
    fi
fi
