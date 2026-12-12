# Current Iteration (`iter-2026-12-12-08`)

- **Goal**: Complete `.vscode/` workspace setup + pull **`S2-1`** ahead of Docker packaging (`S1D-1`) by expanding VTEX store support to **Atacadão** (`atacadao` / `www.atacadao.com.br`) and **Apoio Mineiro** (`apoio` / `www.apoioentrega.com`), extracting `wholesale_price` and `wholesale_min_qty` from VTEX `orderForms/simulation`, and auditing/updating the zero-build frontend so store pills, watchlist comparison columns, wholesale badges, and split-cart store groups render dynamically for all active stores without hardcoded 2-store assumptions or horizontal overflow.
- **Active Phase**: `S2-1` (Pre-Docker Multi-Store VTEX Expansion & Wholesale Tiers)
- **Dispatch Topology (Parallelizable After Contract Freeze)**:
  - **`.vscode/` Config (Pre-staged, verify only)**: `.vscode/{extensions.json,launch.json,settings.json,tasks.json}` already target `.venv/bin/uvicorn` on `127.0.0.1:8001` and `.venv/bin/pytest`; retain and stage for commit.
  - **`backend-agent`** (Sections 1–2): `backend/database.py`, `backend/scrapers/base.py`, `backend/scrapers/vtex.py`, `backend/models.py`, `backend/main.py`, `backend/cli.py`, `tests/test_database.py`, `tests/test_vtex_adapter.py`, `tests/test_api.py`, `tests/test_scheduler.py`.
  - **`frontend-agent` / `ui-design-architect`** (Section 3, in parallel with `backend-agent`): `frontend/index.html`, `frontend/styles.css`, `frontend/js/{search,dashboard,cart,charts}.js`, `tests/test_frontend.py`.
  - **`test-runner-agent`** (after both complete): `.venv/bin/pytest -v`, `python3 .agents/hooks/design_audit_gate.py`, `node --check frontend/js/*.js`, and live HTTP smoke verification on `127.0.0.1:8001`.
  - **`critic-agent`** (final read-only gate): Two-axis Spec + Standards review.
- **File Ownership Guard**: `backend-agent` must NOT edit `frontend/**` or `tests/test_frontend*.py`. `frontend-agent` / `ui-design-architect` must NOT edit `backend/**` or non-frontend `tests/test_*.py`.

---

## 0. Empirical Live Probe Baseline (`CEP 31270110`)

Verified directly against live VTEX endpoints prior to contract freeze (to inform presets, wholesale parsing, and `@pytest.mark.live`):
1. **Apoio Mineiro (`apoio`, `https://www.apoioentrega.com`)**:
   - Runtime storefront uses **`sales_channel="5"`** (`sc=1` reports all items `withoutStock`, `sc=2` returns delivery-only SLAs, **`sc=5`** returns `pickup-in-point` SLAs such as `"Retirar na Loja 523 (523)"` / `pickupPointId="1_523"` / `shippingEstimate="6h"`).
   - `intelligent-search` returns `404`; catalog discovery uses `/api/catalog_system/pub/products/search/?ft=...&sc=5` with `%20` percent encoding (`+` returns `400`).
   - Catalog JSON includes `"Quantidade para atacado": ["3"]` / `["12"]`, and `orderForms/simulation?sc=5` drops unit price at that quantity (`priceDefinition.reason == "priceTable"`), while `ratesAndBenefitsData` and `priceTags` stay empty. Payment-specific teasers (e.g., `conditions.parameters` with `PaymentMethodId` and `minimumQuantity: 0`) must be ignored as non-wholesale.
2. **Atacadão (`atacadao`, `https://www.atacadao.com.br`)**:
   - Uses `/api/checkout/pub/regions?country=BRA&postalCode=31270110` (`regionId` + regional sellers e.g. `atacadaobr180` / `atacadaobr684`) and `/api/io/_v/api/intelligent-search/product_search/trade-policy/1?query=...&regionId=...`. Un-regioned searches return national `seller="1"` items that fail simulation with `withoutPriceFulfillment`.
   - `/api/checkout/pub/pickup-points` lists Pampulha (`atacadaobr720_autoservico_pampulha`) as nearest while simulation routes available BH pickup to `atacadaobr180_autoservico_contagem_br_40` (`pickupPointId` cached automatically when `pickup_point_pinned=False`).
   - Wholesale tiers surface in `orderForms/simulation?sc=1` when `quantity >= min_qty` (e.g., SKU `13743`: `qty=1..5 -> 2490`, `qty=6 -> 2390`) with `priceDefinition.reason == "priceTable"` and empty `ratesAndBenefitsData`/`priceTags`. Note VTEX merges duplicate `(id, seller)` lines within a single simulation request, so quantity probes must use distinct simulation requests.

