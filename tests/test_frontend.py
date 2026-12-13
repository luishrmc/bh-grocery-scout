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
JS_MODULES = (
    "api.js",
    "state.js",
    "ui-select.js",
    "search.js",
    "grocery-list.js",
    "checklist.js",
    "dashboard.js",
    "charts.js",
    "cart.js",
)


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
    """No <datalist>, native <select>, or autocomplete='on' may appear in frontend/, and inputs use autocomplete='off'."""
    for path in FRONTEND_DIR.rglob("*"):
        if path.suffix in {".html", ".js"}:
            txt = path.read_text(errors="ignore")
            assert "<datalist" not in txt.lower(), f"Forbidden <datalist> in {path}"
            assert not re.search(
                r"<select\b", txt, re.IGNORECASE
            ), f"Forbidden native <select> in {path}"
            assert not re.search(
                r'autocomplete\s*=\s*["\']on["\']', txt, re.IGNORECASE
            ), f'Forbidden autocomplete="on" in {path}'

    index_html = (FRONTEND_DIR / "index.html").read_text()
    inputs = re.findall(r"<input\b[^>]*>", index_html, flags=re.IGNORECASE)
    assert len(inputs) >= 6
    for tag in inputs:
        assert 'autocomplete="off"' in tag, f"Missing autocomplete='off' on {tag}"

    styles_css = (FRONTEND_DIR / "styles.css").read_text()
    for selector in (".scout-select", ".scout-select-trigger", ".scout-select-menu", ".scout-select-option", ".scout-badge-aisle"):
        assert selector in styles_css

    for panel_id in ("search-section", "search-controls", "search-sort-container", "grocery-list-panel", "compare-section", "cart-section"):
        assert f'id="{panel_id}"' in index_html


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
import {{ renderSessionBadges }} from {(FRONTEND_DIR / "js" / "dashboard.js").as_uri()!r};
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
    "session-badges",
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
    s.sessions = [
        {{
            store_slug: "carrefour",
            cep: "31270110",
            pickup_branch_name: "Pampulha",
            branch_neighborhood: "São Luiz",
            branch_address: "Av. Antônio Carlos, 7596, São Luiz, Belo Horizonte/MG",
            maps_url: "https://www.google.com/maps/search/?api=1&query=-19.855,-43.965",
        }},
        {{
            store_slug: "supernosso",
            cep: "31270110",
            pickup_branch_name: "Loja Pampulha",
            branch_neighborhood: "Ouro Preto",
            branch_address: "Av. Fleming, 500, Ouro Preto",
            maps_url: "javascript:alert(1)",
        }},
    ];
    s.search.query = "arroz";
    s.search.loading = true;
}});

renderSearchResults();
const loadingMetaText = elements.get("search-meta").textContent;

setState((s) => {{
    s.search.loading = false;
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
            branch_neighborhood: "São Luiz",
            branch_address: "Av. Antônio Carlos, 7596, São Luiz",
            maps_url: "https://www.google.com/maps/search/?api=1&query=-19.855,-43.965",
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
                    branch_neighborhood: "Santa Rosa",
                    branch_address: "Av. Presidente Antônio Carlos, 7600",
                    maps_url: "https://www.google.com/maps/search/?api=1&query=-19.865,-43.963",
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
                {{
                    store_slug: "supernosso",
                    store_name: "Supernosso",
                    pickup_branch_name: "Loja Pampulha",
                    branch_neighborhood: "Ouro Preto",
                    branch_address: "Av. Fleming, 500",
                    maps_url: "javascript:alert(2)",
                    store_subtotal: 10.00,
                    items: [],
                }},
            ],
        }},
    }};
}});

renderSessionBadges();
renderStorePills();
renderSearchResults();
renderCart();

const badgesHtml = elements.get("session-badges").innerHTML;
const pillsHtml = elements.get("search-store-pills").innerHTML;
const searchMetaText = elements.get("search-meta").textContent;
const searchHtml = elements.get("search-results").innerHTML;
const cartHtml = elements.get("cart-results").innerHTML;

console.log(JSON.stringify({{ badgesHtml, pillsHtml, loadingMetaText, searchMetaText, searchHtml, cartHtml }}));
"""
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    rendered = json.loads(proc.stdout)

    assert "CEP 31270110" in rendered["loadingMetaText"]
    assert "CEP undefined" not in rendered["loadingMetaText"]
    assert "CEP 31270110" in rendered["searchMetaText"]
    assert "CEP undefined" not in rendered["searchMetaText"]

    badges_html = rendered["badgesHtml"]
    assert "Pampulha · São Luiz" in badges_html
    assert "Av. Antônio Carlos, 7596, São Luiz, Belo Horizonte/MG" in badges_html
    assert "https://www.google.com/maps/search/?api=1&amp;query=-19.855,-43.965" in badges_html
    assert 'target="_blank" rel="noopener noreferrer"' in badges_html
    assert "Loja Pampulha · Ouro Preto" in badges_html
    assert "javascript:" not in badges_html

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
    assert "Pampulha · São Luiz" in cart_html
    assert "Loja 523 · Santa Rosa" in cart_html
    assert "https://www.google.com/maps/search/?api=1&amp;query=-19.855,-43.965" in cart_html
    assert "https://www.google.com/maps/search/?api=1&amp;query=-19.865,-43.963" in cart_html
    assert "javascript:" not in cart_html
    for store in stores:
        assert store["name"] in cart_html


def test_frontend_search_abort_controller_cancellation() -> None:
    """AbortController cancels superseded /api/search requests without error toast or banner."""
    node_bin = shutil.which("node")
    assert node_bin is not None, "node is required for JS syntax and DOM-mock verification"

    script = f"""
import {{ apiFetch, searchProducts }} from {(FRONTEND_DIR / "js" / "api.js").as_uri()!r};
import {{ getState, setState }} from {(FRONTEND_DIR / "js" / "state.js").as_uri()!r};
import {{ abortActiveSearch, initSearch, runSearch }} from {(FRONTEND_DIR / "js" / "search.js").as_uri()!r};

const elements = new Map();
function makeEl(id) {{
    const listeners = new Map();
    const el = {{
        id,
        innerHTML: "",
        textContent: "",
        value: "",
        checked: false,
        disabled: false,
        classList: {{
            _set: new Set(),
            add(c) {{ this._set.add(c); }},
            remove(c) {{ this._set.delete(c); }},
            contains(c) {{ return this._set.has(c); }},
        }},
        addEventListener(type, fn) {{
            if (!listeners.has(type)) listeners.set(type, []);
            listeners.get(type).push(fn);
        }},
        async dispatch(type, event = {{}}) {{
            for (const fn of listeners.get(type) || []) {{
                await fn(event);
            }}
        }},
    }};
    elements.set(id, el);
    return el;
}}

for (const id of [
    "search-form",
    "search-query",
    "search-in-store-only",
    "search-store-pills",
    "search-results",
    "search-meta",
    "search-errors",
    "cep-input",
    "search-submit-btn",
]) {{
    makeEl(id);
}}
elements.get("cep-input").value = "31270110";

globalThis.document = {{
    getElementById(id) {{
        return elements.get(id) || null;
    }},
}};

const fetchCalls = [];
const toasts = [];
let nextMode = "deferred";

function makeAbortError() {{
    const err = new Error("The operation was aborted.");
    err.name = "AbortError";
    return err;
}}

globalThis.fetch = (url, options = {{}}) => {{
    const call = {{ url, options, signal: options.signal || null }};
    fetchCalls.push(call);

    if (nextMode === "immediate-ok") {{
        return Promise.resolve({{
            ok: true,
            status: 200,
            headers: {{ get: () => "application/json" }},
            json: async () => ({{ ok: true, url }}),
        }});
    }}

    if (nextMode === "network-error") {{
        return Promise.reject(new Error("Upstream timeout"));
    }}

    return new Promise((resolve, reject) => {{
        call.resolve = (payload) => resolve({{
            ok: true,
            status: 200,
            headers: {{ get: () => "application/json" }},
            json: async () => payload,
        }});
        call.reject = reject;
        if (call.signal) {{
            if (call.signal.aborted) {{
                reject(makeAbortError());
            }} else {{
                call.signal.addEventListener("abort", () => reject(makeAbortError()), {{ once: true }});
            }}
        }}
    }});
}};

// 1. Direct apiFetch + searchProducts signal & refresh forwarding
nextMode = "immediate-ok";
const directCtrl = new AbortController();
await apiFetch("/api/health", {{ signal: directCtrl.signal }});
await searchProducts({{ q: "cafe", refresh: true }}, {{ signal: directCtrl.signal }});
const directSignalOk = fetchCalls[0].signal === directCtrl.signal;
const searchUrlOk = fetchCalls[1].url.includes("refresh=true") && fetchCalls[1].signal === directCtrl.signal;

// 2. Superseded runSearch aborts first request and keeps second results intact
nextMode = "deferred";
setState((s) => {{
    s.stores = [
        {{ slug: "carrefour", name: "Carrefour" }},
        {{ slug: "supernosso", name: "Supernosso" }},
    ];
}});
initSearch({{
    showToast: (msg, kind) => toasts.push({{ msg, kind }}),
}});

const p1 = runSearch("arroz");
const call1 = fetchCalls[2];
const abortedBeforeSecond = call1.signal.aborted;

const p2 = runSearch("feijao");
const call2 = fetchCalls[3];
const abortedAfterSecond = call1.signal.aborted;
const secondActive = call2.signal.aborted === false;

call2.resolve({{
    cep: "31270110",
    total: 1,
    store_errors: [],
    results: [
        {{
            store_slug: "carrefour",
            store_name: "Carrefour",
            sku_id: "900",
            title: "Feijao Carioca 1kg",
            price: 8.50,
            list_price: null,
            unit_price: 8.50,
            unit_type: "kg",
            wholesale_price: null,
            wholesale_min_qty: null,
            in_stock: true,
            in_store_now: true,
        }},
    ],
}});

await Promise.all([p1, p2]);
const metaAfterSecond = elements.get("search-meta").textContent;
const errorAfterSecond = getState().search.error;
const resultsAfterSecond = getState().search.results.map((r) => r.title);
const toastsAfterSecond = toasts.length;

// 3. Store pill click and in-store-only toggle abort in-flight search cleanly
const p3 = runSearch("leite");
const call3 = fetchCalls[4];
const pillTarget = {{
    closest(sel) {{
        if (sel === "button[data-store-slug]") {{
            return {{ dataset: {{ storeSlug: "supernosso" }} }};
        }}
        return null;
    }},
}};
const pillPromise = elements.get("search-store-pills").dispatch("click", {{ target: pillTarget }});
const call3AbortedByPill = call3.signal.aborted;
const call4 = fetchCalls[5];

const toggleEl = elements.get("search-in-store-only");
toggleEl.checked = true;
const togglePromise = toggleEl.dispatch("change", {{}});
const call4AbortedByToggle = call4.signal.aborted;
const call5 = fetchCalls[6];

call5.resolve({{
    cep: "31270110",
    total: 0,
    store_errors: [],
    results: [],
}});
await Promise.all([p3, pillPromise, togglePromise]);
const metaAfterToggle = elements.get("search-meta").textContent;
const errorAfterToggle = getState().search.error;
const toastsAfterToggle = toasts.length;

// 4. Direct abortActiveSearch() resets loading without error banner
const p6 = runSearch("macarrao");
abortActiveSearch();
await p6;
const loadingAfterManualAbort = getState().search.loading;
const errorAfterManualAbort = getState().search.error;
const metaAfterManualAbort = elements.get("search-meta").textContent;

// 5. Non-abort errors still surface "Search failed: ..."
nextMode = "network-error";
await runSearch("acucar");
const errorAfterRealFailure = getState().search.error;
const metaAfterRealFailure = elements.get("search-meta").textContent;

