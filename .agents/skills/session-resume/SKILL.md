---
name: session-resume
description: Fast context hydration at the start of any new CLI session or iteration.
---

# Session Resume Protocol

1. Run `bash .agents/hooks/pre_task_audit.sh`.
2. Read `utils/memory/INDEX.md` and `utils/plan/STATUS.md`.
3. Read only the `utils/memory/modules/*.md` digests and `utils/memory/known-issues.md` entries relevant to the active task.
4. Verify `.venv/bin/pytest -q` passes before starting new edits.
