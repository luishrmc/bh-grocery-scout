#!/usr/bin/env python3
"""loop_guard.py: deterministic loop termination (iteration cap and stagnation).

  loop_guard.py start TASK                 reset the counter for TASK
  loop_guard.py tick TASK GATE [ERRFILE]   record one failed iteration
  loop_guard.py status TASK
Exit codes: 0 keep going, 70 iteration cap exceeded, 71 stagnation (same error Nx).
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / "out" / "loop_state.json"
EPISODES = ROOT / "utils" / "memory" / "episodes"
LIMITS = json.loads((ROOT / ".agents" / "manifest.json").read_text())["limits"]


def load() -> dict:
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save(state: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=2))


def normalize(text: str) -> str:
    """Strip dates, timestamps, hex ids, pids, and line numbers for stable error hashing."""
    text = re.sub(r"\d{4}-\d{2}-\d{2}", "", text)
    text = re.sub(r"\d{2}:\d{2}:\d{2}(\.\d+)?", "", text)
    text = re.sub(r"0x[0-9a-fA-F]+|[0-9a-f]{12,}", "", text)
    text = re.sub(r":\d+(:\d+)?", ":N", text)
    text = re.sub(r"pid\s*\d+", "pid N", text, flags=re.I)
    return text.strip()


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    action, task = sys.argv[1], sys.argv[2]
    state = load()

    if action == "start":
        state[task] = {"n": 0, "hashes": []}
        save(state)
        print(f"[OK][loop-guard] {task}: counter reset (max {LIMITS['max_iterations']}).")
        return 0

    task_state = state.setdefault(task, {"n": 0, "hashes": []})
    if action == "status":
        print(json.dumps(task_state))
        return 0

    if action == "tick":
        gate = sys.argv[3] if len(sys.argv) > 3 else "unknown"
        err = Path(sys.argv[4]).read_text(errors="replace") if len(sys.argv) > 4 else ""
        err_hash = hashlib.sha256(normalize(err).encode()).hexdigest()[:12]
        task_state["n"] += 1
        task_state["hashes"].append(err_hash)
        save(state)

        EPISODES.mkdir(parents=True, exist_ok=True)
        ep = EPISODES / f"{task}.md"
        if not ep.exists():
            ep.write_text(
                f"# Episodes for task {task}\n\n| iter | gate | error hash | time |\n|---|---|---|---|\n"
            )
        with ep.open("a") as f:
            f.write(f"| {task_state['n']} | {gate} | {err_hash} | {time.strftime('%Y-%m-%d %H:%M')} |\n")

        stagnation_k = LIMITS["stagnation_cycles"]
        if len(task_state["hashes"]) >= stagnation_k and len(set(task_state["hashes"][-stagnation_k:])) == 1:
            print(f"[STOP][loop-guard] Stagnation: identical error {err_hash} repeated {stagnation_k}x.", file=sys.stderr)
            return 71
        if task_state["n"] >= LIMITS["max_iterations"]:
            print(f"[STOP][loop-guard] Iteration cap ({LIMITS['max_iterations']}) reached for {task}.", file=sys.stderr)
            return 70
        return 0

    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