console.log(JSON.stringify({{
    directSignalOk,
    searchUrlOk,
    abortedBeforeSecond,
    abortedAfterSecond,
    secondActive,
    metaAfterSecond,
    errorAfterSecond,
    resultsAfterSecond,
    toastsAfterSecond,
    call3AbortedByPill,
    call4AbortedByToggle,
    metaAfterToggle,
    errorAfterToggle,
    toastsAfterToggle,
    loadingAfterManualAbort,
    errorAfterManualAbort,
    metaAfterManualAbort,
    errorAfterRealFailure,
    metaAfterRealFailure,
}}));
"""
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(proc.stdout)

    assert out["directSignalOk"] is True
    assert out["searchUrlOk"] is True
    assert out["abortedBeforeSecond"] is False
    assert out["abortedAfterSecond"] is True
    assert out["secondActive"] is True
    assert "Search failed" not in out["metaAfterSecond"]
    assert out["errorAfterSecond"] is None
    assert out["resultsAfterSecond"] == ["Feijao Carioca 1kg"]
    assert out["toastsAfterSecond"] == 0

    assert out["call3AbortedByPill"] is True
    assert out["call4AbortedByToggle"] is True
    assert "Search failed" not in out["metaAfterToggle"]
    assert out["errorAfterToggle"] is None
    assert out["toastsAfterToggle"] == 0

    assert out["loadingAfterManualAbort"] is False
    assert out["errorAfterManualAbort"] is None
    assert "Search failed" not in out["metaAfterManualAbort"]

    assert out["errorAfterRealFailure"] == "Upstream timeout"
    assert out["metaAfterRealFailure"] == "Search failed: Upstream timeout"


_DOM_MOCK_PRELUDE = """
function unescapeAttr(val) {
    return String(val ?? "")
        .replace(/&quot;/g, '"')
        .replace(/&#39;/g, "'")
        .replace(/&lt;/g, "<")
        .replace(/&gt;/g, ">")
        .replace(/&amp;/g, "&");
}

function toCamelCase(attrName) {
    return attrName.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
}

function makeClassList(el) {
    return {
        _set: new Set(),
        _syncFrom(clsStr) {
            this._set = new Set(String(clsStr || "").split(/\\s+/).filter(Boolean));
        },
        add(...items) {
            for (const c of items) if (c) this._set.add(c);
            el.attributes.class = Array.from(this._set).join(" ");
        },
        remove(...items) {
            for (const c of items) this._set.delete(c);
            el.attributes.class = Array.from(this._set).join(" ");
        },
        contains(c) {
            return this._set.has(c);
        },
    };
}

function matchesSingleSelector(el, sel) {
    let rest = sel.trim();
    if (!rest) return false;

    const tagMatch = rest.match(/^[a-zA-Z0-9_-]+/);
    if (tagMatch) {
        if (el.tagName !== tagMatch[0].toLowerCase()) return false;
        rest = rest.slice(tagMatch[0].length);
    }

    while (rest.length > 0) {
        if (rest.startsWith("#")) {
            const m = rest.match(/^#([a-zA-Z0-9_-]+)/);
            if (!m || el.id !== m[1]) return false;
            rest = rest.slice(m[0].length);
        } else if (rest.startsWith(".")) {
            const m = rest.match(/^\\.([a-zA-Z0-9_-]+)/);
            if (!m || !el.classList.contains(m[1])) return false;
            rest = rest.slice(m[0].length);
        } else if (rest.startsWith("[")) {
            const m = rest.match(/^\\[([^\\]=]+)(?:="([^"]*)")?\\]/);
            if (!m) return false;
            const attrKey = m[1].trim();
            const expected = m[2];
            const actual = el.getAttribute(attrKey);
            if (expected !== undefined) {
                if (actual !== expected) return false;
            } else if (actual === null) {
                return false;
            }
            rest = rest.slice(m[0].length);
        } else {
            return false;
        }
    }
    return true;
}

function matchesSelector(el, selector) {
    return selector
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean)
        .some((part) => matchesSingleSelector(el, part));
}

function createDomEnv() {
    const byId = new Map();
    const docListeners = new Map();
    const focused = [];

    function createNode(tagName, attrs = {}) {
        const listeners = new Map();
        const node = {
            tagName: tagName.toLowerCase(),
            attributes: {},
            dataset: {},
            children: [],
            parentElement: null,
            _text: "",
            _rawInnerHtml: "",
            disabled: false,
            checked: false,
            value: "",
            classList: null,
            scrollCalls: 0,
            get id() {
                return this.attributes.id || "";
            },
            set id(v) {
                this.setAttribute("id", v);
            },
            get firstElementChild() {
                return this.children[0] || null;
            },
            get textContent() {
                if (this.children.length === 0) return this._text;
                return this._text + this.children.map((c) => c.textContent).join("");
            },
            set textContent(val) {
                this.children = [];
                this._text = String(val ?? "");
                this._rawInnerHtml = this._text;
            },
            get innerHTML() {
                return this._rawInnerHtml;
            },
            set innerHTML(html) {
                this._rawInnerHtml = String(html ?? "");
                this.children = [];
                this._text = "";
                parseHtmlInto(this, this._rawInnerHtml);
            },
            setAttribute(name, value) {
                const key = String(name);
                const strVal = String(value ?? "");
                this.attributes[key] = strVal;
                if (key === "id" && strVal) byId.set(strVal, this);
                if (key === "class") this.classList._syncFrom(strVal);
                if (key.startsWith("data-")) this.dataset[toCamelCase(key)] = strVal;
                if (key === "disabled") this.disabled = true;
                if (key === "checked") this.checked = true;
                if (key === "value") this.value = strVal;
            },
            getAttribute(name) {
                return Object.prototype.hasOwnProperty.call(this.attributes, name)
                    ? this.attributes[name]
                    : null;
            },
            removeAttribute(name) {
                delete this.attributes[name];
                if (name.startsWith("data-")) delete this.dataset[toCamelCase(name)];
                if (name === "disabled") this.disabled = false;
            },
            appendChild(child) {
                child.parentElement = this;
                this.children.push(child);
                return child;
            },
            contains(other) {
                let curr = other;
                while (curr) {
                    if (curr === this) return true;
                    curr = curr.parentElement;
                }
                return false;
            },
            closest(selector) {
                let curr = this;
                while (curr) {
                    if (matchesSelector(curr, selector)) return curr;
                    curr = curr.parentElement;
                }
                return null;
            },
            querySelectorAll(selector) {
                const found = [];
                function walk(el) {
                    for (const child of el.children) {
                        if (matchesSelector(child, selector)) found.push(child);
                        walk(child);
                    }
                }
                walk(this);
                return found;
            },
            querySelector(selector) {
                return this.querySelectorAll(selector)[0] || null;
            },
            addEventListener(type, fn) {
                if (!listeners.has(type)) listeners.set(type, []);
                listeners.get(type).push(fn);
            },
            async dispatchEvent(event) {
                if (!event.target) {
                    try {
                        Object.defineProperty(event, "target", { value: this, configurable: true });
                    } catch {
                        // ignore non-configurable target
                    }
                }
                if (typeof event.preventDefault !== "function") event.preventDefault = () => {};
                if (typeof event.stopPropagation !== "function") event.stopPropagation = () => {};
                let curr = this;
                while (curr) {
                    const list = curr._listeners?.get(event.type) || [];
                    for (const fn of list) {
                        await fn(event);
                    }
                    if (!event.bubbles) break;
                    curr = curr.parentElement;
                }
                if (event.bubbles !== false) {
                    for (const fn of docListeners.get(event.type) || []) {
                        await fn(event);
                    }
                }
            },
            focus() {
                focused.push(this);
            },
            scrollIntoView() {
                this.scrollCalls += 1;
            },
            _listeners: listeners,
        };
        node.classList = makeClassList(node);
        for (const [k, v] of Object.entries(attrs)) {
            node.setAttribute(k, v);
        }
        return node;
    }

    const VOID_TAGS = new Set(["input", "br", "hr", "img", "meta", "link"]);

    function parseHtmlInto(root, html) {
        const stack = [root];
        const tokenRe = /<\\/?([a-zA-Z0-9]+)([^>]*)>|([^<]+)/g;
        let match;
        while ((match = tokenRe.exec(html)) !== null) {
            if (match[3] !== undefined) {
                const txt = unescapeAttr(match[3]);
                if (txt.trim()) {
                    const top = stack[stack.length - 1];
                    top._text += txt;
                }
                continue;
            }
            const fullTag = match[0];
            const tagName = match[1].toLowerCase();
            const attrStr = match[2] || "";
            if (fullTag.startsWith("</")) {
                if (stack.length > 1) stack.pop();
                continue;
            }
            const attrs = {};
            const attrRe = /([a-zA-Z0-9_:-]+)(?:="([^"]*)")?/g;
            let am;
            while ((am = attrRe.exec(attrStr)) !== null) {
                attrs[am[1]] = am[2] !== undefined ? unescapeAttr(am[2]) : "";
            }
            const child = createNode(tagName, attrs);
            stack[stack.length - 1].appendChild(child);
            if (!VOID_TAGS.has(tagName) && !fullTag.endsWith("/>")) {
                stack.push(child);
            }
        }
    }

    const bodyRoot = createNode("body", { id: "body-root" });

    const doc = {
        getElementById(id) {
            return byId.get(id) || null;
        },
        querySelectorAll(selector) {
            return bodyRoot.querySelectorAll(selector);
        },
        querySelector(selector) {
            return bodyRoot.querySelector(selector);
        },
        addEventListener(type, fn) {
            if (!docListeners.has(type)) docListeners.set(type, []);
            docListeners.get(type).push(fn);
        },
        async dispatchEvent(event) {
            if (typeof event.preventDefault !== "function") event.preventDefault = () => {};
            if (typeof event.stopPropagation !== "function") event.stopPropagation = () => {};
            for (const fn of docListeners.get(event.type) || []) {
                await fn(event);
            }
        },
        createElement(tag, attrs = {}) {
            const el = createNode(tag, attrs);
            bodyRoot.appendChild(el);
            return el;
        },
        body: bodyRoot,
        focused,
    };

    return { doc, createNode, bodyRoot };
}
"""


def test_frontend_ui_select_component() -> None:
    """Verify ui-select.js ARIA markup, keyboard navigation, outside click, and change callbacks."""
    node_bin = shutil.which("node")
    assert node_bin is not None, "node is required for JS syntax and DOM-mock verification"

    script = f"""
{_DOM_MOCK_PRELUDE}
import {{
    closeAllSelects,
    getSelectValue,
    initSelectDelegation,
    mountSelect,
    renderSelectHtml,
    setSelectValue,
}} from {(FRONTEND_DIR / "js" / "ui-select.js").as_uri()!r};

const {{ doc, createNode }} = createDomEnv();
globalThis.document = doc;
initSelectDelegation();

const container = doc.createElement("div", {{ id: "test-select-container" }});
const outsideEl = doc.createElement("div", {{ id: "outside-target" }});
const changes = [];
const customEvents = [];

const rawHtml = renderSelectHtml({{
    id: "aisle-picker",
    name: "category",
    value: "Mercearia & Grãos",
    options: [
        {{ value: "Mercearia & Grãos", label: "Mercearia & Grãos" }},
        {{ value: "Hortifrúti", label: "Hortifrúti" }},
        {{ value: "Bebidas", label: "Bebidas" }},
    ],
    ariaLabel: "Aisle picker",
}});

const selectEl = mountSelect(
    container,
    {{
        id: "aisle-picker",
        name: "category",
        value: "Mercearia & Grãos",
        options: [
            {{ value: "Mercearia & Grãos", label: "Mercearia & Grãos" }},
            {{ value: "Hortifrúti", label: "Hortifrúti" }},
            {{ value: "Bebidas", label: "Bebidas" }},
        ],
        ariaLabel: "Aisle picker",
    }},
    (detail) => changes.push(detail.value)
);

selectEl.addEventListener("scout-select-change", (ev) => customEvents.push(ev.detail.value));

const trigger = selectEl.querySelector('[role="combobox"]');
const menu = selectEl.querySelector('[role="listbox"]');
const options = selectEl.querySelectorAll('[role="option"]');

const initialExpanded = trigger.getAttribute("aria-expanded");
const initialHidden = menu.classList.contains("hidden");
const initialVal = getSelectValue(selectEl);

// Click trigger -> opens
await trigger.dispatchEvent({{ type: "click", bubbles: true, target: trigger }});
const expandedAfterClick = trigger.getAttribute("aria-expanded");
const hiddenAfterClick = menu.classList.contains("hidden");

// ArrowDown -> moves active to Hortifrúti, Enter commits
await trigger.dispatchEvent({{ type: "keydown", key: "ArrowDown", bubbles: true, target: trigger }});
const activeAfterDown = options[1].getAttribute("data-active");
await trigger.dispatchEvent({{ type: "keydown", key: "Enter", bubbles: true, target: trigger }});
const valAfterEnter = getSelectValue(selectEl);
const labelAfterEnter = selectEl.querySelector(".scout-select-label").textContent;
const hiddenAfterEnter = menu.classList.contains("hidden");
const opt1Selected = options[1].getAttribute("aria-selected");

// Re-open with ArrowDown, End -> Bebidas, ArrowUp -> Hortifrúti, Home -> Mercearia & Grãos, Escape closes without changing value
await trigger.dispatchEvent({{ type: "keydown", key: "ArrowDown", bubbles: true, target: trigger }});
await trigger.dispatchEvent({{ type: "keydown", key: "End", bubbles: true, target: trigger }});
const activeAfterEnd = options[2].getAttribute("data-active");
await trigger.dispatchEvent({{ type: "keydown", key: "ArrowUp", bubbles: true, target: trigger }});
const activeAfterUp = options[1].getAttribute("data-active");
await trigger.dispatchEvent({{ type: "keydown", key: "Home", bubbles: true, target: trigger }});
const activeAfterHome = options[0].getAttribute("data-active");
await trigger.dispatchEvent({{ type: "keydown", key: "Escape", bubbles: true, target: trigger }});
const valAfterEscape = getSelectValue(selectEl);
const hiddenAfterEscape = menu.classList.contains("hidden");

// Re-open and click option directly -> commits Bebidas
await trigger.dispatchEvent({{ type: "click", bubbles: true, target: trigger }});
await options[2].dispatchEvent({{ type: "click", bubbles: true, target: options[2] }});
const valAfterOptionClick = getSelectValue(selectEl);

// Re-open and outside click closes
await trigger.dispatchEvent({{ type: "click", bubbles: true, target: trigger }});
const openBeforeOutside = !menu.classList.contains("hidden");
await doc.dispatchEvent({{ type: "click", bubbles: true, target: outsideEl }});
const closedAfterOutside = menu.classList.contains("hidden");

// Silent vs non-silent setSelectValue
const silentOk = setSelectValue(selectEl, "Hortifrúti", {{ silent: true }});
const valAfterSilent = getSelectValue(selectEl);
const changesCountAfterSilent = changes.length;
setSelectValue(selectEl, "Mercearia & Grãos");
const changesAfterExplicit = changes.slice();

