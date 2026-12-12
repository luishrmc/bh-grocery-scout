---
name: design-system-audit
description: Validates --scout-* CSS tokens, banned autofill/datalist patterns, and Chart.js in-place update rules.
---

# Design System Audit

1. Verify `frontend/styles.css` defines `--scout-surface`, `--scout-border`, and `--scout-accent`.
2. Ensure no `<datalist>` elements or `autocomplete="on"` attributes exist in `frontend/`.
3. Ensure `<input type="search">` and form inputs explicitly set `autocomplete="off"`.
4. Run `python3 .agents/hooks/design_audit_gate.py` after `frontend/` edits.