---

## 1. Backend Multi-Store Expansion (`backend/database.py`, `backend/scrapers/vtex.py`, `backend/main.py`, `backend/cli.py`)

### Idempotent Store Seeding (`backend/database.py`)
- Update `_DEFAULT_STORES` (preserving existing slugs/IDs and order):
  ```python
  _DEFAULT_STORES: tuple[tuple[str, str, str, str], ...] = (
      ("carrefour", "Carrefour", "https://carrefourbrfood.vtexcommercestable.com.br", "vtex"),
      ("supernosso", "Supernosso", "https://www.supernosso.com", "vtex"),
      ("atacadao", "Atacadão", "https://www.atacadao.com.br", "vtex"),
      ("apoio", "Apoio Mineiro", "https://www.apoioentrega.com", "vtex"),
  )
  DEFAULT_STORES = _DEFAULT_STORES
  ```
- Keep `init_db()` using `INSERT OR IGNORE INTO stores (slug, name, base_url, adapter_type) VALUES (?, ?, ?, ?)` so pre-existing SQLite DBs cleanly gain `atacadao` and `apoio` on restart without altering existing rows or foreign keys.

### Unified VTEX Store Presets & CLI (`backend/scrapers/vtex.py`, `backend/main.py`, `backend/cli.py`)
- Replace ad-hoc `_is_carrefour_food()` / `_CARREFOUR_*` conditionals with a frozen table-driven `VtexStorePreset` mapping in `backend/scrapers/vtex.py`:
  ```python
  @dataclass(frozen=True, slots=True)
  class VtexStorePreset:
      base_url: str
      public_origin: str | None = None
      sales_channel: str = "1"
      use_regions: bool = False
      use_intelligent_search: bool = False
      allow_unregioned_is_fallback: bool = True
      allow_catalog_fallback: bool = True
      probe_wholesale: bool = False
  ```
- Define `VTEX_STORE_PRESETS: dict[str, VtexStorePreset]`:
  - `"carrefour"`: `base_url="https://carrefourbrfood.vtexcommercestable.com.br"`, `public_origin="https://mercado.carrefour.com.br"`, `sales_channel="2"`, `use_regions=True`, `use_intelligent_search=True`, `allow_unregioned_is_fallback=True`, `allow_catalog_fallback=True`, `probe_wholesale=False`.
  - `"supernosso"`: `base_url="https://www.supernosso.com"`, `public_origin=None`, `sales_channel="1"`, `use_regions=False`, `use_intelligent_search=False`, `allow_unregioned_is_fallback=False`, `allow_catalog_fallback=True`, `probe_wholesale=False`.
  - `"atacadao"`: `base_url="https://www.atacadao.com.br"`, `public_origin=None`, `sales_channel="1"`, `use_regions=True`, `use_intelligent_search=True`, `allow_unregioned_is_fallback=False`, `allow_catalog_fallback=False`, `probe_wholesale=True`.
  - `"apoio"`: `base_url="https://www.apoioentrega.com"`, `public_origin=None`, `sales_channel="5"`, `use_regions=False`, `use_intelligent_search=False`, `allow_unregioned_is_fallback=False`, `allow_catalog_fallback=True`, `probe_wholesale=True`.
- Derive exports cleanly for backwards compatibility (`backend/main.py` imports `_DEFAULT_SALES_CHANNEL`):
  - `DEFAULT_VTEX_STORES: dict[str, str] = {slug: p.base_url for slug, p in VTEX_STORE_PRESETS.items()}`
  - `_DEFAULT_SALES_CHANNEL: dict[str, str] = {slug: p.sales_channel for slug, p in VTEX_STORE_PRESETS.items() if p.sales_channel != "1"}`
  - Preserve URL-based fallback in `VtexAdapter._resolve_preset()` when `"carrefourbrfood"` is in `self.base_url` (for custom test slugs).
