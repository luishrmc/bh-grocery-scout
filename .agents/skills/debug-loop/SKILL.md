---
name: debug-loop
description: Diagnose hard bugs, flaky scraper failures, and concurrency races through a 6-phase red feedback loop.
---

# Disciplined Bug Diagnosis Loop

1. **Red Loop**: Build one fast, deterministic command that fails on the exact symptom before editing production code.
2. **Minimize**: Strip unrelated inputs/config until only load-bearing elements remain.
3. **Ranked Hypotheses**: Formulate 3–5 falsifiable hypotheses (*"If X, then probe Y will change Z"*).
4. **Targeted Probe**: Test one variable at a time. Prefix temporary diagnostic logs with `[DEBUG-<id>]` (e.g. `[DEBUG-vtex1]`).
5. **Seam Regression Test & Fix**: Convert the minimized repro into a permanent seam test (`dev-tdd`), apply the minimal fix, and verify green.
6. **Cleanup**: Remove all `[DEBUG-<id>]` tags (enforced by `stop_test_gate.py` and `verify-iteration.sh`).
