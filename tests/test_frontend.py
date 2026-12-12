"""Frontend hygiene, design-system, and static asset serving tests."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from backend.main import app as backend_app

ROOT = Path(__file__).resolve().parents[1]
FRONTEND_DIR = ROOT / "frontend"
JS_MODULES = ("api.js", "state.js", "search.js", "dashboard.js", "charts.js", "cart.js")


def test_frontend_files_and_design_tokens() -> None:
    """All zero-build frontend modules and required --scout-* CSS tokens must exist."""
    index_html = (FRONTEND_DIR / "index.html").read_text()
    styles_css = (FRONTEND_DIR / "styles.css").read_text()
    charts_js = (FRONTEND_DIR / "js" / "charts.js").read_text()
    api_js = (FRONTEND_DIR / "js" / "api.js").read_text()

    for token in ("--scout-surface", "--scout-border", "--scout-accent"):
        assert token in styles_css

    assert "tabular-nums" in styles_css
    assert "chart.js@4.4.7" in index_html
    assert 'type="module"' in index_html
    assert "js/dashboard.js" in index_html

    for module_name in JS_MODULES:
        assert (FRONTEND_DIR / "js" / module_name).is_file()

    # ADR-004: in-place Chart.js update without destroy/recreate
    assert ".update('none')" in charts_js or '.update("none")' in charts_js

    # Relative /api/... calls only
    assert '"/api/' in api_js
    assert "127.0.0.1" not in api_js
    assert "localhost" not in api_js


def test_frontend_bans_datalist_and_autocomplete_on() -> None:
    """No <datalist> or autocomplete='on' may appear in frontend/, and inputs use autocomplete='off'."""
    for path in FRONTEND_DIR.rglob("*"):
        if path.suffix in {".html", ".js"}:
            txt = path.read_text(errors="ignore")
            assert "<datalist" not in txt.lower(), f"Forbidden <datalist> in {path}"
            assert not re.search(
                r'autocomplete\s*=\s*["\']on["\']', txt, re.IGNORECASE
            ), f'Forbidden autocomplete="on" in {path}'

    index_html = (FRONTEND_DIR / "index.html").read_text()
    inputs = re.findall(r"<input\b[^>]*>", index_html, flags=re.IGNORECASE)
    assert len(inputs) >= 4
    for tag in inputs:
        assert 'autocomplete="off"' in tag, f"Missing autocomplete='off' on {tag}"


def test_frontend_static_assets_served_with_200() -> None:
    """StaticFiles mount on backend_app serves index.html, styles.css, and all ES modules with HTTP 200."""
    with TestClient(backend_app) as client:
        res_index = client.get("/")
        assert res_index.status_code == 200
        assert "BH Grocery Scout" in res_index.text

        res_css = client.get("/styles.css")
        assert res_css.status_code == 200
        assert "--scout-surface" in res_css.text

        for module_name in JS_MODULES:
            res_js = client.get(f"/js/{module_name}")
            assert res_js.status_code == 200
