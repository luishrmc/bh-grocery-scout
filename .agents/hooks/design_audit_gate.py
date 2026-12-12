#!/usr/bin/env python3
"""Design Audit Gate: checks --scout-* CSS tokens, banned autofill patterns, and Chart.js rules."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIR = ROOT / "frontend"
STYLES_CSS = FRONTEND_DIR / "styles.css"
CHARTS_JS = FRONTEND_DIR / "js" / "charts.js"


def audit() -> list[str]:
    """Return a list of design-system violations (empty means PASS)."""
    errors: list[str] = []

    css_text = STYLES_CSS.read_text() if STYLES_CSS.exists() else ""
    for token in ("--scout-surface", "--scout-border", "--scout-accent"):
        if token not in css_text:
            errors.append(f"Missing CSS custom property {token} in frontend/styles.css")

    if FRONTEND_DIR.is_dir():
        for path in sorted(FRONTEND_DIR.rglob("*")):
            if path.suffix in {".html", ".js"}:
                txt = path.read_text(errors="ignore")
                rel = path.relative_to(ROOT).as_posix()
                if "<datalist" in txt.lower():
                    errors.append(f"Forbidden <datalist> element in {rel}")
                if re.search(r'autocomplete\s*=\s*["\']on["\']', txt, re.IGNORECASE):
                    errors.append(f"Forbidden autocomplete=\"on\" in {rel}")
                for m in re.finditer(r"<select\b", txt, re.IGNORECASE):
                    line_no = txt.count("\n", 0, m.start()) + 1
                    errors.append(
                        f"Forbidden native <select> element in {rel}:{line_no} "
                        "(use custom --scout-* dropdown component frontend/js/ui-select.js)"
                    )

    if CHARTS_JS.exists():
        charts_text = CHARTS_JS.read_text()
        if "new window.Chart(" in charts_text or "new Chart(" in charts_text:
            if ".update('none')" not in charts_text and '.update("none")' not in charts_text:
                errors.append(
                    "frontend/js/charts.js must support in-place updates via chart.update('none')"
                )

    return errors


def main() -> int:
    errors = audit()
    if errors:
        for err in errors:
            print(f"[FAIL][design-audit] {err}", file=sys.stderr)
        return 1
    print("[OK][design-audit] All frontend token and hygiene checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