console.log(JSON.stringify({{
    hasNativeSelectTag: /<select\\b/i.test(rawHtml),
    roleCombobox: trigger.getAttribute("role"),
    roleListbox: menu.getAttribute("role"),
    optionCount: options.length,
    initialExpanded,
    initialHidden,
    initialVal,
    expandedAfterClick,
    hiddenAfterClick,
    activeAfterDown,
    valAfterEnter,
    labelAfterEnter,
    hiddenAfterEnter,
    opt1Selected,
    activeAfterEnd,
    activeAfterUp,
    activeAfterHome,
    valAfterEscape,
    hiddenAfterEscape,
    valAfterOptionClick,
    openBeforeOutside,
    closedAfterOutside,
    silentOk,
    valAfterSilent,
    changesCountAfterSilent,
    changesAfterExplicit,
    customEvents,
    focusedCount: doc.focused.length,
}}));
"""
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(proc.stdout)
    assert out["hasNativeSelectTag"] is False
    assert out["roleCombobox"] == "combobox"
    assert out["roleListbox"] == "listbox"
    assert out["optionCount"] == 3
    assert out["initialExpanded"] == "false"
    assert out["initialHidden"] is True
    assert out["initialVal"] == "Mercearia & Grãos"
    assert out["expandedAfterClick"] == "true"
    assert out["hiddenAfterClick"] is False
    assert out["activeAfterDown"] == "true"
    assert out["valAfterEnter"] == "Hortifrúti"
    assert out["labelAfterEnter"] == "Hortifrúti"
    assert out["hiddenAfterEnter"] is True
    assert out["opt1Selected"] == "true"
    assert out["activeAfterEnd"] == "true"
    assert out["activeAfterUp"] == "true"
    assert out["activeAfterHome"] == "true"
    assert out["valAfterEscape"] == "Hortifrúti"
    assert out["hiddenAfterEscape"] is True
    assert out["valAfterOptionClick"] == "Bebidas"
    assert out["openBeforeOutside"] is True
    assert out["closedAfterOutside"] is True
    assert out["silentOk"] is True
    assert out["valAfterSilent"] == "Hortifrúti"
    assert out["changesCountAfterSilent"] == 2
    assert out["changesAfterExplicit"] == ["Hortifrúti", "Bebidas", "Mercearia & Grãos"]
    assert out["customEvents"] == ["Hortifrúti", "Bebidas", "Mercearia & Grãos"]
    assert out["focusedCount"] >= 3


def test_frontend_search_sort_filter_and_cache() -> None:
    """Verify all 5 client search sorts, accent-insensitive/wholesale filters, cache-first store narrowing, and safe pinning."""
    node_bin = shutil.which("node")
    assert node_bin is not None, "node is required for JS syntax and DOM-mock verification"

    script = f"""
{_DOM_MOCK_PRELUDE}
import {{ getState, setState }} from {(FRONTEND_DIR / "js" / "state.js").as_uri()!r};
import {{
    getVisibleSearchResults,
    initSearch,
    renderStorePills,
    runSearch,
}} from {(FRONTEND_DIR / "js" / "search.js").as_uri()!r};
import {{ initSelectDelegation, setSelectValue }} from {(FRONTEND_DIR / "js" / "ui-select.js").as_uri()!r};

const {{ doc }} = createDomEnv();
globalThis.document = doc;
initSelectDelegation();

for (const id of [
    "search-form",
    "search-in-store-only",
    "search-wholesale-only",
    "search-text-filter",
    "search-sort-container",
    "search-linking-hint",
    "search-store-pills",
    "search-results",
    "search-meta",
    "search-errors",
]) {{
    doc.createElement("div", {{ id }});
}}
doc.createElement("input", {{ id: "search-query", value: "cafe" }});
doc.createElement("input", {{ id: "cep-input", value: "31270110" }});

const sampleResults = [
    {{
        store_slug: "supernosso",
        store_name: "Supernosso",
        sku_id: "SN-1",
        title: "Café Pilão Tradicional 500g",
        brand: "Pilão",
        price: 18.90,
        list_price: 21.90,
        unit_price: 37.80,
        unit_type: "kg",
        wholesale_price: null,
        wholesale_min_qty: null,
        in_stock: true,
        in_store_now: true,
    }},
    {{
        store_slug: "carrefour",
        store_name: "Carrefour",
        sku_id: "CF-2",
        title: "Café Melitta 250g",
        brand: "Melitta",
        price: 11.50,
        list_price: null,
        unit_price: 46.00,
        unit_type: "kg",
        wholesale_price: 9.80,
        wholesale_min_qty: 4,
        in_stock: true,
        in_store_now: false,
    }},
    {{
        store_slug: "apoio",
        store_name: "Apoio Mineiro",
        sku_id: "AP-3",
        title: "Cápsula Café 10un",
        brand: "3 Corações",
        price: 19.90,
        list_price: null,
        unit_price: 1.99,
        unit_type: "un",
        wholesale_price: 17.50,
        wholesale_min_qty: 6,
        in_stock: true,
        in_store_now: true,
    }},
    {{
        store_slug: "verdemar",
        store_name: "Verdemar",
        sku_id: "VD-4",
        title: "Café Gourmet Grãos 1kg",
        brand: "Verdemar",
        price: 55.00,
        list_price: null,
        unit_price: 55.00,
        unit_type: "kg",
        wholesale_price: null,
        wholesale_min_qty: null,
        in_stock: false,
        in_store_now: false,
    }},
];

// 1. Pure selector checks across all 5 sort modes & filters
const sortModes = {{
    in_store_first: getVisibleSearchResults(sampleResults, {{ sortBy: "in_store_first" }}).map((r) => r.sku_id),
    unit_price_asc: getVisibleSearchResults(sampleResults, {{ sortBy: "unit_price_asc" }}).map((r) => r.sku_id),
    price_asc: getVisibleSearchResults(sampleResults, {{ sortBy: "price_asc" }}).map((r) => r.sku_id),
    wholesale_asc: getVisibleSearchResults(sampleResults, {{ sortBy: "wholesale_asc" }}).map((r) => r.sku_id),
    store_name_asc: getVisibleSearchResults(sampleResults, {{ sortBy: "store_name_asc" }}).map((r) => r.sku_id),
}};
const wholesaleFiltered = getVisibleSearchResults(sampleResults, {{ wholesaleOnly: true }}).map((r) => r.sku_id);
const accentFiltered = getVisibleSearchResults(sampleResults, {{ textFilter: "pilao" }}).map((r) => r.sku_id);
const accentGraosFiltered = getVisibleSearchResults(sampleResults, {{ textFilter: "graos" }}).map((r) => r.sku_id);

// 2. DOM interaction: initial search + cache-first narrowing + broadening + safe pin
const fetchCalls = [];
const pinnedCalls = [];
globalThis.fetch = async (url, options = {{}}) => {{
    fetchCalls.push({{ url, options }});
    if (url.startsWith("/api/watchlist/pin")) {{
        const body = JSON.parse(options.body);
        return {{
            ok: true,
            status: 201,
            headers: {{ get: () => "application/json" }},
            json: async () => ({{ id: 77, name: body.name || "Linked", category: body.category }}),
        }};
    }}
    return {{
        ok: true,
        status: 200,
        headers: {{ get: () => "application/json" }},
        json: async () => ({{
            query: "cafe",
            cep: "31270110",
            total: sampleResults.length,
            store_errors: [],
            results: sampleResults,
        }}),
    }};
}};

setState((s) => {{
    s.stores = [
        {{ slug: "carrefour", name: "Carrefour" }},
        {{ slug: "supernosso", name: "Supernosso" }},
        {{ slug: "apoio", name: "Apoio Mineiro" }},
        {{ slug: "verdemar", name: "Verdemar" }},
    ];
    s.compare.products = [{{ product_id: 10, name: "Café Existente" }}];
    s.groceryList.items = [{{ id: 5, name: "Café da manhã" }}];
    s.groceryList.linkingItemId = 5;
}});

initSearch({{
    onPinned: async (saved, linkingItemId) => pinnedCalls.push({{ saved, linkingItemId }}),
}});
renderStorePills();

await runSearch("cafe");
const fetchesAfterInitial = fetchCalls.length;

// Narrow to carrefour via store pill -> 0 extra fetches
const carrefourPill = doc.getElementById("search-store-pills").querySelector('button[data-store-slug="carrefour"]');
await carrefourPill.dispatchEvent({{ type: "click", bubbles: true, target: carrefourPill }});
const fetchesAfterNarrowStore = fetchCalls.length;
const cardsAfterNarrowStore = doc.getElementById("search-results").querySelectorAll("[data-search-card]").length;

// Toggle in-store-only -> 0 extra fetches (carrefour CF-2 has in_store_now=false -> 0 cards)
const inStoreInput = doc.getElementById("search-in-store-only");
inStoreInput.checked = true;
await inStoreInput.dispatchEvent({{ type: "change", bubbles: true, target: inStoreInput }});
const fetchesAfterInStoreNarrow = fetchCalls.length;
const cardsAfterInStoreNarrow = doc.getElementById("search-results").querySelectorAll("[data-search-card]").length;

// Reset stores & inStoreOnly back to all -> 0 extra fetches because fetchedAllStores=true
inStoreInput.checked = false;
await inStoreInput.dispatchEvent({{ type: "change", bubbles: true, target: inStoreInput }});
const resetPill = doc.getElementById("search-store-pills").querySelector('button[data-store-reset="true"]');
await resetPill.dispatchEvent({{ type: "click", bubbles: true, target: resetPill }});
const fetchesAfterReset = fetchCalls.length;

// Client-side sort via custom ui-select -> price_asc (CF-2 is first!) -> 0 fetches
const sortSelect = doc.getElementById("search-sort-select");
setSelectValue(sortSelect, "price_asc");
const fetchesAfterSort = fetchCalls.length;
const firstPinBtnAfterSort = doc.getElementById("search-results").querySelector("button[data-pin-sku]");
const firstSkuAfterSort = firstPinBtnAfterSort.getAttribute("data-pin-sku");

// Client-side text filter ("pilao") -> 0 fetches
const textInput = doc.getElementById("search-text-filter");
textInput.value = "pilao";
await textInput.dispatchEvent({{ type: "input", bubbles: true, target: textInput }});
const fetchesAfterTextFilter = fetchCalls.length;
const cardsAfterTextFilter = doc.getElementById("search-results").querySelectorAll("[data-search-card]").length;

// Clear text filter, sort price_asc, choose category on first card (CF-2), click Pin
textInput.value = "";
await textInput.dispatchEvent({{ type: "input", bubbles: true, target: textInput }});
const firstCard = doc.getElementById("search-results").querySelector("[data-search-card]");
const catSelect = firstCard.querySelector('[data-pin-category="true"]');
setSelectValue(catSelect, "Padaria & Matinais");
const pinBtn = firstCard.querySelector("button[data-pin-sku]");
await pinBtn.dispatchEvent({{ type: "click", bubbles: true, target: pinBtn }});

const pinBody = JSON.parse(fetchCalls[fetchCalls.length - 1].options.body);

// Broadening beyond cached store triggers a real fetch
setState((s) => {{
    s.search.selectedStores = ["carrefour"];
    s.search.lastFetchMeta = {{
        query: "cafe",
        cep: "31270110",
        fetchedAllStores: false,
        fetchedStores: new Set(["carrefour"]),
        fetchedInStoreOnly: false,
    }};
}});
renderStorePills();
const supernossoPill = doc.getElementById("search-store-pills").querySelector('button[data-store-slug="supernosso"]');
await supernossoPill.dispatchEvent({{ type: "click", bubbles: true, target: supernossoPill }});
const fetchesAfterBroaden = fetchCalls.length;

console.log(JSON.stringify({{
    sortModes,
    wholesaleFiltered,
    accentFiltered,
    accentGraosFiltered,
    fetchesAfterInitial,
    fetchesAfterNarrowStore,
    cardsAfterNarrowStore,
    fetchesAfterInStoreNarrow,
    cardsAfterInStoreNarrow,
    fetchesAfterReset,
    fetchesAfterSort,
    firstSkuAfterSort,
    fetchesAfterTextFilter,
    cardsAfterTextFilter,
    pinnedSkuId: pinBody.sku.sku_id,
    pinnedStoreSlug: pinBody.sku.store_slug,
    pinnedCategory: pinBody.category,
    pinnedCalls,
    fetchesAfterBroaden,
}}));
"""
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(proc.stdout)

    assert out["sortModes"]["in_store_first"] == ["AP-3", "SN-1", "CF-2", "VD-4"]
    assert out["sortModes"]["unit_price_asc"] == ["SN-1", "CF-2", "AP-3", "VD-4"]
    assert out["sortModes"]["price_asc"] == ["CF-2", "SN-1", "AP-3", "VD-4"]
    assert out["sortModes"]["wholesale_asc"] == ["CF-2", "AP-3", "SN-1", "VD-4"]
    assert out["sortModes"]["store_name_asc"] == ["AP-3", "CF-2", "SN-1", "VD-4"]
    assert out["wholesaleFiltered"] == ["AP-3", "CF-2"]
    assert out["accentFiltered"] == ["SN-1"]
    assert out["accentGraosFiltered"] == ["VD-4"]

    assert out["fetchesAfterInitial"] == 1
    assert out["fetchesAfterNarrowStore"] == 1
    assert out["cardsAfterNarrowStore"] == 1
    assert out["fetchesAfterInStoreNarrow"] == 1
    assert out["cardsAfterInStoreNarrow"] == 0
    assert out["fetchesAfterReset"] == 1
    assert out["fetchesAfterSort"] == 1
    assert out["firstSkuAfterSort"] == "CF-2"
    assert out["fetchesAfterTextFilter"] == 1
    assert out["cardsAfterTextFilter"] == 1
    assert out["pinnedSkuId"] == "CF-2"
    assert out["pinnedStoreSlug"] == "carrefour"
    assert out["pinnedCategory"] == "Padaria & Matinais"
    assert out["pinnedCalls"] == [
        {"saved": {"id": 77, "name": "Café Melitta 250g", "category": "Padaria & Matinais"}, "linkingItemId": 5}
    ]
    assert out["fetchesAfterBroaden"] == 3


def test_frontend_grocery_list_and_cart_integration() -> None:
    """Verify Brazilian aisle grouping, Search Deals linking, and Simulate Full List cart integration."""
    node_bin = shutil.which("node")
    assert node_bin is not None, "node is required for JS syntax and DOM-mock verification"

    script = f"""
{_DOM_MOCK_PRELUDE}
import {{ getState, setState }} from {(FRONTEND_DIR / "js" / "state.js").as_uri()!r};
import {{
    buildSimulatePayloadFromGroceryList,
    initGroceryList,
    renderGroceryList,
}} from {(FRONTEND_DIR / "js" / "grocery-list.js").as_uri()!r};
import {{ runCartSimulation }} from {(FRONTEND_DIR / "js" / "cart.js").as_uri()!r};

const {{ doc }} = createDomEnv();
globalThis.document = doc;

for (const id of [
    "grocery-add-form",
    "grocery-item-category-container",
    "grocery-item-product-container",
    "grocery-category-pills",
    "grocery-list-groups",
    "grocery-list-empty",
    "grocery-list-summary",
    "grocery-simulate-btn",
    "cart-items-list",
    "cart-empty",
    "cart-results",
    "cart-section",
    "search-section",
]) {{
    doc.createElement("div", {{ id }});
}}
doc.createElement("input", {{ id: "grocery-item-name" }});
doc.createElement("input", {{ id: "grocery-item-qty", value: "1" }});
doc.createElement("input", {{ id: "search-query", value: "" }});

const fetchCalls = [];
const searchDealsCalls = [];
const toasts = [];