- **Preset-Driven Behavior in `VtexAdapter`**:
  - `resolve_pickup_session`: set `sales_channel = preset.sales_channel`; call `/api/checkout/pub/regions` when `preset.use_regions` is `True`.
  - `search_catalog`:
    - When `preset.use_intelligent_search` is `True`: query `/api/io/_v/api/intelligent-search/product_search/trade-policy/{session.sales_channel}` with `regionId=session.region_id` and `count=max(fetch_limit, 30)`.
    - If `len(candidates) < 3` and `pack_info is not None`: query `base_query` with `region_id=session.region_id` and `pack_filter=target_pack`.
    - Only run un-regioned `intelligent-search` (`region_id=None`) when `preset.allow_unregioned_is_fallback` is `True` (`carrefour` per `KI-003`, NOT `atacadao`).
    - Only fall back to `/api/catalog_system/pub/products/search/` when `not preset.use_intelligent_search` OR (`preset.allow_catalog_fallback` and IS failed/returned `None`).
  - `_to_public_url(url)`: rewrite `self.base_url` -> `preset.public_origin` (when `preset.public_origin` is set, e.g. Carrefour Food -> `mercado.carrefour.com.br`).
- **CLIs (`backend/scrapers/vtex.py`, `backend/cli.py`)**:
  - `backend/scrapers/vtex.py`: `--store` `choices=["all", *DEFAULT_VTEX_STORES.keys()]` accepts `"carrefour"`, `"supernosso"`, `"atacadao"`, `"apoio"`, `"all"`. Update `_run_cli` output line to append `| Atacado R$ {quote.wholesale_price:.2f} ({quote.wholesale_min_qty}+)` whenever `quote.wholesale_price is not None and quote.wholesale_min_qty`.
  - `backend/cli.py`: default `--stores` in `build_parser()` and `_seed_watchlist` fallback to `",".join(DEFAULT_VTEX_STORES.keys())` / `list(DEFAULT_VTEX_STORES.keys())`. (Update `tests/test_scheduler.py` and `tests/test_api.py` accordingly where 2-store defaults were previously assumed.)

---

## 2. `S2-1`: Wholesale Tier Extraction & Propagation (`wholesale_price`, `wholesale_min_qty`)

### Public DTO Seam (`backend/scrapers/base.py`)
- Extend `CatalogCandidate` with additive optional field (default `None` for 100% backwards compatibility):
  ```python
  wholesale_min_qty: int | None = None
  ```
- `PickupQuote` already defines:
  ```python
  wholesale_price: float | None = None
  wholesale_min_qty: int | None = None
  ```

### Catalog Hint & VTEX Simulation Extraction (`backend/scrapers/vtex.py`)
1. **Catalog Hint (`_extract_catalog_wholesale_min_qty(product, sku, default_seller)`)**:
   - Check `product.get("Quantidade para atacado")` (list/scalar) and matching entry in `product.get("properties")` (`name.strip().lower() == "quantidade para atacado"`). Parse positive int `>= 2`.
   - Fallback check `commertialOffer.PromotionTeasers` / `Teasers` / `teasers`: accept only teasers without a `PaymentMethodId` condition parameter whose `conditions.minimumQuantity >= 2`; return smallest valid `int >= 2` or `None`.
