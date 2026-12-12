#!/usr/bin/env python3
"""Stop hook: enforces offline pytest, design audit, debug-tag cleanup, and checkpoints."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DIRTY_FILE = ROOT / "out" / "dirty_files.json"
STATE_FILE = ROOT / "utils" / "memory" / "iteration-state.json"
PYTEST_BIN = ROOT / ".venv" / "bin" / "pytest"
DEBUG_TAG_RE = re.compile(r"\[DEBUG" + r"-[A-Za-z0-9_-]+\]")


def _head_sha() -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip() if proc.returncode == 0 else "uncommitted"


def _find_leftover_debug_tags() -> list[str]:
    hits: list[str] = []
    for folder in ("backend", "frontend"):
        base = ROOT / folder
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.suffix in {".py", ".js", ".html", ".css"}:
                text = path.read_text(errors="ignore")
                if DEBUG_TAG_RE.search(text):
                    hits.append(path.relative_to(ROOT).as_posix())
    return hits


def _check_multi_agent_checkpoints() -> str | None:
    if not STATE_FILE.exists():
        return "Missing utils/memory/iteration-state.json."
    state = json.loads(STATE_FILE.read_text())
    iter_id = state.get("iteration_id")
    if not iter_id:
        return "Missing iteration_id in utils/memory/iteration-state.json."
    head = _head_sha()
    if head != "uncommitted" and state.get("base_commit") != head:
        return (
            f"Stale iteration-state.json (base_commit={state.get('base_commit')} != HEAD={head}). "
            "Start a fresh iteration_id and run planner-architect-agent -> implementer -> test-runner-agent -> critic-agent."
        )
    checkpoints = state.get("checkpoints", {})
    for role in ("planner-architect-agent", "test-runner-agent", "critic-agent"):
        entry = checkpoints.get(role, {})
        if entry.get("status") != "completed" or entry.get("iteration_id") != iter_id:
            return f"Missing completed {role} checkpoint for {iter_id} in utils/memory/iteration-state.json."
    return None


def main() -> int:
    raw = sys.stdin.read().strip()
    event = json.loads(raw) if raw else {}

    if event.get("continuationActive"):
        print(json.dumps({"decision": "allow"}))
        return 0

    if not DIRTY_FILE.exists():
        print(json.dumps({"decision": "allow"}))
        return 0

    dirty = json.loads(DIRTY_FILE.read_text())
    if not dirty:
        print(json.dumps({"decision": "allow"}))
        return 0

    warn_only = os.environ.get("SCOUT_GATE_MODE") == "warn"
    pytest_cmd = [str(PYTEST_BIN) if PYTEST_BIN.exists() else "pytest", "-q"]
    proc = subprocess.run(
        pytest_cmd,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=25,
    )

    if proc.returncode != 0:
        tail = "\n".join((proc.stdout + "\n" + proc.stderr).strip().splitlines()[-12:])
        if warn_only:
            print(json.dumps({"decision": "allow", "warning": tail}))
            return 0
        print(
            json.dumps(
                {
                    "decision": "continue",
                    "reason": (
                        "Stop gate blocked: offline pytest failed after edits to "
                        f"{', '.join(dirty)}. Fix the failing tests:\n{tail}"
                    ),
                }
            )
        )
        return 0

    if any(path.startswith("frontend/") for path in dirty):
        design_gate = ROOT / ".agents" / "hooks" / "design_audit_gate.py"
        if design_gate.exists():
            dproc = subprocess.run(
                [sys.executable, str(design_gate)],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=10,
            )
            if dproc.returncode != 0 and not warn_only:
                print(
                    json.dumps(
                        {
                            "decision": "continue",
                            "reason": f"Design Audit Gate failed:\n{dproc.stderr.strip()}",
                        }
                    )
                )
                return 0

    if not warn_only:
        debug_hits = _find_leftover_debug_tags()
        if debug_hits:
            print(
                json.dumps(
                    {
                        "decision": "continue",
                        "reason": f"Leftover debug tags found in: {', '.join(debug_hits)}. Remove them before stopping.",
                    }
                )
            )
            return 0

        checkpoint_err = _check_multi_agent_checkpoints()
        if checkpoint_err:
            print(
                json.dumps(
                    {
                        "decision": "continue",
                        "reason": f"Multi-agent gate blocked: {checkpoint_err}",
                    }
                )
            )
            return 0

    DIRTY_FILE.unlink(missing_ok=True)
    print(json.dumps({"decision": "allow"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