globalThis.fetch = async (url, options = {{}}) => {{
    fetchCalls.push({{ url, options }});
    return {{
        ok: true,
        status: 200,
        headers: {{ get: () => "application/json" }},
        json: async () => ({{
            recommend_split: false,
            full_cart_only_via_split: false,
            savings_vs_best_single: 0,
            savings_pct: 0,
            best_single_store: null,
            single_store_options: [],
            optimal_split: {{ store_count: 1, covered_count: 1, total_price: 25.0, unavailable_items: [], store_groups: [] }},
        }}),
    }};
}};

setState((s) => {{
    s.compare.products = [
        {{ product_id: 1, name: "Arroz 5kg", offers: [{{ store_name: "Carrefour", in_stock: true, price: 22.9 }}] }},
        {{ product_id: 2, name: "Leite 1L", offers: [{{ store_name: "Supernosso", in_stock: true, price: 5.5 }}] }},
    ];
    s.groceryList.items = [
        {{ id: 101, name: "Suco de Laranja", category: "Bebidas", quantity: 2, product_id: null, checked: false }},
        {{ id: 102, name: "Arroz Camil", category: "Mercearia & Grãos", quantity: 2, product_id: 1, checked: false }},
        {{ id: 103, name: "Arroz Reserva", category: "Mercearia & Grãos", quantity: 3, product_id: 1, checked: false }},
        {{ id: 104, name: "Banana Prata", category: "Hortifrúti", quantity: 1, product_id: null, checked: true }},
        {{ id: 105, name: "Leite Integral", category: "Frios & Laticínios", quantity: 1, product_id: 2, checked: true }},
    ];
}});

initGroceryList({{
    onSearchDeals: async (item) => searchDealsCalls.push(item),
    onSimulateFullList: async () => await runCartSimulation(),
    showToast: (msg, tone) => toasts.push({{ msg, tone }}),
}});

const groupsEl = doc.getElementById("grocery-list-groups");
const aisleOrder = groupsEl.querySelectorAll("[data-aisle-group]").map((el) => el.getAttribute("data-aisle-group"));

// Pure payload helper sums duplicate unchecked linked product_id quantities & counts skipped unlinked
const simPayload = buildSimulatePayloadFromGroceryList();

// Clicking Hortifrúti pill filters displayed groups
const hortiPill = doc.getElementById("grocery-category-pills").querySelector('[data-grocery-category-filter="Hortifrúti"]');
await hortiPill.dispatchEvent({{ type: "click", bubbles: true, target: hortiPill }});
const aisleAfterFilter = groupsEl.querySelectorAll("[data-aisle-group]").map((el) => el.getAttribute("data-aisle-group"));

// Reset to all aisles and click Search Deals on Suco de Laranja (id=101, unlinked)
const allPill = doc.getElementById("grocery-category-pills").querySelector('[data-grocery-category-filter="all"]');
await allPill.dispatchEvent({{ type: "click", bubbles: true, target: allPill }});
const sucoDealsBtn = groupsEl.querySelector('button[data-grocery-action="search-deals"][data-item-id="101"]');
await sucoDealsBtn.dispatchEvent({{ type: "click", bubbles: true, target: sucoDealsBtn }});

const searchQueryAfterDeals = doc.getElementById("search-query").value;
const linkingIdAfterDeals = getState().groceryList.linkingItemId;
const searchScrollCalls = doc.getElementById("search-section").scrollCalls;

// Click Simulate Full List -> updates cart.quantities, calls /api/cart/simulate, warns about skipped unlinked
const simBtn = doc.getElementById("grocery-simulate-btn");
await simBtn.dispatchEvent({{ type: "click", bubbles: true, target: simBtn }});

const cartQuantitiesAfterSim = getState().cart.quantities;
const simFetchUrls = fetchCalls.map((c) => c.url);
const lastToastAfterSim = toasts[toasts.length - 1];

// When no unchecked items are linked, Simulate Full List warns and preserves existing cart
setState((s) => {{
    s.groceryList.items = [{{ id: 201, name: "Sabão em Pó", category: "Limpeza", quantity: 1, product_id: null, checked: false }}];
}});
renderGroceryList();
await simBtn.dispatchEvent({{ type: "click", bubbles: true, target: simBtn }});
const cartPreservedWhenNoLinks = getState().cart.quantities;
const warnToastWhenNoLinks = toasts[toasts.length - 1];

console.log(JSON.stringify({{
    aisleOrder,
    simPayload,
    aisleAfterFilter,
    searchQueryAfterDeals,
    linkingIdAfterDeals,
    searchScrollCalls,
    searchDealsCount: searchDealsCalls.length,
    cartQuantitiesAfterSim,
    simFetchUrls,
    lastToastAfterSim,
    cartPreservedWhenNoLinks,
    warnToastWhenNoLinks,
}}));
"""
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(proc.stdout)

    assert out["aisleOrder"] == [
        "Mercearia & Grãos",
        "Frios & Laticínios",
        "Hortifrúti",
        "Bebidas",
    ]
    assert out["simPayload"] == {
        "quantities": {"1": 5},
        "linkedItems": [{"product_id": 1, "quantity": 5}],
        "skippedUnlinkedCount": 1,
        "uncheckedCount": 3,
    }
    assert out["aisleAfterFilter"] == ["Hortifrúti"]
    assert out["searchQueryAfterDeals"] == "Suco de Laranja"
    assert out["linkingIdAfterDeals"] == 101
    assert out["searchScrollCalls"] == 1
    assert out["searchDealsCount"] == 1
    assert out["cartQuantitiesAfterSim"] == {"1": 5}
    assert out["simFetchUrls"] == ["/api/cart/simulate"]
    assert out["lastToastAfterSim"]["tone"] == "warn"
    assert "skipped 1 unlinked" in out["lastToastAfterSim"]["msg"]
    assert out["cartPreservedWhenNoLinks"] == {"1": 5}
    assert out["warnToastWhenNoLinks"]["tone"] == "warn"


def test_frontend_s1c6_hygiene_tokens_and_modals() -> None:
    """Verify S1C-6 badges, modal styles, modal IDs, and API functions adhere to design system."""
    index_html = (FRONTEND_DIR / "index.html").read_text()
    styles_css = (FRONTEND_DIR / "styles.css").read_text()
    api_js = (FRONTEND_DIR / "js" / "api.js").read_text()

    for selector in (".scout-badge-manual", ".scout-badge-stale", ".scout-modal-backdrop", ".scout-modal"):
        assert selector in styles_css

    for element_id in (
        "home-settings-btn",
        "home-origin-label",
        "add-manual-store-btn",
        "open-manual-price-btn",
        "home-settings-modal",
        "home-settings-form",
        "home-address-input",
        "home-cep-input",
        "home-lat-input",
        "home-lng-input",
        "manual-store-modal",
        "manual-store-form",
        "manual-store-name",
        "manual-store-cep",
        "manual-price-modal",
        "manual-price-form",
        "manual-price-store-container",
        "manual-price-product-container",
        "manual-price-category-container",
        "manual-price-unit-type-container",
        "manual-price-product-name-wrap",
        "manual-price-product-name",
        "manual-price-value",
        "manual-price-date",
    ):
        assert f'id="{element_id}"' in index_html

    for fn_name in ("getSettings", "updateSettings", "createManualStore", "logManualPrice"):
        assert fn_name in api_js


def test_frontend_travel_detour_and_manual_stale_badges() -> None:
    """Verify travel km/min, Directions links, detour banner, and Manual/Stale (>14d) badges."""
    node_bin = shutil.which("node")
    assert node_bin is not None, "node is required for JS syntax and DOM-mock verification"

    script = f"""
{_DOM_MOCK_PRELUDE}
import {{ formatHomeOriginLabel, formatTravelMeta, setState }} from {(FRONTEND_DIR / "js" / "state.js").as_uri()!r};
import {{ renderCompareTable, renderSessionBadges }} from {(FRONTEND_DIR / "js" / "dashboard.js").as_uri()!r};
import {{ renderStorePills }} from {(FRONTEND_DIR / "js" / "search.js").as_uri()!r};
import {{ renderCart }} from {(FRONTEND_DIR / "js" / "cart.js").as_uri()!r};

const {{ doc }} = createDomEnv();
globalThis.document = doc;

for (const id of [
    "session-badges",
    "search-store-pills",
    "compare-thead",
    "compare-tbody",
    "compare-empty",
    "compare-subtitle",
    "cart-items-list",
    "cart-empty",
    "cart-results",
]) {{
    doc.createElement("div", {{ id }});
}}

const stores = [
    {{ slug: "carrefour", name: "Carrefour", source_type: "vtex" }},
    {{ slug: "hortifruti-bairro", name: "Hortifrúti do Bairro", source_type: "manual" }},
];

setState((s) => {{
    s.stores = stores;
    s.sessions = [
        {{
            store_slug: "carrefour",
            source_type: "vtex",
            cep: "31270110",
            pickup_branch_name: "Pampulha",
            branch_neighborhood: "São Luiz",
            branch_address: "Av. Antônio Carlos, 7596",
            distance_km: 1.4,
            drive_minutes: 3,
            directions_url: "https://www.google.com/maps/dir/?api=1&origin=-19.8659,-43.9721&destination=-19.855,-43.965&travelmode=driving",
            maps_url: "https://www.google.com/maps/search/?api=1&query=-19.855,-43.965",
        }},
        {{
            store_slug: "hortifruti-bairro",
            source_type: "manual",
            cep: "31270110",
            pickup_branch_name: "Unidade Liberdade",
            branch_neighborhood: "Liberdade",
            branch_address: "Rua X, 120",
            distance_km: 0.9,
            drive_minutes: 2,
            directions_url: "https://www.google.com/maps/dir/?api=1&origin=-19.8659,-43.9721&destination=-19.86,-43.97&travelmode=driving",
        }},
    ];
    s.compare = {{
        loading: false,
        error: null,
        asOfDate: "2026-12-12",
        windowDays: 30,
        stores,
        products: [
            {{
                product_id: 1,
                name: "Tomate Italiano 1kg",
                target_query: "tomate",
                category: "Hortifrúti",
                best_unit_price: 6.90,
                best_unit_type: "kg",
                product_is_30d_low: false,
                offers: [
                    {{
                        sku_link_id: 11,
                        store_slug: "carrefour",
                        store_name: "Carrefour",
                        source_type: "vtex",
                        sku_id: "CF-10",
                        title: "Tomate 1kg",
                        in_stock: true,
                        in_store_now: true,
                        price: 8.90,
                        unit_price: 8.90,
                        unit_type: "kg",
                        is_30d_low: false,
                        delta_from_30d_low_pct: 5.0,
                        is_cheapest_offer: false,
                        public_url: "https://www.carrefour.com.br/tomate/p",
                    }},
                    {{
                        sku_link_id: 12,
                        store_slug: "hortifruti-bairro",
                        store_name: "Hortifrúti do Bairro",
                        source_type: "manual",
                        sku_id: "manual-hortifruti-p1",
                        title: "Tomate Italiano",
                        in_stock: true,
                        in_store_now: true,
                        price: 6.90,
                        unit_price: 6.90,
                        unit_type: "kg",
                        latest_scraped_date: "2026-11-27",
                        price_age_days: 15,
                        is_30d_low: true,
                        is_cheapest_offer: true,
                    }},
                ],
            }},
            {{
                product_id: 2,
                name: "Banana Prata 1kg",
                target_query: "banana",
                category: "Hortifrúti",
                best_unit_price: 5.20,
                best_unit_type: "kg",
                product_is_30d_low: false,
                offers: [
                    {{
                        sku_link_id: 22,
                        store_slug: "hortifruti-bairro",
                        store_name: "Hortifrúti do Bairro",
                        source_type: "manual",
                        sku_id: "manual-hortifruti-p2",
                        title: "Banana Prata",
                        in_stock: true,
                        in_store_now: true,
                        price: 5.20,
                        unit_price: 5.20,
                        unit_type: "kg",
                        latest_scraped_date: "2026-12-10",
                        price_age_days: 2,
                        is_30d_low: false,
                        is_cheapest_offer: true,
                    }},
                ],
            }},
            {{
                product_id: 3,
                name: "Café Pilão 500g",
                target_query: "cafe",
                category: "Padaria & Matinais",
                best_unit_price: 35.0,
                best_unit_type: "kg",
                product_is_30d_low: false,
                offers: [],
            }},
        ],
    }};
    s.cart.quantities = {{ 1: 1, 3: 1 }};
    s.cart.simulation = {{
        recommend_split: true,
        full_cart_only_via_split: false,
        savings_vs_best_single: 3.50,
        savings_pct: 12.5,
        extra_detour_km: 1.8,
        extra_detour_minutes: 4,
        best_single_store: {{
            store_slug: "carrefour",
            store_name: "Carrefour",
            source_type: "vtex",
            pickup_branch_name: "Pampulha",
            branch_neighborhood: "São Luiz",
            distance_km: 1.4,
            drive_minutes: 3,
            round_trip_km: 2.8,
            round_trip_minutes: 6,
            directions_url: "https://www.google.com/maps/dir/?api=1&origin=-19.8659,-43.9721&destination=-19.855,-43.965&travelmode=driving",
            available_count: 2,
            missing_count: 0,
            complete_coverage: true,
            total_price: 28.00,
            missing_items: [],
        }},
        single_store_options: [
            {{
                store_slug: "carrefour",
                store_name: "Carrefour",
                source_type: "vtex",
                distance_km: 1.4,
                drive_minutes: 3,
                available_count: 2,
                missing_count: 0,
                total_price: 28.00,
            }},
            {{
                store_slug: "hortifruti-bairro",
                store_name: "Hortifrúti do Bairro",
                source_type: "manual",
                distance_km: 0.9,
                drive_minutes: 2,
                available_count: 1,
                missing_count: 1,
                total_price: 6.90,
            }},
        ],
        optimal_split: {{
            store_count: 2,
            covered_count: 2,
            total_price: 24.50,
            total_route_km: 4.6,
            total_drive_minutes: 10,
            extra_detour_km: 1.8,
            extra_detour_minutes: 4,
            unavailable_items: [],
            store_groups: [
                {{
                    store_slug: "carrefour",
                    store_name: "Carrefour",
                    source_type: "vtex",
                    pickup_branch_name: "Pampulha",
                    branch_neighborhood: "São Luiz",
                    distance_km: 1.4,
                    drive_minutes: 3,
                    directions_url: "https://www.google.com/maps/dir/?api=1&origin=-19.8659,-43.9721&destination=-19.855,-43.965&travelmode=driving",
                    store_subtotal: 17.60,
                    items: [
                        {{ product_id: 3, product_name: "Café Pilão 500g", quantity: 1, unit_price_paid: 17.60, line_subtotal: 17.60, wholesale_applied: false }},
                    ],
                }},
                {{
                    store_slug: "hortifruti-bairro",
                    store_name: "Hortifrúti do Bairro",
                    source_type: "manual",
                    pickup_branch_name: "Unidade Liberdade",
                    branch_neighborhood: "Liberdade",
                    distance_km: 0.9,
                    drive_minutes: 2,
                    directions_url: "https://www.google.com/maps/dir/?api=1&origin=-19.8659,-43.9721&destination=-19.86,-43.97&travelmode=driving",
                    store_subtotal: 6.90,
                    items: [
                        {{ product_id: 1, product_name: "Tomate Italiano 1kg", quantity: 1, unit_price_paid: 6.90, line_subtotal: 6.90, wholesale_applied: false }},
                    ],
                }},
            ],
        }},
    }};
}});