2. **Simulation Extraction in `VtexAdapter.quote_pickup`**:
   - Helper `_extract_wholesale_from_simulation(data: dict[str, Any], sim_item: dict[str, Any], base_price: float) -> tuple[float | None, int | None]`:
     1. **`priceTables` / `priceTable`**: inspect `sim_item.get("priceTables")` and `data.get("priceTables")` (plus list-valued `sim_item.get("priceTable")`). For dict rows with `(minQuantity | minimumQuantity | min_qty) >= 2` and `(value | price)` in cents -> BRL, keep lowest valid `tier_price` with `0 < tier_price < base_price`.
     2. **`ratesAndBenefitsData.teaser` & `rateAndBenefitsIdentifiers`**: skip teasers with `PaymentMethodId` (e.g., store credit card promos) or `minimumQuantity < 2`. Compute candidate unit price from `effects.parameters`:
        - `PercentualDiscount`: `round(base_price * (1.0 - pct / 100.0), 2)`
        - `NominalDiscount`: subtract discount (`val / 100.0` if integer cents `>= 100` else `val`, or per-unit BRL check) when resulting price `0 < p < base_price`
        - `PromotionalPrice` / `FixedPrice`: convert cents/BRL if `0 < p < base_price`.
        Pick the cheapest valid tier (`0 < tier_price < base_price`, smallest `min_qty` on tie).
     3. **`priceTags`** (only when `quantity >= 2`): if a `priceTag` represents a quantity discount (`value < 0` or `rawValue < 0`), allow simulation total/unit comparison to detect discount cleanly.
   - Helper `_probe_wholesale_tier(candidate, session, sim_item, base_price) -> tuple[float | None, int | None]` (called ONLY when `quantity == 1`, `in_stock is True`, `base_price is not None`, and `_extract_wholesale_from_simulation` returned `(None, None)`):
     1. **Hinted single probe**: if `candidate.wholesale_min_qty is not None and candidate.wholesale_min_qty >= 2`, simulate `quantity = candidate.wholesale_min_qty` once. If `availability == "available"`, valid `pickup-in-point` SLA matches, and `0 < tier_price < base_price`, return `(tier_price, candidate.wholesale_min_qty)`.
     2. **Preset `priceTable` breakpoint probe**: else if `preset.probe_wholesale` is `True`:
        - Inspect `price_def = sim_item.get("priceDefinition")`. If `isinstance(price_def, dict)` and `"reason"` in `price_def` and `price_def.get("reason") is None`, skip probing (`0` extra HTTP calls).
        - Otherwise probe breakpoints `[3, 6, 12]` concurrently via `asyncio.gather` (using a helper `_simulate_single_pickup_price(candidate, session, qty)` that verifies `availability == "available"` and matching `pickup-in-point` SLA).
        - Take the lowest breakpoint `hi` whose unit price is strictly `< base_price` (`0 < tier_price < base_price`). Determine the lower non-discounted bound `lo` (`1` if `hi == 3`, `3` if `hi == 6`, `6` if `hi == 12`). Probe intermediate integers `range(lo + 1, hi)` (concise `1..5` extra calls at most, concurrently) to find the exact minimum `qty` where price drops below `base_price`, returning `(best_tier_price, exact_min_qty)`.
     3. **Resilience**: wrap probe HTTP calls so if a secondary quantity probe raises `StoreAdapterError` (e.g., partial timeout), `quote_pickup` gracefully returns `(wholesale_price=None, wholesale_min_qty=None)` without losing the already-verified `qty=1` `PickupQuote`.
   - **Strict Invariants**:
     - When `in_stock is False`, always return `wholesale_price=None, wholesale_min_qty=None`.
     - Never set `wholesale_price >= price` or `wholesale_min_qty < 2`.

### Persistence, API & Split-Cart Propagation (`backend/database.py`, `backend/models.py`, `backend/main.py`, `backend/scheduler.py`)
- **`backend/database.py`**:
  - `upsert_price_history`: already writes `wholesale_price` and `wholesale_min_qty` atomically under `ADR-003`. Note: `WHERE excluded.in_stock = 1 AND (price_history.in_stock = 0 OR excluded.price <= price_history.price)` already allows same-price intra-day updates to enrich `wholesale_price`/`wholesale_min_qty`!
  - `get_watchlist_compare`: already returns `wholesale_price` and `wholesale_min_qty` on every `CompareStoreOffer`.
- **`backend/models.py`**:
  - `SearchResultItem`, `PinSkuPayload`, `CompareStoreOffer`, `HistoryPoint`, `PriceQuoteResponse`: already include `wholesale_price: float | None = None` and `wholesale_min_qty: int | None = None`.
  - `CartLineAssignment`: add additive optional fields so `cart.js` can show threshold/unit wholesale metadata cleanly:
    ```python
    wholesale_price: float | None = None
    wholesale_min_qty: int | None = None
    ```
    Populate both in `_build_cart_assignment` from `offer.get("wholesale_price")` and `offer.get("wholesale_min_qty")` (leaving existing `unit_price_paid`, `line_subtotal`, `wholesale_applied` logic untouched).
- **`backend/main.py` & `backend/scheduler.py`**:
  - Already forward `quote.wholesale_price` and `quote.wholesale_min_qty` in `/api/search`, `/api/watchlist/pin`, and `run_watchlist_scrape`.

---

## 3. Dynamic Multi-Store Frontend & Design Audit (`frontend/`)

All frontend changes preserve zero-build vanilla ES modules, `--scout-*` tokens, `tabular-nums`, `autocomplete="off"`, zero `<datalist>`, relative `/api/...` calls, XSS escaping (`escapeHtml` / `safeHttpUrl`), and in-place Chart.js `chart.update('none')` (`ADR-004`).

