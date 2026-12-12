"""Frontend hygiene, design-system, and static asset serving tests."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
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


def test_frontend_dynamic_multistore_and_wholesale_hygiene() -> None:
    """Frontend must not hardcode 2-store copy/channels and must define wholesale/table-wrap styles."""
    index_html = (FRONTEND_DIR / "index.html").read_text()
    styles_css = (FRONTEND_DIR / "styles.css").read_text()
    dashboard_js = (FRONTEND_DIR / "js" / "dashboard.js").read_text()
    search_js = (FRONTEND_DIR / "js" / "search.js").read_text()
    cart_js = (FRONTEND_DIR / "js" / "cart.js").read_text()

    assert "Carrefour & Supernosso" not in index_html
    assert "Carrefour &amp; Supernosso" not in index_html
    assert 'id="search-subtitle"' in index_html
    assert "scout-table-wrap" in index_html
    assert "min-w-0" in index_html

    assert "--scout-wholesale" in styles_css
    assert ".scout-badge-wholesale" in styles_css
    assert ".scout-table-wrap" in styles_css

    assert 'store.slug === "carrefour"' not in dashboard_js
    assert "scout-badge-wholesale" in dashboard_js
    assert "scout-badge-wholesale" in search_js
    assert "data-store-reset" in search_js
    assert "scout-badge-wholesale" in cart_js
    assert "single_store_options" in cart_js


def test_frontend_js_renders_four_stores_and_wholesale_badges() -> None:
    """Execute ES modules in Node with a minimal DOM mock to verify 4-store & wholesale rendering."""
    node_bin = shutil.which("node")
    assert node_bin is not None, "node is required for JS syntax and DOM-mock verification"

    stores = [
        {"slug": "carrefour", "name": "Carrefour"},
        {"slug": "supernosso", "name": "Supernosso"},
        {"slug": "atacadao", "name": "Atacadão"},
        {"slug": "apoio", "name": "Apoio Mineiro"},
    ]

    script = f"""
import {{ setState }} from {(FRONTEND_DIR / "js" / "state.js").as_uri()!r};
import {{ renderStorePills, renderSearchResults }} from {(FRONTEND_DIR / "js" / "search.js").as_uri()!r};
import {{ renderCart }} from {(FRONTEND_DIR / "js" / "cart.js").as_uri()!r};

const elements = new Map();
function makeEl(id) {{
    const el = {{
        id,
        innerHTML: "",
        textContent: "",
        value: "",
        classList: {{
            _set: new Set(),
            add(c) {{ this._set.add(c); }},
            remove(c) {{ this._set.delete(c); }},
            contains(c) {{ return this._set.has(c); }},
        }},
    }};
    elements.set(id, el);
    return el;
}}

for (const id of [
    "search-store-pills",
    "search-results",
    "search-meta",
    "search-errors",
    "cart-items-list",
    "cart-empty",
    "cart-results",
]) {{
    makeEl(id);
}}

globalThis.document = {{
    getElementById(id) {{
        return elements.get(id) || null;
    }},
}};

const stores = {json.dumps(stores)};
setState((s) => {{
    s.stores = stores;
    s.search.query = "arroz";
    s.search.selectedStores = ["apoio"];
    s.search.total = 1;
    s.search.results = [
        {{
            store_slug: "apoio",
            store_name: "Apoio Mineiro",
            sku_id: "555",
            title: "Arroz 5kg",
            price: 22.90,
            list_price: null,
            unit_price: 4.58,
            unit_type: "kg",
            wholesale_price: 20.50,
            wholesale_min_qty: 3,
            in_stock: true,
            in_store_now: true,
            shipping_estimate: "6h",
            pickup_branch_name: "Loja 523",
            public_url: "https://www.apoioentrega.com/arroz/p",
        }},
    ];
    s.compare.products = [{{ product_id: 1, name: "Arroz 5kg" }}];
    s.cart.quantities = {{ 1: 3 }};
    s.cart.simulation = {{
        recommend_split: true,
        full_cart_only_via_split: false,
        savings_vs_best_single: 4.00,
        savings_pct: 6.1,
        best_single_store: {{
            store_slug: "carrefour",
            store_name: "Carrefour",
            pickup_branch_name: "Pampulha",
            available_count: 1,
            missing_count: 0,
            complete_coverage: true,
            total_price: 65.50,
            missing_items: [],
        }},
        single_store_options: stores.map((st, idx) => ({{
            store_slug: st.slug,
            store_name: st.name,
            available_count: 1,
            missing_count: 0,
            total_price: 65.50 + idx,
        }})),
        optimal_split: {{
            store_count: 1,
            covered_count: 1,
            total_price: 61.50,
            unavailable_items: [],
            store_groups: [
                {{
                    store_slug: "apoio",
                    store_name: "Apoio Mineiro",
                    pickup_branch_name: "Loja 523",
                    store_subtotal: 61.50,
                    items: [
                        {{
                            product_id: 1,
                            product_name: "Arroz 5kg",
                            quantity: 3,
                            unit_price_paid: 20.50,
                            line_subtotal: 61.50,
                            wholesale_applied: true,
                            wholesale_price: 20.50,
                            wholesale_min_qty: 3,
                        }},
                    ],
                }},
            ],
        }},
    }};
}});

renderStorePills();
renderSearchResults();
renderCart();

const pillsHtml = elements.get("search-store-pills").innerHTML;
const searchHtml = elements.get("search-results").innerHTML;
const cartHtml = elements.get("cart-results").innerHTML;

console.log(JSON.stringify({{ pillsHtml, searchHtml, cartHtml }}));
"""
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    rendered = json.loads(proc.stdout)

    pills_html = rendered["pillsHtml"]
    assert 'data-store-reset="true"' in pills_html
    for store in stores:
        assert f'data-store-slug="{store["slug"]}"' in pills_html
        assert store["name"] in pills_html

    search_html = rendered["searchHtml"]
    assert "scout-badge-wholesale" in search_html
    assert "Bulk 3+" in search_html

    cart_html = rendered["cartHtml"]
    assert "scout-badge-wholesale" in cart_html
    assert "Bulk 3+" in cart_html
    for store in stores:
        assert store["name"] in cart_html