renderSessionBadges();
renderCompareTable();
renderCart();

// Verify renderStorePills() renders VTEX / default stores and omits source_type === "manual"
setState((s) => {{
    s.stores = [
        {{ slug: "carrefour", name: "Carrefour", source_type: "vtex" }},
        {{ slug: "supernosso", name: "Supernosso" }},
        {{ slug: "hortifruti-bairro", name: "Hortifrúti do Bairro", source_type: "manual" }},
    ];
}});
renderStorePills();

console.log(JSON.stringify({{
    travelMeta: formatTravelMeta({{ distance_km: 3.2, drive_minutes: 7 }}),
    travelMissing: formatTravelMeta({{ distance_km: null, drive_minutes: 7 }}),
    shortOrigin: formatHomeOriginLabel("R. Barão de Nepomuceno, 38, Belo Horizonte - MG"),
    badgesHtml: doc.getElementById("session-badges").innerHTML,
    pillsHtml: doc.getElementById("search-store-pills").innerHTML,
    theadHtml: doc.getElementById("compare-thead").innerHTML,
    tbodyHtml: doc.getElementById("compare-tbody").innerHTML,
    cartHtml: doc.getElementById("cart-results").innerHTML,
}}));
"""
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(proc.stdout)

    assert out["travelMeta"] == "3.2 km · ~7 min"
    assert out["travelMissing"] == ""
    assert out["shortOrigin"] == "R. Barão de Nepomuceno, 38"

    pills_html = out["pillsHtml"]
    assert 'data-store-slug="carrefour"' in pills_html
    assert 'data-store-slug="supernosso"' in pills_html
    assert 'data-store-slug="hortifruti-bairro"' not in pills_html
    assert "Hortifrúti do Bairro" not in pills_html

    badges_html = out["badgesHtml"]
    assert "scout-badge-manual" in badges_html
    assert "1.4 km · ~3 min" in badges_html
    assert "0.9 km · ~2 min" in badges_html
    assert "Directions" in badges_html
    assert "https://www.google.com/maps/dir/?api=1" in badges_html

    thead_html = out["theadHtml"]
    assert "Hortifrúti do Bairro" in thead_html
    assert "scout-badge-manual" in thead_html

    tbody_html = out["tbodyHtml"]
    assert "scout-badge-stale" in tbody_html
    assert "Stale (15d)" in tbody_html
    assert "Updated 2d ago" in tbody_html
    assert "Not logged" in tbody_html
    assert "+ Log Price" in tbody_html
    assert 'data-manual-price-trigger="true"' in tbody_html
    assert ">Edit<" in tbody_html

    cart_html = out["cartHtml"]
    assert "+4 min detour (+1.8 km)" in cart_html
    assert "Round-trip: 2.8 km · ~6 min" in cart_html
    assert "Loop: 4.6 km · ~10 min" in cart_html
    assert "Directions" in cart_html
    assert "0.9 km · ~2 min" in cart_html
    assert "scout-badge-manual" in cart_html


def test_frontend_s1c6_modals_settings_manual_store_and_price() -> None:
    """Verify Home Settings, Add Local Market, Log/Edit Manual Price modals, Escape close, and CEP isolation."""
    node_bin = shutil.which("node")
    assert node_bin is not None, "node is required for JS syntax and DOM-mock verification"

    script = f"""
{_DOM_MOCK_PRELUDE}
import {{ getState }} from {(FRONTEND_DIR / "js" / "state.js").as_uri()!r};
import {{ bootstrap }} from {(FRONTEND_DIR / "js" / "dashboard.js").as_uri()!r};
import {{ setSelectValue }} from {(FRONTEND_DIR / "js" / "ui-select.js").as_uri()!r};

const {{ doc }} = createDomEnv();
globalThis.document = doc;

for (const id of [
    "status-banner",
    "home-settings-btn",
    "home-origin-label",
    "cep-form",
    "session-badges",
    "add-manual-store-btn",
    "open-manual-price-btn",
    "search-subtitle",
    "search-store-pills",
    "search-results",
    "search-meta",
    "search-errors",
    "compare-thead",
    "compare-tbody",
    "compare-empty",
    "compare-subtitle",
    "cart-items-list",
    "cart-empty",
    "cart-results",
    "home-settings-modal",
    "home-settings-form",
    "home-settings-cancel-btn",
    "manual-store-modal",
    "manual-store-form",
    "manual-store-cancel-btn",
    "manual-price-modal",
    "manual-price-form",
    "manual-price-store-container",
    "manual-price-product-container",
    "manual-price-product-name-wrap",
    "manual-price-category-container",
    "manual-price-unit-type-container",
    "manual-price-cancel-btn",
]) {{
    const el = doc.createElement("div", {{ id }});
    if (id.endsWith("-modal")) el.classList.add("hidden");
}}

for (const [id, val] of [
    ["cep-input", "31270110"],
    ["home-address-input", ""],
    ["home-cep-input", ""],
    ["home-lat-input", ""],
    ["home-lng-input", ""],
    ["manual-store-name", ""],
    ["manual-store-branch", ""],
    ["manual-store-address", ""],
    ["manual-store-neighborhood", ""],
    ["manual-store-cep", "31270110"],
    ["manual-store-lat", ""],
    ["manual-store-lng", ""],
    ["manual-price-product-name", ""],
    ["manual-price-title", ""],
    ["manual-price-value", ""],
    ["manual-price-wholesale-value", ""],
    ["manual-price-wholesale-qty", ""],
    ["manual-price-date", ""],
]) {{
    doc.createElement("input", {{ id, value: val }});
}}

const fetchCalls = [];
let storesState = [
    {{ id: 1, slug: "carrefour", name: "Carrefour", source_type: "vtex" }},
    {{ id: 2, slug: "sacolao-abc", name: "Sacolão ABC", source_type: "manual" }},
];
let settingsState = {{
    id: 1,
    home_address: "R. Barão de Nepomuceno, 38, Belo Horizonte - MG",
    cep: "31270110",
    home_lat: -19.8659,
    home_lng: -43.9721,
    updated_at: "2026-12-12T12:00:00",
}};
let compareProductsState = [
    {{
        product_id: 10,
        name: "Tomate Italiano 1kg",
        target_query: "tomate",
        category: "Hortifrúti",
        unit_type: "kg",
        best_unit_price: 7.50,
        best_unit_type: "kg",
        product_is_30d_low: false,
        offers: [
            {{
                sku_link_id: 101,
                store_slug: "sacolao-abc",
                store_name: "Sacolão ABC",
                source_type: "manual",
                sku_id: "manual-sacolao-p10",
                title: "Tomate Italiano",
                in_stock: true,
                in_store_now: true,
                price: 7.50,
                unit_price: 7.50,
                unit_type: "kg",
                latest_scraped_date: "2026-12-12",
                price_age_days: 0,
                is_30d_low: false,
                is_cheapest_offer: true,
            }},
        ],
    }},
    {{
        product_id: 11,
        name: "Banana Prata 1kg",
        target_query: "banana",
        category: "Hortifrúti",
        unit_type: "kg",
        best_unit_price: 5.50,
        best_unit_type: "kg",
        product_is_30d_low: false,
        offers: [
            {{
                sku_link_id: 111,
                store_slug: "sacolao-abc",
                store_name: "Sacolão ABC",
                source_type: "manual",
                sku_id: "manual-sacolao-p11",
                title: "Banana Prata",
                in_stock: true,
                in_store_now: true,
                price: 5.50,
                unit_price: 5.50,
                unit_type: "kg",
                latest_scraped_date: "2026-11-20",
                price_age_days: 22,
                is_30d_low: false,
                is_cheapest_offer: true,
            }},
        ],
    }},
];

globalThis.fetch = async (url, options = {{}}) => {{
    const method = (options.method || "GET").toUpperCase();
    const body = options.body ? JSON.parse(options.body) : null;
    fetchCalls.push({{ url, method, body }});

    const okJson = (data, status = 200) => ({{
        ok: true,
        status,
        headers: {{ get: () => "application/json" }},
        json: async () => data,
    }});

    if (url === "/api/health") {{
        return okJson({{ status: "ok", db_path: "/tmp/test.db", stores: storesState }});
    }}
    if (url === "/api/settings" && method === "GET") {{
        return okJson(settingsState);
    }}
    if (url === "/api/settings" && method === "PUT") {{
        settingsState = {{ ...settingsState, ...body }};
        return okJson(settingsState);
    }}
    if (url === "/api/stores/sessions" && method === "GET") {{
        return okJson(storesState.map((st) => ({{
            store_slug: st.slug,
            store_name: st.name,
            source_type: st.source_type,
            cep: settingsState.cep,
            pickup_branch_name: st.name,
            distance_km: 1.2,
            drive_minutes: 3,
            directions_url: "https://www.google.com/maps/dir/?api=1&origin=-19.86,-43.97&destination=-19.85,-43.96&travelmode=driving",
        }})));
    }}
    if (url.startsWith("/api/stores/sessions/") && method === "PUT") {{
        return okJson({{ store_slug: url.split("/").pop(), cep: body.cep, source_type: "vtex" }});
    }}
    if (url === "/api/stores/manual" && method === "POST") {{
        const createdStore = {{ id: 3, slug: "hortifruti-pampulha", name: body.name, source_type: "manual" }};
        storesState = [...storesState, createdStore];
        return okJson({{ store_slug: createdStore.slug, store_name: createdStore.name, source_type: "manual", cep: body.cep, distance_km: 0.7, drive_minutes: 2 }}, 201);
    }}
    if (url === "/api/watchlist/manual-price" && method === "POST") {{
        return okJson({{ id: 10, name: body.product_name || "Tomate Italiano 1kg", target_query: "tomate", sku_links: [] }}, 201);
    }}
    if (url.startsWith("/api/watchlist/compare")) {{
        return okJson({{ as_of_date: "2026-12-12", window_days: 30, stores: storesState, products: compareProductsState }});
    }}
    if (url === "/api/grocery-list") {{
        return okJson([]);
    }}
    return okJson({{}});
}};

await bootstrap();
const initialOriginLabel = doc.getElementById("home-origin-label").textContent;

// 1. Home Origin Settings modal open & PUT /api/settings
await doc.getElementById("home-settings-btn").dispatchEvent({{ type: "click", bubbles: true }});
const homeModalOpen = !doc.getElementById("home-settings-modal").classList.contains("hidden");
doc.getElementById("home-address-input").value = "Av. Fleming, 500, Ouro Preto, BH";
doc.getElementById("home-cep-input").value = "31310-490";
doc.getElementById("home-lat-input").value = "-19.869";
doc.getElementById("home-lng-input").value = "-43.988";
await doc.getElementById("home-settings-form").dispatchEvent({{ type: "submit", bubbles: true }});
const homeModalClosedAfterSave = doc.getElementById("home-settings-modal").classList.contains("hidden");
const updatedOriginLabel = doc.getElementById("home-origin-label").textContent;

// 2. Add Local Market modal open & POST /api/stores/manual
await doc.getElementById("add-manual-store-btn").dispatchEvent({{ type: "click", bubbles: true }});
const storeModalOpen = !doc.getElementById("manual-store-modal").classList.contains("hidden");
doc.getElementById("manual-store-name").value = "Hortifrúti Pampulha";
doc.getElementById("manual-store-branch").value = "Unidade Liberdade";
doc.getElementById("manual-store-address").value = "Rua Boaventura, 120";
doc.getElementById("manual-store-neighborhood").value = "Liberdade";
doc.getElementById("manual-store-cep").value = "31270110";
doc.getElementById("manual-store-lat").value = "-19.862";
doc.getElementById("manual-store-lng").value = "-43.971";
await doc.getElementById("manual-store-form").dispatchEvent({{ type: "submit", bubbles: true }});
const storeModalClosedAfterSave = doc.getElementById("manual-store-modal").classList.contains("hidden");

// 3. Inline Edit trigger -> same-day offer sends replace_today: true
const editBtn = doc.getElementById("compare-tbody").querySelector('button[data-manual-price-trigger="true"]');
await editBtn.dispatchEvent({{ type: "click", bubbles: true, target: editBtn }});
const priceModalOpen = !doc.getElementById("manual-price-modal").classList.contains("hidden");
const nameWrapHiddenOnEdit = doc.getElementById("manual-price-product-name-wrap").classList.contains("hidden");
doc.getElementById("manual-price-value").value = "8.20";
await doc.getElementById("manual-price-form").dispatchEvent({{ type: "submit", bubbles: true }});
const priceModalClosedAfterEdit = doc.getElementById("manual-price-modal").classList.contains("hidden");

