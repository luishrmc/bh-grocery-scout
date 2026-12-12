#!/usr/bin/env python3
"""SessionStart hook: enforces Gate 1 hydration and mandatory multi-agent dispatch."""

from __future__ import annotations

import json
import sys


def main() -> int:
    _ = sys.stdin.read()
    payload = {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": (
                        "BH Grocery Scout multi-agent harness active (.agents/manifest.json). "
                        "Gate 1: read utils/memory/INDEX.md, utils/plan/STATUS.md, decisions.md, and known-issues.md. "
                        "MANDATORY PER-ITERATION PROTOCOL: Before editing backend/, frontend/, or tests/, start a fresh "
                        "iteration_id in utils/memory/iteration-state.json (with base_commit=HEAD) and execute the full "
                        "subagent pipeline via invoke_subagent: planner-architect-agent -> implementer(s) -> "
                        "test-runner-agent -> critic-agent. Never bypass subagents."
                    )
                }
            }
        ]
    }
    print(json.dumps(payload))
    return 0


if __name__ == "__main__":
    sys.exit(main())