1. **`frontend/index.html` & `frontend/styles.css`**:
   - Remove hardcoded 2-store copy (`"Query Carrefour & Supernosso..."`) in `#search-heading` subtitle; replace with `<p id="search-subtitle" class="text-xs text-slate-400">Query active Belo Horizonte Click &amp; Collect stores and pin SKUs to your watchlist.</p>` (optionally updated dynamically from `state.stores`).
   - Add `min-w-0` on grid/panel containers (including `#cart-items-list` and `#cart-results` grid columns `lg:col-span-5 min-w-0`, `lg:col-span-7 min-w-0`) so wide tables or long branch/product names never push page width past viewport.
   - Wrap the comparison table in `.scout-table-wrap` (`overflow-x-auto max-w-full`) and ensure `.scout-panel` / `body` never experience page-level horizontal overflow (`overflow-x-hidden` on `#app` or clean flex/grid `min-w-0` containment).
   - Add `--scout-wholesale` / `.scout-badge-wholesale` in `frontend/styles.css` (distinct sky/indigo pill badge for wholesale tier pricing).

2. **`frontend/js/dashboard.js`**:
   - **Remove hardcoded channel map**: in `#cep-form` submit handler, replace `const defaultChannel = store.slug === "carrefour" ? "2" : "1";` by omitting `sales_channel` when `existing?.sales_channel` is absent (sending `{ cep }` or `{ cep, sales_channel: existing.sales_channel }`), delegating store channel defaults (`carrefour -> "2"`, `apoio -> "5"`, others -> `"1"`) to the backend (`_DEFAULT_SALES_CHANNEL`).
   - **Header Session Badges (`renderSessionBadges`)**: render one badge per store in `state.stores` with `flex-wrap gap-1.5` and bounded branch label truncation (`max-w-[210px] truncate`) so 4+ stores fit cleanly on mobile and desktop.
   - **Comparison Table (`renderCompareTable`, `renderOfferCell`)**:
     - Dynamically generate `<thead>` and `<tbody>` store columns from `compare.stores.length > 0 ? compare.stores : healthStores` with responsive column sizing (`min-w-[165px]` per store cell, `min-w-[190px]` Product cell, `whitespace-nowrap` Actions cell) and sticky/clean Product column ergonomics.
     - When multiple `sku_links` exist for the same `(product, store_slug)`, pick the best offer (cheapest in-stock offer first, rather than first in array).
     - Render wholesale tiers as `<span class="scout-badge scout-badge-wholesale">Wholesale ${formatBrl(offer.wholesale_price)} (${Number(offer.wholesale_min_qty)}+)</span>`.
   - **Dynamic Search Subtitle**: update `#search-subtitle` with active store names (`stores.map(s => s.name).join(", ")`) once `/api/health` loads.

3. **`frontend/js/search.js`**:
   - `renderStorePills()`: dynamically render store filter pills for every store in `state.stores` plus an `"All Stores"` reset button when `selectedStores.length > 0`, wrapped via `flex-wrap gap-1.5`.
   - Render `.scout-badge.scout-badge-wholesale` on search result cards when `item.wholesale_price !== null && item.wholesale_min_qty` (`Wholesale ${formatBrl(item.wholesale_price)} (${Number(item.wholesale_min_qty)}+ un)`), with `min-w-0` / `truncate` on branch/SKU metadata lines.

4. **`frontend/js/cart.js`**:
   - Render dynamic `optimal_split.store_groups` for 1..N stores with `min-w-0` truncation on line items and `tabular-nums` alignment.
   - Surface `.scout-badge.scout-badge-wholesale` on `CartLineAssignment` rows when `line.wholesale_applied` is `true` (showing `${line.wholesale_min_qty}+` and `formatBrl(line.unit_price_paid)` when available).
   - Inside the Single-Store panel, display a concise comparison list of all `sim.single_store_options` (all 4+ active stores with item coverage `available/total` and subtotal) beneath `best_single_store` so multi-store savings vs. every store are immediately visible.

5. **`frontend/js/charts.js`**:
   - Keep `SERIES_PALETTE` with >= 5 distinct colors and preserve in-place `chart.update('none')`.

---

## 4. Acceptance Criteria (Mocked Pytest + Design Gate + `@pytest.mark.live`)

### Offline / Mocked Verification (`.venv/bin/pytest -v`, `-m 'not live'`, `tmp_path` SQLite)
1. **Database Seeding & Analytics (`tests/test_database.py`)**:
   - `init_db()` seeds `carrefour`, `supernosso`, `atacadao`, `apoio` with expected base URLs.
   - Calling `init_db()` on an existing DB containing only `carrefour` and `supernosso` idempotently adds `atacadao` and `apoio` without altering existing store IDs or products.