// 4. Open "+ Log Manual Price" for brand new product using ui-select.js controls & Escape dismissal check
await doc.getElementById("open-manual-price-btn").dispatchEvent({{ type: "click", bubbles: true }});
const nameWrapVisibleOnNew = !doc.getElementById("manual-price-product-name-wrap").classList.contains("hidden");
setSelectValue(doc.getElementById("manual-price-store-select"), "hortifruti-pampulha");
setSelectValue(doc.getElementById("manual-price-category-select"), "Hortifrúti");
setSelectValue(doc.getElementById("manual-price-unit-type-select"), "kg");
doc.getElementById("manual-price-product-name").value = "Abacate Margarida 1kg";
doc.getElementById("manual-price-title").value = "Abacate Margarida";
doc.getElementById("manual-price-value").value = "9.90";
doc.getElementById("manual-price-wholesale-value").value = "8.50";
doc.getElementById("manual-price-wholesale-qty").value = "3";
await doc.getElementById("manual-price-form").dispatchEvent({{ type: "submit", bubbles: true }});

// 5. Switching product or store after clicking Edit must NOT leak previous sku_id / latestScrapedDate
const editProd10Btn = doc.getElementById("compare-tbody").querySelector('button[data-manual-price-trigger="true"]');
await editProd10Btn.dispatchEvent({{ type: "click", bubbles: true, target: editProd10Btn }});
setSelectValue(doc.getElementById("manual-price-product-select"), "11");
doc.getElementById("manual-price-value").value = "5.80";
await doc.getElementById("manual-price-form").dispatchEvent({{ type: "submit", bubbles: true }});

const editProd10AgainBtn = doc.getElementById("compare-tbody").querySelector('button[data-manual-price-trigger="true"]');
await editProd10AgainBtn.dispatchEvent({{ type: "click", bubbles: true, target: editProd10AgainBtn }});
setSelectValue(doc.getElementById("manual-price-store-select"), "hortifruti-pampulha");
doc.getElementById("manual-price-value").value = "7.90";
await doc.getElementById("manual-price-form").dispatchEvent({{ type: "submit", bubbles: true }});

// Cancel closes #manual-price-modal and clears context cleanly
await editProd10AgainBtn.dispatchEvent({{ type: "click", bubbles: true, target: editProd10AgainBtn }});
await doc.getElementById("manual-price-cancel-btn").dispatchEvent({{ type: "click", bubbles: true }});
const priceModalClosedAfterCancel = doc.getElementById("manual-price-modal").classList.contains("hidden");

// Escape closes an open modal
await doc.getElementById("home-settings-btn").dispatchEvent({{ type: "click", bubbles: true }});
const openBeforeEsc = !doc.getElementById("home-settings-modal").classList.contains("hidden");
await doc.dispatchEvent({{ type: "keydown", key: "Escape" }});
const closedAfterEsc = doc.getElementById("home-settings-modal").classList.contains("hidden");

// CEP form submit only calls PUT /api/stores/sessions for non-manual stores
doc.getElementById("cep-input").value = "30140071";
await doc.getElementById("cep-form").dispatchEvent({{ type: "submit", bubbles: true }});

console.log(JSON.stringify({{
    initialOriginLabel,
    homeModalOpen,
    homeModalClosedAfterSave,
    updatedOriginLabel,
    storeModalOpen,
    storeModalClosedAfterSave,
    priceModalOpen,
    nameWrapHiddenOnEdit,
    priceModalClosedAfterEdit,
    nameWrapVisibleOnNew,
    priceModalClosedAfterCancel,
    openBeforeEsc,
    closedAfterEsc,
    putSettingsCall: fetchCalls.find((c) => c.url === "/api/settings" && c.method === "PUT"),
    postManualStoreCall: fetchCalls.find((c) => c.url === "/api/stores/manual" && c.method === "POST"),
    manualPriceCalls: fetchCalls.filter((c) => c.url === "/api/watchlist/manual-price"),
    cepSessionPutUrls: fetchCalls.filter((c) => c.url.startsWith("/api/stores/sessions/") && c.method === "PUT").map((c) => c.url),
}}));
"""
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(proc.stdout)

    assert out["initialOriginLabel"] == "R. Barão de Nepomuceno, 38"
    assert out["homeModalOpen"] is True
    assert out["homeModalClosedAfterSave"] is True
    assert out["updatedOriginLabel"] == "Av. Fleming, 500"
    assert out["storeModalOpen"] is True
    assert out["storeModalClosedAfterSave"] is True
    assert out["priceModalOpen"] is True
    assert out["nameWrapHiddenOnEdit"] is True
    assert out["priceModalClosedAfterEdit"] is True
    assert out["nameWrapVisibleOnNew"] is True
    assert out["priceModalClosedAfterCancel"] is True
    assert out["openBeforeEsc"] is True
    assert out["closedAfterEsc"] is True

    assert out["putSettingsCall"]["body"] == {
        "home_address": "Av. Fleming, 500, Ouro Preto, BH",
        "cep": "31310490",
        "home_lat": -19.869,
        "home_lng": -43.988,
    }
    assert out["postManualStoreCall"]["body"] == {
        "name": "Hortifrúti Pampulha",
        "branch_name": "Unidade Liberdade",
        "branch_address": "Rua Boaventura, 120",
        "branch_neighborhood": "Liberdade",
        "cep": "31270110",
        "latitude": -19.862,
        "longitude": -43.971,
    }
    edit_call, new_call, switch_prod_call, switch_store_call = out["manualPriceCalls"]
    assert edit_call["body"]["store_slug"] == "sacolao-abc"
    assert edit_call["body"]["product_id"] == 10
    assert edit_call["body"]["sku_id"] == "manual-sacolao-p10"
    assert edit_call["body"]["price"] == 8.20
    assert edit_call["body"]["replace_today"] is True

    assert new_call["body"]["store_slug"] == "hortifruti-pampulha"
    assert new_call["body"]["product_id"] is None
    assert new_call["body"]["product_name"] == "Abacate Margarida 1kg"
    assert new_call["body"]["category"] == "Hortifrúti"
    assert new_call["body"]["unit_type"] == "kg"
    assert new_call["body"]["price"] == 9.90
    assert new_call["body"]["wholesale_price"] == 8.50
    assert new_call["body"]["wholesale_min_qty"] == 3
    assert new_call["body"]["replace_today"] is False

    assert switch_prod_call["body"]["store_slug"] == "sacolao-abc"
    assert switch_prod_call["body"]["product_id"] == 11
    assert switch_prod_call["body"]["sku_id"] == "manual-sacolao-p11"
    assert switch_prod_call["body"]["price"] == 5.80
    assert switch_prod_call["body"]["replace_today"] is False

    assert switch_store_call["body"]["store_slug"] == "hortifruti-pampulha"
    assert switch_store_call["body"]["product_id"] == 10
    assert switch_store_call["body"]["sku_id"] is None
    assert switch_store_call["body"]["price"] == 7.90
    assert switch_store_call["body"]["replace_today"] is False

    assert out["cepSessionPutUrls"] == ["/api/stores/sessions/carrefour"]


def test_frontend_s1c7_s1c8_hygiene_and_controls() -> None:
    """Verify S1C-7/S1C-8 CSS classes, HTML controls/modals, and API client wrappers."""
    index_html = (FRONTEND_DIR / "index.html").read_text()
    styles_css = (FRONTEND_DIR / "styles.css").read_text()
    api_js = (FRONTEND_DIR / "js" / "api.js").read_text()

    for selector in (
        ".scout-badge-unit-value",
        ".scout-badge-pack-variance",
        ".scout-badge-min-order",
        ".scout-checklist-item",
    ):
        assert selector in styles_css

    for element_id in (
        "home-transport-cost-input",
        "cart-fulfillment-container",
        "cart-include-transport",
        "open-store-rules-btn",
        "cart-export-csv-btn",
        "checklist-section",
        "checklist-heading",
        "checklist-counters",
        "checklist-clear-checks-btn",
        "checklist-groups",
        "checklist-empty",
        "store-rules-modal",
        "store-rules-form",
        "store-rules-store-container",
        "store-rules-min-pickup",
        "store-rules-min-delivery",
        "store-rules-base-delivery",
        "store-rules-free-above",
        "store-rules-cancel-btn",
        "store-rules-save-btn",
    ):
        assert f'id="{element_id}"' in index_html

    for fn_name in ("getStores", "updateStoreRules", "exportCartCsv"):
        assert fn_name in api_js
    assert '"/api/stores"' in api_js
    assert '"/api/cart/export-csv"' in api_js


def test_frontend_s1c7_pack_size_badges_and_checklist() -> None:
    """Verify pack-size/best-unit-value badges and Store -> Aisle checklist grouping & persistence."""
    node_bin = shutil.which("node")
    assert node_bin is not None, "node is required for JS syntax and DOM-mock verification"

    script = f"""
{_DOM_MOCK_PRELUDE}
import {{ getState, setState }} from {(FRONTEND_DIR / "js" / "state.js").as_uri()!r};
import {{ renderCompareTable }} from {(FRONTEND_DIR / "js" / "dashboard.js").as_uri()!r};
import {{
    buildChecklistGroups,
    computeChecklistStats,
    initChecklist,
    renderChecklist,
}} from {(FRONTEND_DIR / "js" / "checklist.js").as_uri()!r};

const {{ doc }} = createDomEnv();
globalThis.document = doc;

const storageMap = new Map();
globalThis.localStorage = {{
    getItem(k) {{ return storageMap.has(k) ? storageMap.get(k) : null; }},
    setItem(k, v) {{ storageMap.set(k, String(v)); }},
    removeItem(k) {{ storageMap.delete(k); }},
}};

const fetchCalls = [];
globalThis.fetch = async (url) => {{
    fetchCalls.push(url);
    return {{ ok: true, status: 200, headers: {{ get: () => "application/json" }}, json: async () => ({{}}) }};
}};

for (const id of [
    "compare-thead",
    "compare-tbody",
    "compare-empty",
    "compare-subtitle",
    "checklist-counters",
    "checklist-clear-checks-btn",
    "checklist-groups",
    "checklist-empty",
]) {{
    doc.createElement("div", {{ id }});
}}

const stores = [
    {{ slug: "carrefour", name: "Carrefour", source_type: "vtex" }},
    {{ slug: "supernosso", name: "Supernosso", source_type: "vtex" }},
    {{ slug: "hortifruti", name: "Hortifrúti", source_type: "manual" }},
];

setState((s) => {{
    s.stores = stores;
    s.compare = {{
        loading: false,
        error: null,
        asOfDate: "2026-12-12",
        windowDays: 30,
        stores,
        products: [
            {{
                product_id: 1,
                name: "Café Torrado e Moído",
                target_query: "cafe",
                category: "Padaria & Matinais",
                unit_type: "kg",
                best_unit_price: 24.00,
                best_unit_type: "kg",
                product_is_30d_low: true,
                has_pack_size_variance: true,
                best_unit_value_store_slug: "supernosso",
                offers: [
                    {{
                        sku_link_id: 101,
                        store_slug: "carrefour",
                        store_name: "Carrefour",
                        source_type: "vtex",
                        sku_id: "CF-500G",
                        title: "Café 500g",
                        in_stock: true,
                        in_store_now: true,
                        price: 15.00,
                        unit_price: 30.00,
                        unit_type: "kg",
                        measurement_unit: "g",
                        unit_multiplier: 500,
                        is_30d_low: false,
                        is_cheapest_offer: true,
                        is_best_unit_value: false,
                    }},
                    {{
                        sku_link_id: 102,
                        store_slug: "supernosso",
                        store_name: "Supernosso",
                        source_type: "vtex",
                        sku_id: "SN-1KG",
                        title: "Café 1kg",
                        in_stock: true,
                        in_store_now: true,
                        price: 24.00,
                        unit_price: 24.00,
                        unit_type: "kg",
                        measurement_unit: "kg",
                        unit_multiplier: 1,
                        is_30d_low: true,
                        is_cheapest_offer: false,
                        is_best_unit_value: true,
                    }},
                ],
            }},
            {{
                product_id: 2,
                name: "Arroz Tipo 1 5kg",
                target_query: "arroz",
                category: "Mercearia & Grãos",
                unit_type: "kg",
                best_unit_price: 5.00,
                best_unit_type: "kg",
                product_is_30d_low: false,
                has_pack_size_variance: false,
                best_unit_value_store_slug: "carrefour",
                offers: [
                    {{
                        sku_link_id: 201,
                        store_slug: "carrefour",
                        store_name: "Carrefour",
                        source_type: "vtex",
                        sku_id: "CF-ARROZ",
                        title: "Arroz 5kg",
                        in_stock: true,
                        in_store_now: true,
                        price: 25.00,
                        unit_price: 5.00,
                        unit_type: "kg",
                        is_30d_low: false,
                        is_cheapest_offer: true,
                        is_best_unit_value: true,
                    }},
                ],
            }},
            {{
                product_id: 3,
                name: "Leite Integral 1L",
                target_query: "leite",
                category: "Frios & Laticínios",
                unit_type: "L",
                offers: [],
            }},
            {{
                product_id: 4,
                name: "Suco Natural 1L",
                target_query: "suco",
                category: "Bebidas",
                unit_type: "L",
                offers: [],
            }},
        ],
    }};
    s.cart.simulation = {{
        optimal_split: {{
            store_count: 2,
            covered_count: 4,
            total_price: 62.00,
            store_groups: [
                {{
                    store_slug: "carrefour",
                    store_name: "Carrefour",
                    source_type: "vtex",
                    pickup_branch_name: "Pampulha",
                    branch_neighborhood: "São Luiz",
                    branch_address: "Av. Antônio Carlos, 7596",
                    distance_km: 1.4,
                    drive_minutes: 3,
                    directions_url: "https://www.google.com/maps/dir/?api=1&destination=-19.855,-43.965",
                    store_subtotal: 49.00,
                    items: [
                        {{
                            product_id: 4,
                            sku_link_id: 401,
                            product_name: "Suco Natural 1L",
                            title: "Suco Laranja 1L",
                            category: "Bebidas",
                            quantity: 2,
                            unit_price_paid: 7.00,
                            line_subtotal: 14.00,
                        }},
                        {{
                            product_id: 99,
                            sku_link_id: 991,
                            product_name: "Item Avulso",
                            title: "Pacote 200g",
                            category: null,
                            quantity: 1,
                            unit_price_paid: 10.00,
                            line_subtotal: 10.00,
                        }},
                        {{
                            product_id: 2,
                            sku_link_id: 201,
                            product_name: "Arroz Tipo 1 5kg",
                            title: "Arroz Camil 5kg",
                            category: null,
                            quantity: 1,
                            unit_price_paid: 25.00,
                            line_subtotal: 25.00,
                        }},
                    ],
                }},
                {{
                    store_slug: "hortifruti",
                    store_name: "Hortifrúti",
                    source_type: "manual",
                    pickup_branch_name: "Unidade Liberdade",
                    branch_address: "Rua Boaventura, 120",
                    maps_url: "https://www.google.com/maps/search/?api=1&query=-19.86,-43.97",
                    store_subtotal: 13.00,
                    items: [
                        {{
                            product_id: 3,
                            sku_link_id: 301,
                            product_name: "Leite Integral 1L",
                            title: "Leite Itambé 1L",
                            category: "Frios & Laticínios",
                            quantity: 2,
                            unit_price_paid: 6.50,
                            line_subtotal: 13.00,
                        }},
                    ],
                }},
            ],
        }},
    }};
}});

