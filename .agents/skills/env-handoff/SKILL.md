---
name: env-handoff
description: Compact the current session into a portable handoff document in $TMPDIR with pointers to utils/memory/ and utils/plan/ for a fresh multi-agent session.
---

# Cross-Session Context Handoff

Serialize essential unpersisted session state into `${TMPDIR:-/tmp}/handoff-bh-grocery-scout-$(date +%s).md` (never inside the repository working tree) when switching CLI sessions, starting a fresh context window, or handing off after a Phase 1A spike.

## Execution Process
1. **Context Pointers (Read First)**: Reference `utils/plan/STATUS.md`, `utils/plan/current-iteration.md`, `utils/memory/decisions.md`, `utils/memory/known-issues.md`, `utils/memory/iteration-state.json`, and active Git branch/SHA by path.
2. **Unpersisted Session State**: Summarize only decisions settled in chat, ruled-out dead ends (e.g., failed store endpoints/headers), and the immediate next step.
3. **Redact Secrets**: Replace any cookies, tokens, or credentials with `<REDACTED>`.
4. **Multi-Agent Entry Instruction**: Explicitly state the next `iteration_id` and required agent sequence (`planner-architect-agent` -> implementers -> `test-runner-agent` -> `critic-agent`) so the receiving session does not bypass the multi-agent pipeline.