2. **VTEX Store Presets & `S2-1` Wholesale Extraction (`tests/test_vtex_adapter.py`)**:
   - Mocked `httpx.MockTransport` tests for `atacadao`: verifies `/api/checkout/pub/regions` + `intelligent-search/trade-policy/1` with `regionId`, NO un-regioned fallback, pickup SLA resolution (`pickup_point_pinned=False`), and `priceTable` multi-qty probing (`qty=1..5 -> 24.90`, `qty=6 -> 23.90` => `wholesale_price=23.90, wholesale_min_qty=6`).
   - Mocked `httpx.MockTransport` tests for `apoio`: verifies `sales_channel="5"`, `%20` `catalog_system` search parsing `"Quantidade para atacado": ["3"]` into `CatalogCandidate.wholesale_min_qty == 3`, single-call wholesale quote extraction (`qty=1 -> 18.99`, `qty=3 -> 18.49` => `wholesale_price=18.49, wholesale_min_qty=3`), and ignoring `PaymentMethodId` (`Nosso Pay`, `minimumQuantity=0`) teasers.
   - Mocked passive VTEX `ratesAndBenefitsData.teaser` (`minimumQuantity >= 2` + `PercentualDiscount`) and `priceTables` extraction tests.
   - Out-of-stock / delivery-only SKUs return `wholesale_price=None, wholesale_min_qty=None`; probe HTTP errors gracefully preserve the valid `qty=1` `PickupQuote`.
   - CLI `python -m backend.scrapers.vtex --help` exposes `--store {all,carrefour,supernosso,atacadao,apoio}`.
3. **API & Split-Cart 4-Store Integration (`tests/test_api.py`)**:
   - `GET /api/health` returns `["carrefour", "supernosso", "atacadao", "apoio"]`.
   - `PUT /api/stores/sessions/apoio` with `{"cep": "31270110"}` defaults `sales_channel` to `"5"`.
   - `GET /api/search` covers all 4 stores (and `stores=atacadao,apoio` filter) and propagates `wholesale_price` / `wholesale_min_qty`.
   - `POST /api/watchlist/pin`, `GET /api/watchlist/compare`, and `POST /api/cart/simulate` verify 4-store comparison rows and split-cart optimization where wholesale tiers (`quantity >= wholesale_min_qty`) tip optimal split across `carrefour`, `supernosso`, `atacadao`, and `apoio` and populate `CartLineAssignment.{wholesale_applied, wholesale_price, wholesale_min_qty}`.
4. **Scheduler & CLI (`tests/test_scheduler.py`)**:
   - `run_watchlist_scrape` commits `wholesale_price` & `wholesale_min_qty` atomically for `atacadao`/`apoio`; `backend.cli seed` / `scrape` defaults work across all 4 stores.
5. **Frontend Hygiene & Dynamic N-Store Checks (`tests/test_frontend.py`, `design_audit_gate.py`, `node --check`)**:
   - `python3 .agents/hooks/design_audit_gate.py` exits `0`.
   - `node --check frontend/js/*.js` exits `0`.
   - `tests/test_frontend.py` passes (tokens, zero `<datalist>`, zero `autocomplete="on"`, `chart.update('none')`, HTTP `200` on static assets, absence of hardcoded `"Carrefour & Supernosso"` copy in `index.html` and hardcoded `store.slug === "carrefour"` channel mapping in `dashboard.js`, presence of `.scout-badge-wholesale` and `.scout-table-wrap`).

### Manual Live Verification (`@pytest.mark.live` & Local Server Smoke Check)
1. **Live VTEX Store Probes (`.venv/bin/pytest -m live -v`)**:
   - Parameterize live probe across `carrefour`, `supernosso`, `atacadao`, and `apoio` at BH CEP `31270110` (`"arroz 5kg"` or `"leite 1l"`), confirming non-empty `pickup-in-point` `PickupQuote`s and real `wholesale_price`/`wholesale_min_qty` extraction on `atacadao` and `apoio`.
2. **Local UI Smoke Check (`127.0.0.1:8001`)**:
   - Start `.venv/bin/uvicorn backend.main:app --port 8001` (with isolated test/local `DB_PATH`), verify `GET /api/health` returns 4 stores and `GET /` renders dynamic pills, 4-store comparison columns, wholesale badges, and split-cart groups cleanly without horizontal overflow.