renderCompareTable();
const tbodyEl = doc.getElementById("compare-tbody");
const row1 = tbodyEl.querySelector('tr[data-product-id="1"]');
const row2 = tbodyEl.querySelector('tr[data-product-id="2"]');
const row1Text = row1.textContent;
const row2Text = row2.textContent;
const row1HasPackVarianceBadge = Boolean(row1.querySelector(".scout-badge-pack-variance"));
const row2HasPackVarianceBadge = Boolean(row2.querySelector(".scout-badge-pack-variance"));
const row1Cells = row1.querySelectorAll("td");
const carrefourCellText = row1Cells[1].textContent;
const supernossoCellText = row1Cells[2].textContent;
const carrefourHasUnitValueBadge = Boolean(row1Cells[1].querySelector(".scout-badge-unit-value"));
const supernossoHasUnitValueBadge = Boolean(row1Cells[2].querySelector(".scout-badge-unit-value"));

initChecklist();
const groupsEl = doc.getElementById("checklist-groups");
const countersEl = doc.getElementById("checklist-counters");
const storeEls = groupsEl.querySelectorAll("[data-checklist-store]");
const carrefourAisles = storeEls[0]
    .querySelectorAll("[data-checklist-aisle]")
    .map((el) => el.getAttribute("data-checklist-aisle"));
const initialCounters = countersEl.textContent;
const initialHtml = groupsEl.innerHTML;

// Tap Arroz (25.00) -> toggles without calling fetch
const arrozBtn = groupsEl.querySelector('button[data-checklist-key="carrefour:201"]');
await arrozBtn.dispatchEvent({{ type: "click", bubbles: true, target: arrozBtn }});
const countersAfterTap = countersEl.textContent;
const checkedAttrAfterTap = groupsEl
    .querySelector('button[data-checklist-key="carrefour:201"]')
    .getAttribute("data-checked");
const persistedRaw = storageMap.get("bh_scout_checklist_v1");

// Simulate page reload: wipe in-memory checkedKeys and re-run initChecklist()
setState((s) => {{
    s.checklist.checkedKeys = {{}};
}});
initChecklist();
const checkedAttrAfterReload = groupsEl
    .querySelector('button[data-checklist-key="carrefour:201"]')
    .getAttribute("data-checked");
const countersAfterReload = countersEl.textContent;

// Reset checks button clears all
await doc.getElementById("checklist-clear-checks-btn").dispatchEvent({{ type: "click", bubbles: true }});
const countersAfterReset = countersEl.textContent;
const checkedAttrAfterReset = groupsEl
    .querySelector('button[data-checklist-key="carrefour:201"]')
    .getAttribute("data-checked");

console.log(JSON.stringify({{
    row1Text,
    row2Text,
    row1HasPackVarianceBadge,
    row2HasPackVarianceBadge,
    carrefourCellText,
    supernossoCellText,
    carrefourHasUnitValueBadge,
    supernossoHasUnitValueBadge,
    storeCount: storeEls.length,
    carrefourAisles,
    initialCounters,
    initialHtml,
    countersAfterTap,
    checkedAttrAfterTap,
    persistedRaw,
    checkedAttrAfterReload,
    countersAfterReload,
    countersAfterReset,
    checkedAttrAfterReset,
    fetchCount: fetchCalls.length,
}}));
"""
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(proc.stdout)

    assert "Different Pack Size" in out["row1Text"]
    assert out["row1HasPackVarianceBadge"] is True
    assert "Different Pack Size" not in out["row2Text"]
    assert out["row2HasPackVarianceBadge"] is False

    assert "Best Unit Value" not in out["carrefourCellText"]
    assert out["carrefourHasUnitValueBadge"] is False
    assert "Best Unit Value" in out["supernossoCellText"]
    assert out["supernossoHasUnitValueBadge"] is True

    assert out["storeCount"] == 2
    assert out["carrefourAisles"] == ["Mercearia & Grãos", "Bebidas", "Uncategorized"]
    assert "Av. Antônio Carlos, 7596" in out["initialHtml"]
    assert "Directions" in out["initialHtml"]
    assert "https://www.google.com/maps/dir/?api=1&amp;destination=-19.855,-43.965" in out["initialHtml"]
    assert "Rua Boaventura, 120" in out["initialHtml"]
    assert "scout-badge-manual" in out["initialHtml"]

    assert "Checked: 0/4" in out["initialCounters"]
    assert "Remaining: 4" in out["initialCounters"]
    assert "Checked: 1/4" in out["countersAfterTap"]
    assert "25,00" in out["countersAfterTap"]
    assert "Remaining: 3" in out["countersAfterTap"]
    assert "37,00" in out["countersAfterTap"]
    assert out["checkedAttrAfterTap"] == "true"
    assert json.loads(out["persistedRaw"]) == {"carrefour:201": True}

    assert out["checkedAttrAfterReload"] == "true"
    assert out["countersAfterReload"] == out["countersAfterTap"]
    assert "Checked: 0/4" in out["countersAfterReset"]
    assert out["checkedAttrAfterReset"] == "false"
    assert out["fetchCount"] == 0


def test_frontend_s1c8_fulfillment_rules_modal_settings_and_csv_export() -> None:
    """Verify Pickup/Delivery ui-select, transport toggle, min-order badges, Store Rules modal, and CSV export."""
    node_bin = shutil.which("node")
    assert node_bin is not None, "node is required for JS syntax and DOM-mock verification"

    script = f"""
{_DOM_MOCK_PRELUDE}
import {{ getState, setState }} from {(FRONTEND_DIR / "js" / "state.js").as_uri()!r};
import {{ bootstrap }} from {(FRONTEND_DIR / "js" / "dashboard.js").as_uri()!r};
import {{ addAllWatchlistToCart, runCartSimulation }} from {(FRONTEND_DIR / "js" / "cart.js").as_uri()!r};
import {{ setSelectValue }} from {(FRONTEND_DIR / "js" / "ui-select.js").as_uri()!r};

const {{ doc }} = createDomEnv();
globalThis.document = doc;

const clickedDownloads = [];
const origCreateElement = doc.createElement.bind(doc);
doc.createElement = (tag, attrs = {{}}) => {{
    const el = origCreateElement(tag, attrs);
    if (String(tag).toLowerCase() === "a") {{
        el.click = () => clickedDownloads.push({{ href: el.href, download: el.download }});
        el.remove = () => {{}};
    }}
    return el;
}};

const createdObjectUrls = [];
const revokedObjectUrls = [];
globalThis.URL = {{
    createObjectURL(blob) {{
        const url = `blob:mock-${{createdObjectUrls.length + 1}}`;
        createdObjectUrls.push({{ url, size: blob?.size || 0 }});
        return url;
    }},
    revokeObjectURL(url) {{
        revokedObjectUrls.push(url);
    }},
}};

for (const id of [
    "status-banner",
    "home-settings-btn",
    "home-origin-label",
    "cep-form",
    "session-badges",
    "add-manual-store-btn",
    "open-manual-price-btn",
    "search-subtitle",
    "search-store-pills",
    "search-results",
    "search-meta",
    "search-errors",
    "compare-thead",
    "compare-tbody",
    "compare-empty",
    "compare-subtitle",
    "cart-fulfillment-container",
    "open-store-rules-btn",
    "cart-export-csv-btn",
    "cart-items-list",
    "cart-empty",
    "cart-results",
    "cart-clear-btn",
    "checklist-counters",
    "checklist-clear-checks-btn",
    "checklist-groups",
    "checklist-empty",
    "home-settings-modal",
    "home-settings-form",
    "home-settings-cancel-btn",
    "store-rules-modal",
    "store-rules-form",
    "store-rules-store-container",
    "store-rules-cancel-btn",
]) {{
    const el = doc.createElement("div", {{ id }});
    if (id.endsWith("-modal")) el.classList.add("hidden");
}}

const includeTransportEl = doc.createElement("input", {{ id: "cart-include-transport", type: "checkbox" }});
includeTransportEl.checked = true;
doc.createElement("input", {{ id: "cart-in-store-only", type: "checkbox" }});
const useWholesaleEl = doc.createElement("input", {{ id: "cart-use-wholesale", type: "checkbox" }});
useWholesaleEl.checked = true;

for (const [id, val] of [
    ["cep-input", "31270110"],
    ["home-address-input", ""],
    ["home-cep-input", ""],
    ["home-lat-input", ""],
    ["home-lng-input", ""],
    ["home-transport-cost-input", "1.20"],
    ["store-rules-min-pickup", "0.00"],
    ["store-rules-min-delivery", "0.00"],
    ["store-rules-base-delivery", ""],
    ["store-rules-free-above", ""],
]) {{
    doc.createElement("input", {{ id, value: val }});
}}

let storesState = [
    {{
        id: 1,
        slug: "carrefour",
        name: "Carrefour",
        source_type: "vtex",
        min_order_pickup: 0.0,
        min_order_delivery: 0.0,
        base_delivery_fee: 9.90,
        free_delivery_above: 150.0,
    }},
    {{
        id: 2,
        slug: "atacadao",
        name: "Atacadão",
        source_type: "vtex",
        min_order_pickup: 0.0,
        min_order_delivery: 250.0,
        base_delivery_fee: 14.90,
        free_delivery_above: null,
    }},
];
let settingsState = {{
    id: 1,
    home_address: "R. Barão de Nepomuceno, 38, Belo Horizonte - MG",
    cep: "31270110",
    home_lat: -19.8659,
    home_lng: -43.9721,
    transport_cost_per_km: 1.20,
}};
const compareProductsState = [
    {{
        product_id: 1,
        name: "Arroz Camil 5kg",
        target_query: "arroz",
        category: "Mercearia & Grãos",
        unit_type: "kg",
        best_unit_price: 5.00,
        best_unit_type: "kg",
        offers: [
            {{
                sku_link_id: 11,
                store_slug: "atacadao",
                store_name: "Atacadão",
                source_type: "vtex",
                sku_id: "AT-1",
                title: "Arroz 5kg",
                in_stock: true,
                in_store_now: true,
                price: 35.00,
                unit_price: 7.00,
                unit_type: "kg",
                is_cheapest_offer: true,
            }},
        ],
    }},
];

const fetchCalls = [];
globalThis.fetch = async (url, options = {{}}) => {{
    const method = (options.method || "GET").toUpperCase();
    const body = options.body ? JSON.parse(options.body) : null;
    fetchCalls.push({{ url, method, body }});

    const okJson = (data, status = 200) => ({{
        ok: true,
        status,
        headers: {{ get: () => "application/json" }},
        json: async () => data,
    }});

    if (url === "/api/health") return okJson({{ status: "ok", stores: storesState }});
    if (url === "/api/stores") return okJson(storesState);
    if (url === "/api/settings" && method === "GET") return okJson(settingsState);
    if (url === "/api/settings" && method === "PUT") {{
        settingsState = {{ ...settingsState, ...body }};
        return okJson(settingsState);
    }}
    if (url === "/api/stores/sessions") {{
        return okJson(storesState.map((st) => ({{
            ...st,
            store_slug: st.slug,
            store_name: st.name,
            cep: settingsState.cep,
            pickup_branch_name: st.name,
        }})));
    }}
    if (url.startsWith("/api/stores/") && url.endsWith("/rules") && method === "PATCH") {{
        const slug = url.split("/")[3];
        storesState = storesState.map((st) => (st.slug === slug ? {{ ...st, ...body }} : st));
        return okJson(storesState.find((st) => st.slug === slug));
    }}
    if (url.startsWith("/api/watchlist/compare")) {{
        return okJson({{ as_of_date: "2026-12-12", window_days: 30, stores: storesState, products: compareProductsState }});
    }}
    if (url === "/api/grocery-list") return okJson([]);
    if (url === "/api/cart/simulate") {{
        const mode = body.fulfillment_mode || "pickup";
        const atac = storesState.find((s) => s.slug === "atacadao");
        const minReq = mode === "delivery" ? atac.min_order_delivery : atac.min_order_pickup;
        const subtotal = 70.00;
        const below = minReq > 0 && subtotal < minReq;
        const shortfall = below ? Math.round((minReq - subtotal) * 100) / 100 : 0;
        const fee = mode === "delivery" ? Number(atac.base_delivery_fee || 0) : (body.include_transport_cost ? 4.80 : 0);
        return okJson({{
            fulfillment_mode: mode,
            include_transport_cost: Boolean(body.include_transport_cost),
            transport_cost_per_km: settingsState.transport_cost_per_km,
            recommend_split: true,
            full_cart_only_via_split: false,
            savings_vs_best_single: 3.00,
            savings_pct: 4.0,
            extra_detour_km: mode === "pickup" ? 1.8 : 0,
            extra_detour_minutes: mode === "pickup" ? 4 : 0,
            extra_detour_cost: mode === "pickup" && body.include_transport_cost ? 2.16 : 0,
            best_single_store: {{
                store_slug: "atacadao",
                store_name: "Atacadão",
                available_count: 1,
                missing_count: 0,
                complete_coverage: true,
                total_price: subtotal,
                items_subtotal: subtotal,
                transport_fee: mode === "pickup" ? fee : 0,
                delivery_fee: mode === "delivery" ? fee : 0,
                fee_total: fee,
                landed_total: subtotal + fee,
                min_order_required: minReq,
                below_min_order: below,
                min_order_shortfall: shortfall,
                missing_items: [],
            }},
            single_store_options: [
                {{
                    store_slug: "atacadao",
                    store_name: "Atacadão",
                    available_count: 1,
                    missing_count: 0,
                    total_price: subtotal,
                    items_subtotal: subtotal,
                    fee_total: fee,
                    landed_total: subtotal + fee,
                    min_order_required: minReq,
                    below_min_order: below,
                    min_order_shortfall: shortfall,
                }},
            ],
            optimal_split: {{
                store_count: 2,
                covered_count: 1,
                total_price: subtotal,
                items_subtotal: subtotal,
                transport_fee: mode === "pickup" ? fee : 0,
                delivery_fee: mode === "delivery" ? fee : 0,
                fee_total: fee,
                landed_total: subtotal + fee,
                extra_detour_km: mode === "pickup" ? 1.8 : 0,
                extra_detour_minutes: mode === "pickup" ? 4 : 0,
                extra_detour_cost: mode === "pickup" && body.include_transport_cost ? 2.16 : 0,
                below_min_order: below,
                min_order_shortfall: shortfall,
                unavailable_items: [],
                store_groups: [
                    {{
                        store_slug: "atacadao",
                        store_name: "Atacadão",
                        pickup_branch_name: "Atacadão Pampulha",
                        branch_address: "Av. Portugal, 4000",
                        store_subtotal: subtotal,
                        transport_fee: mode === "pickup" ? fee : 0,
                        delivery_fee: mode === "delivery" ? fee : 0,
                        fee_total: fee,
                        landed_total: subtotal + fee,
                        min_order_required: minReq,
                        below_min_order: below,
                        min_order_shortfall: shortfall,
                        items: [
                            {{
                                product_id: 1,
                                sku_link_id: 11,
                                product_name: "Arroz Camil 5kg",
                                title: "Arroz 5kg",
                                category: "Mercearia & Grãos",
                                quantity: 2,
                                unit_price_paid: 35.00,
                                line_subtotal: 70.00,
                            }},
                        ],
                    }},
                ],
            }},
        }});
    }}
    if (url === "/api/cart/export-csv") {{
        return {{
            ok: true,
            status: 200,
            headers: {{
                get(name) {{
                    const k = String(name).toLowerCase();
                    if (k === "content-type") return "text/csv; charset=utf-8";
                    if (k === "content-disposition") return 'attachment; filename="bh-grocery-scout-2026-12-12.csv"';
                    return null;
                }},
            }},
            text: async () => "\\ufeffdate,store,fulfillment_mode\\n2026-12-12,Atacadão,delivery\\n",
        }};
    }}
    return okJson({{}});
}};

