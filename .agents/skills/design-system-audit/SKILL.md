---
name: design-system-audit
description: Validates --scout-* CSS tokens, banned autofill/datalist patterns, and Chart.js in-place update rules.
---

# Design System Audit

1. Verify `frontend/styles.css` defines `--scout-surface`, `--scout-border`, and `--scout-accent`.
2. Ensure no `<datalist>` elements, raw native `<select>` elements, or `autocomplete="on"` attributes exist in `frontend/`.
3. Use the custom `--scout-*` listbox/combobox component (`frontend/js/ui-select.js`) with keyboard arrow/`Escape` support and `autocomplete="off"` instead of OS-default `<select>` menus.
4. Style all modals, filter bars, and aisle category pills/badges strictly with existing `--scout-*` CSS variables (`--scout-surface`, `--scout-border`, `--scout-accent`, etc.) and `tabular-nums` for prices/metrics.
5. Ensure `<input type="search">` and form inputs explicitly set `autocomplete="off"`.
6. Run `python3 .agents/hooks/design_audit_gate.py` after `frontend/` edits.