await bootstrap();

// 1. Home Origin Settings updates transport_cost_per_km
await doc.getElementById("home-settings-btn").dispatchEvent({{ type: "click", bubbles: true }});
const initialTransportInputVal = doc.getElementById("home-transport-cost-input").value;
doc.getElementById("home-transport-cost-input").value = "1.85";
await doc.getElementById("home-settings-form").dispatchEvent({{ type: "submit", bubbles: true }});

// 2. Simulate cart in Pickup mode (with extra_detour_cost)
addAllWatchlistToCart();
await runCartSimulation();
const pickupCartHtml = doc.getElementById("cart-results").innerHTML;

// Toggle Include Fuel/Transport Cost off -> re-simulates with include_transport_cost=false
includeTransportEl.checked = false;
await includeTransportEl.dispatchEvent({{ type: "change", bubbles: true, target: includeTransportEl }});

// 3. Switch to Home Delivery via ui-select -> disables transport toggle & shows Atacadão R$ 250 shortfall
const fulfillmentSelect = doc.getElementById("cart-fulfillment-select");
setSelectValue(fulfillmentSelect, "delivery");
await new Promise((resolve) => setTimeout(resolve, 15));
const transportDisabledInDelivery = includeTransportEl.disabled;
const deliveryCartHtml = doc.getElementById("cart-results").innerHTML;

// 4. Open Store Rules modal from inline "Rules" button, update Atacadão rules via PATCH /api/stores/atacadao/rules
const inlineRulesBtn = doc.getElementById("cart-results").querySelector('button[data-store-rules-trigger="true"]');
await inlineRulesBtn.dispatchEvent({{ type: "click", bubbles: true, target: inlineRulesBtn }});
const rulesModalOpen = !doc.getElementById("store-rules-modal").classList.contains("hidden");
const loadedAtacMinDelivery = doc.getElementById("store-rules-min-delivery").value;
doc.getElementById("store-rules-min-delivery").value = "200.00";
doc.getElementById("store-rules-base-delivery").value = "12.90";
doc.getElementById("store-rules-free-above").value = "300.00";
await doc.getElementById("store-rules-form").dispatchEvent({{ type: "submit", bubbles: true }});
const rulesModalClosed = doc.getElementById("store-rules-modal").classList.contains("hidden");

// 5. Export CSV download trigger
await doc.getElementById("cart-export-csv-btn").dispatchEvent({{ type: "click", bubbles: true }});

console.log(JSON.stringify({{
    initialTransportInputVal,
    putSettingsCall: fetchCalls.find((c) => c.url === "/api/settings" && c.method === "PUT"),
    pickupCartHtml,
    simulateCalls: fetchCalls.filter((c) => c.url === "/api/cart/simulate").map((c) => c.body),
    transportDisabledInDelivery,
    deliveryCartHtml,
    rulesModalOpen,
    loadedAtacMinDelivery,
    patchRulesCall: fetchCalls.find((c) => c.url === "/api/stores/atacadao/rules" && c.method === "PATCH"),
    rulesModalClosed,
    exportCsvCall: fetchCalls.find((c) => c.url === "/api/cart/export-csv"),
    clickedDownloads,
    createdObjectUrls,
    revokedObjectUrls,
}}));
"""
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(proc.stdout)

    assert out["initialTransportInputVal"] == "1.20"
    assert out["putSettingsCall"]["body"]["transport_cost_per_km"] == 1.85

    assert "+4 min detour (+1.8 km)" in out["pickupCartHtml"]
    assert "2,16" in out["pickupCartHtml"]
    assert "Transport:" in out["pickupCartHtml"]

    sim_bodies = out["simulateCalls"]
    assert sim_bodies[0]["fulfillment_mode"] == "pickup"
    assert sim_bodies[0]["include_transport_cost"] is True
    assert sim_bodies[1]["include_transport_cost"] is False
    assert sim_bodies[2]["fulfillment_mode"] == "delivery"

    assert out["transportDisabledInDelivery"] is True
    assert "scout-badge-min-order" in out["deliveryCartHtml"]
    assert "250,00" in out["deliveryCartHtml"]
    assert "180,00" in out["deliveryCartHtml"]
    assert "Delivery:" in out["deliveryCartHtml"]
    assert 'data-store-rules-trigger="true"' in out["deliveryCartHtml"]

    assert out["rulesModalOpen"] is True
    assert out["loadedAtacMinDelivery"] == "250.00"
    assert out["patchRulesCall"]["body"] == {
        "min_order_pickup": 0,
        "min_order_delivery": 200,
        "base_delivery_fee": 12.9,
        "free_delivery_above": 300,
    }
    assert out["rulesModalClosed"] is True

    assert out["exportCsvCall"]["body"]["fulfillment_mode"] == "delivery"
    assert out["exportCsvCall"]["body"]["strategy"] == "optimal_split"
    assert out["clickedDownloads"] == [
        {"href": "blob:mock-1", "download": "bh-grocery-scout-2026-12-12.csv"}
    ]
    assert out["revokedObjectUrls"] == ["blob:mock-1"]


def test_frontend_svg_favicon_and_indaia_default_coords() -> None:
    """Verify inline emerald/dark SVG favicon and updated Indaia default coordinates."""
    index_html = (FRONTEND_DIR / "index.html").read_text()
    state_js = (FRONTEND_DIR / "js" / "state.js").read_text()

    assert '<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,' in index_html
    assert "%230b1220" in index_html
    assert "%2310b981" in index_html

    assert 'value="-19.8634"' in index_html
    assert 'value="-43.9667"' in index_html
    assert "home_lat: -19.8634" in state_js
    assert "home_lng: -43.9667" in state_js

    lat_block = index_html.split('id="home-lat-input"', 1)[1].split(">", 1)[0]
    lng_block = index_html.split('id="home-lng-input"', 1)[1].split(">", 1)[0]
    assert "required" not in lat_block
    assert "required" not in lng_block


def test_frontend_home_settings_auto_geocode_omits_unchanged_or_blank_coords() -> None:
    """Verify Home Origin Settings omits lat/lng for Nominatim auto-geocoding unless explicitly edited."""
    node_bin = shutil.which("node")
    assert node_bin is not None, "node is required for JS syntax and DOM-mock verification"

    script = f"""
{_DOM_MOCK_PRELUDE}
import {{ getState }} from {(FRONTEND_DIR / "js" / "state.js").as_uri()!r};
import {{ bootstrap }} from {(FRONTEND_DIR / "js" / "dashboard.js").as_uri()!r};

const {{ doc }} = createDomEnv();
globalThis.document = doc;

for (const id of [
    "session-badges",
    "home-origin-label",
    "search-store-pills",
    "compare-thead",
    "compare-tbody",
    "compare-empty",
    "compare-subtitle",
    "cart-items-list",
    "cart-empty",
    "cart-results",
    "home-settings-modal",
    "home-settings-form",
    "home-settings-cancel-btn",
    "status-banner",
]) {{
    const el = doc.createElement("div", {{ id }});
    if (id.endsWith("-modal")) el.classList.add("hidden");
}}

for (const [id, val] of [
    ["cep-input", "31270110"],
    ["home-address-input", ""],
    ["home-cep-input", ""],
    ["home-lat-input", ""],
    ["home-lng-input", ""],
    ["home-transport-cost-input", "1.20"],
]) {{
    doc.createElement("input", {{ id, value: val }});
}}
doc.createElement("button", {{ id: "home-settings-btn" }});

const putPayloads = [];
let settingsState = {{
    id: 1,
    home_address: "R. Barão de Nepomuceno, 38, Belo Horizonte - MG",
    cep: "31270110",
    home_lat: -19.8634,
    home_lng: -43.9667,
    transport_cost_per_km: 1.2,
    updated_at: "2026-12-12T12:00:00",
}};

globalThis.fetch = async (url, init = {{}}) => {{
    const method = (init.method || "GET").toUpperCase();
    const okJson = (data) => ({{
        ok: true,
        status: 200,
        headers: {{ get: () => "application/json" }},
        json: async () => data,
    }});
    if (url === "/api/health") return okJson({{ status: "ok", db_path: "/tmp/test.db", stores: [] }});
    if (url === "/api/settings" && method === "GET") return okJson(settingsState);
    if (url === "/api/settings" && method === "PUT") {{
        const body = JSON.parse(init.body);
        putPayloads.push(body);
        settingsState = {{
            ...settingsState,
            ...body,
            home_lat: body.home_lat ?? -19.8691,
            home_lng: body.home_lng ?? -43.9662,
        }};
        return okJson(settingsState);
    }}
    if (url === "/api/stores") return okJson([]);
    if (url === "/api/stores/sessions") return okJson([]);
    if (url === "/api/compare") return okJson({{ items: [] }});
    if (url === "/api/grocery-list") return okJson([]);
    return okJson({{}});
}};

await bootstrap();

// 1. Address changed without modifying lat/lng -> omits home_lat/home_lng
await doc.getElementById("home-settings-btn").dispatchEvent({{ type: "click", bubbles: true }});
doc.getElementById("home-address-input").value = "Av. Antônio Carlos, 6627, Pampulha, BH";
await doc.getElementById("home-settings-form").dispatchEvent({{ type: "submit", bubbles: true }});
const afterAutoGeocode = {{ lat: getState().settings.home_lat, lng: getState().settings.home_lng }};

// 2. Address changed with blank lat/lng -> omits home_lat/home_lng
await doc.getElementById("home-settings-btn").dispatchEvent({{ type: "click", bubbles: true }});
doc.getElementById("home-address-input").value = "Rua Flor de Maio, 100, BH";
doc.getElementById("home-lat-input").value = "";
doc.getElementById("home-lng-input").value = "";
await doc.getElementById("home-settings-form").dispatchEvent({{ type: "submit", bubbles: true }});

// 3. Partial lat without lng -> blocked, no PUT request sent
await doc.getElementById("home-settings-btn").dispatchEvent({{ type: "click", bubbles: true }});
doc.getElementById("home-lat-input").value = "-19.87";
doc.getElementById("home-lng-input").value = "";
await doc.getElementById("home-settings-form").dispatchEvent({{ type: "submit", bubbles: true }});
const toastText = doc.getElementById("status-banner").textContent;

// 4. Address changed AND explicit lat/lng edited -> includes home_lat/home_lng
await doc.getElementById("home-settings-btn").dispatchEvent({{ type: "click", bubbles: true }});
doc.getElementById("home-address-input").value = "Av. Fleming, 500, Ouro Preto, BH";
doc.getElementById("home-lat-input").value = "-19.871";
doc.getElementById("home-lng-input").value = "-43.975";
await doc.getElementById("home-settings-form").dispatchEvent({{ type: "submit", bubbles: true }});

console.log(JSON.stringify({{ putPayloads, afterAutoGeocode, toastText }}));
"""
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(proc.stdout)

    payloads = out["putPayloads"]
    assert len(payloads) == 3

    # Case 1: unmodified coords omitted -> backend auto-geocodes
    assert payloads[0]["home_address"] == "Av. Antônio Carlos, 6627, Pampulha, BH"
    assert "home_lat" not in payloads[0]
    assert "home_lng" not in payloads[0]
    assert out["afterAutoGeocode"] == {"lat": -19.8691, "lng": -43.9662}

    # Case 2: blank coords omitted
    assert payloads[1]["home_address"] == "Rua Flor de Maio, 100, BH"
    assert "home_lat" not in payloads[1]
    assert "home_lng" not in payloads[1]

    # Case 3: partial coord blocked with toast
    assert "both latitude and longitude" in out["toastText"].lower()

    # Case 4: explicit edited coords preserved
    assert payloads[2]["home_address"] == "Av. Fleming, 500, Ouro Preto, BH"
    assert payloads[2]["home_lat"] == -19.871
    assert payloads[2]["home_lng"] == -43.975



