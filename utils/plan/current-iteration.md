# Current Iteration (`iter-2026-12-12-07`)

- **Goal**: Implement scraper shelf-presence detection (`shippingEstimate` / `in_store_now`) and multi-pack unit-price normalization, then deliver **Phase 1C (`S1C-1`, `S1C-2`, `S1C-3`)** end-to-end: concurrent `/api/search` + `/api/watchlist/pin`, `/api/watchlist/compare` (30-day lows), `/api/products/{id}/history`, `/api/cart/simulate` (Click & Collect split-cart optimizer), `StaticFiles` mount on `127.0.0.1:8001`, and zero-build ES module frontend + Chart.js 4.4.7.
- **Active Phase**: Phase 1C — Live Search, Dashboard, Trend Charts & Split-Cart Simulator (plus Phase 1B scraper accuracy upgrades)
- **Dispatch Topology (Parallelizable After Contract Freeze)**:
  - **`backend-agent`** (Parts 1 → 2 → 3 sequentially in one run): `backend/scrapers/base.py`, `backend/scrapers/vtex.py`, `backend/database.py`, `backend/scheduler.py`, `backend/models.py`, `backend/main.py`, `tests/test_vtex_adapter.py`, `tests/test_database.py`, `tests/test_api.py`.
  - **`frontend-agent` / `ui-design-architect`** (Part 4 in parallel with `backend-agent`): `frontend/index.html`, `frontend/styles.css`, `frontend/js/{api,state,search,dashboard,charts,cart}.js`, `tests/test_frontend.py`.
  - **`test-runner-agent`** (after both complete): `.venv/bin/pytest -v` + `python3 .agents/hooks/design_audit_gate.py`.
  - **`critic-agent`** (final read-only gate): Two-axis Spec + Standards review.
- **File Ownership Guard**: `backend-agent` must NOT edit `frontend/**` or `tests/test_frontend*.py`. `frontend-agent` must NOT edit `backend/**` or non-frontend `tests/test_*.py`.

---

## 1. Shelf-Presence Detection (`shippingEstimate` & `in_store_now`)

### Public Seam & Rules (`backend/scrapers/base.py`, `backend/scrapers/vtex.py`)
- Add helper in `backend/scrapers/base.py`:
  ```python
  def is_in_store_estimate(shipping_estimate: str | None) -> bool:
      """Return True when VTEX shippingEstimate indicates immediate shelf pickup (0bd or *h)."""
  ```
  - Normalize `est = (shipping_estimate or "").strip().lower()`.
  - Return `True` iff `est == "0bd"` or `(est.endswith("h") and bool(re.fullmatch(r"\d+(?:\.\d+)?h", est)))`.
  - Return `False` for multi-day business estimates (`1bd`, `2bd`, `3bd`, ...), `None`, or empty string.
- Extend `PickupQuote` in `backend/scrapers/base.py` (preserving defaults so existing callers/mocks stay backwards-compatible):
  ```python
  shipping_estimate: str | None = None
  in_store_now: bool = False
  ```
- Update `VtexAdapter.quote_pickup` in `backend/scrapers/vtex.py`:
  - On SLA selection among eligible `pickup-in-point` SLAs (`min(pickup_slas, key=_sla_sort_key)`):
    - Sort by `(sla_price, 0 if is_in_store_estimate(sla.get("shippingEstimate")) else 1)` so lowest pickup fee always wins and equal-fee ties prefer immediate in-store shelf stock over warehouse transfers.
  - Extract `raw_est = selected_sla.get("shippingEstimate")` -> `shipping_estimate = str(raw_est).strip() if raw_est is not None and str(raw_est).strip() else None`.
  - Set `in_store_now = is_in_store_estimate(shipping_estimate)` when `in_stock is True`; force `shipping_estimate=None, in_store_now=False` when `in_stock is False` or no matching pickup SLA exists.
- Update `VtexAdapter` CLI (`_run_cli` in `backend/scrapers/vtex.py`):
  - Display shelf-presence status on each line: e.g. `IN STORE (2h)` / `IN STORE (0bd)` when `in_store_now`, `PICKUP (2bd)` when `in_stock and not in_store_now`, or `OUT OF STOCK`.

### SQLite Expand Migration & API/Scheduler Propagation (`backend/database.py`, `backend/models.py`, `backend/scheduler.py`)
- **Expand-Contract Migration (`backend/database.py`)**:
  - Add `shipping_estimate TEXT` and `in_store_now INTEGER NOT NULL DEFAULT 0 CHECK (in_store_now IN (0, 1))` to `price_history` in `_SCHEMA_SQL`.
  - In `init_db()`, inspect `PRAGMA table_info(price_history)` and execute `ALTER TABLE price_history ADD COLUMN ...` for whichever of `shipping_estimate` or `in_store_now` is missing on pre-existing DB files (idempotent across restarts).
- **Atomic Lowest-Price Upsert (`upsert_price_history`)**:
  - Add keyword params `shipping_estimate: str | None = None` and `in_store_now: bool | int = False` (defaulting to `None` / `False` so all existing callers stay green).
  - Include `shipping_estimate = excluded.shipping_estimate, in_store_now = excluded.in_store_now` inside the existing atomic `ON CONFLICT(sku_link_id, scraped_date) DO UPDATE SET ... WHERE excluded.in_stock = 1 AND (price_history.in_stock = 0 OR excluded.price <= price_history.price)` (`ADR-003`).
- **Scheduler & API Model**:
  - `backend/scheduler.py`: pass `shipping_estimate=quote.shipping_estimate, in_store_now=quote.in_store_now` to `upsert_price_history(...)`.
  - `backend/models.py` (`PriceQuoteResponse`): add `shipping_estimate: str | None = None` and `in_store_now: bool = False`.

---

## 2. Multi-Pack Unit-Price Fix (`backend/scrapers/base.py` & `backend/scrapers/vtex.py`)

- **Single Parsing Seam (`extract_pack_units` in `backend/scrapers/base.py`)**:
  - Define `extract_pack_units(title: str, measurement_unit: str | None = None, unit_multiplier: float = 1.0) -> tuple[float, UnitType] | None` in `backend/scrapers/base.py`, reused by **both** `normalize_unit_price` (`backend/scrapers/base.py`, also re-exported by `backend/scrapers/vtex.py`) and `_candidate_pack_units` (`backend/scrapers/vtex.py`).
- **Parsing Precedence & Rules**:
  1. **Inline multipack (`_MULTIPACK_RE`)**: `(?<!\w)(\d+)\s*[xX*]\s*(\d+(?:[.,]\d+)?)\s*(kg|g|ml|l|un|unidades?|ovos?)\b` (e.g., `"Pack 6x350ml"`, `"Caixa 12x1L"`, `"Kit 3x5kg"`). If matched with `count > 0`, return `_to_base_units(count * per_unit, unit)`.
  2. **Mass/Volume + Detached Pack Count**:
     - Search title for the first mass/volume token: `(?<!\w)(\d+(?:[.,]\d+)?)\s*(kg|g|ml|l)\b` -> `(qty, unit_type)`.
     - Remove ONLY that matched span from a working copy of `title` (preventing double-counting digits inside the weight/volume token), then search the remaining text for an explicit pack count (`count >= 1`, never matching `"Tipo 1"`, `"Tipo 2"`, or `"5 Xícaras"`):
       - `(?<!\w)(\d+)\s*(?:unidades?|unid\.?|un|pcts?|pacotes?|fardos?|caixas?|cx|latas?|garrafas?|sach[eê]s?|potes?)\b` (e.g., `"Kit Arroz Camil 5kg 3 Unidades"` → `5.0 * 3 = 15.0 kg`)
       - `(?<!\w)(?:c\/|com)\s*(\d+)\b` (e.g., `"Arroz 5kg c/ 3"` → `15.0 kg`, `"Cerveja 350ml c/ 12"` → `4.2 L`)
       - `(?<!\w)(?:kit|pack|combo|fardo|caixa|cx)\s+(?:c\/\s*|com\s+)?(\d+)\b` (e.g., `"Kit 3 Arroz Camil 5kg"` → `15.0 kg`)
       - `(?<!\w)(\d+)\s*[xX*](?!\s*\d)` (e.g., `"Kit 3x Arroz 5kg"` or `"Arroz 5kg 3x"` → `15.0 kg`)
     - Apply at most ONE pack-count multiplier (`base_qty * count`) so `"Kit 3 Arroz 5kg 3 Unidades"` yields `15.0 kg`, not `45.0 kg`.
  3. **Discrete Unit Count (`_SINGLE_UNIT_RE`)**: if no mass/volume token was found in step 2, match `(\d+(?:[.,]\d+)?)\s*(un|unidades?|ovos?)\b` (e.g., `"Ovos Brancos 30 ovos"` → `30.0 un`).
  4. **VTEX Metadata Fallback**: if `measurement_unit` and `unit_multiplier > 0` exist, convert via `_to_base_units(unit_multiplier, measurement_unit)` (and if `measurement_unit` is mass/volume and title has an explicit detached pack count like `"Kit 3 Arroz"`, multiply by that pack count).
  5. **Fallback Detached Pack Count (`un`)**: if no mass/volume metadata exists and title has a detached pack count (e.g., `"Kit 3 Esponjas"`), return `(float(count), "un")`.
- `normalize_unit_price(price, title, measurement_unit=None, unit_multiplier=1.0)` divides `price` by the extracted total base units and rounds to 2 decimals (`UnitNorm(unit_price=round(price / total, 2), unit_type=unit_type)`).

---

## 3. Phase 1C Backend (`S1C-1`, `S1C-2`, `S1C-3`)

### Adapter Seam for FastAPI Routes (`backend/main.py`)
- Reuse `AdapterFactory = Callable[[str, str], StoreAdapter]` from `backend/scheduler.py`.
- Expose `def get_adapter_factory() -> AdapterFactory: return sched_mod._default_adapter_factory` as a FastAPI `Depends(get_adapter_factory)` dependency on `/api/search`. Tests may override via `app.dependency_overrides[get_adapter_factory]` or `monkeypatch.setattr(sched_mod, "_default_adapter_factory", ...)`.

### Slice `S1C-1`: `GET /api/search` & `POST /api/watchlist/pin`
- **`GET /api/search`**:
  - Query params:
    - `q: str = Query(..., min_length=1)` (reject whitespace-only `q` with `422`)
    - `cep: str = Query(default="31270110")` (strip non-digits; reject `len != 8` with `422`)
    - `stores: str | None = Query(default=None)` (optional comma-separated slugs; `404` if any requested slug is unknown)
    - `limit: int = Query(default=10, ge=1, le=30)`
    - `in_store_only: bool = Query(default=False)`
  - Execution & Locking (`ADR-001`, `ADR-002`):
    1. Short `with get_db() as conn:` read of `stores` + `store_sessions`, then **close connection before any `await`**.
    2. Concurrently per store (`asyncio.gather`): resolve session via `adapter.resolve_pickup_session(cep)` when missing or when `session.cep != normalized_cep`; call `adapter.search_catalog(q, session, limit=limit)`; quote candidates concurrently (`asyncio.Semaphore(5)`) via `adapter.quote_pickup(cand, session)`. Catch per-store `StoreAdapterError`/exceptions into `store_errors` so healthy stores still return results.
    3. Short `with get_db() as conn:` write via `upsert_store_session(...)` for any newly resolved or unpinned-updated sessions.
    4. Filter `if in_store_only`: keep only items with `in_stock is True and in_store_now is True`.
    5. Sort results: `in_stock` (`True` first) → `in_store_now` (`True` first) → `unit_price` ascending (`None` last) → `price` ascending (`None` last).
  - Response Models (`backend/models.py`):
    - `SearchResultItem`: `store_slug`, `store_name`, `sku_id`, `product_id`, `title`, `brand: str | None = None`, `seller_id: str = "1"`, `pickup_point_id: str | None = None`, `pickup_branch_name: str | None = None`, `delivery_channel: Literal["pickup-in-point"] = "pickup-in-point"`, `in_stock: bool`, `shipping_estimate: str | None = None`, `in_store_now: bool = False`, `price: float | None = None`, `list_price: float | None = None`, `unit_price: float | None = None`, `unit_type: str | None = None`, `wholesale_price: float | None = None`, `wholesale_min_qty: int | None = None`, `image_url: str | None = None`, `public_url: str | None = None`, `measurement_unit: str | None = None`, `unit_multiplier: float = 1.0`, `scraped_date: str`.
    - `SearchStoreError`: `store_slug: str`, `error: str`.
    - `SearchResponse`: `query: str`, `cep: str`, `in_store_only: bool`, `total: int`, `results: list[SearchResultItem]`, `store_errors: list[SearchStoreError]`.
- **`POST /api/watchlist/pin`** (`status_code=201`, returns `ProductResponse`):
  - Request Models (`backend/models.py`):
    - `PinSkuPayload`: `store_slug: str`, `sku_id: str`, `title: str`, `seller_id: str = "1"`, `public_url: str | None = None`, `measurement_unit: str | None = None`, `unit_multiplier: float = 1.0`, plus optional immediate snapshot fields (`in_stock: bool | None = None`, `price: float | None = None`, `list_price: float | None = None`, `unit_price: float | None = None`, `unit_type: str | None = None`, `wholesale_price: float | None = None`, `wholesale_min_qty: int | None = None`, `shipping_estimate: str | None = None`, `in_store_now: bool = False`, `scraped_date: str | None = None`).
    - `WatchlistPinRequest`: `product_id: int | None = None`, `name: str | None = Field(default=None, min_length=1)`, `target_query: str | None = Field(default=None, min_length=1)`, `unit_type: str | None = None`, `sku: PinSkuPayload`.
  - Behavior (`pin_watchlist_sku` in `backend/database.py`):
    - Validate `store_slug` exists (`404` if unknown).
    - If `product_id is not None`: verify product exists (`404` if missing).
    - If `product_id is None`: check if `(store_id, sku.sku_id)` already exists in `sku_links`; if so, reuse its existing `product_id` (no orphaned product); otherwise create a new `products` row using `name or sku.title` and `target_query or name or sku.title`.
    - Call `link_sku(...)` and, if `sku.in_stock is not None`, call `upsert_price_history(...)` in the same DB transaction so pinned items immediately render prices in `/api/watchlist/compare` and `/api/cart/simulate`.
    - Return full `ProductResponse` including all `sku_links` and their `latest_price` for that product.

### Slice `S1C-2`: `GET /api/watchlist/compare` & `GET /api/products/{product_id}/history`
- **`GET /api/watchlist/compare`**:
  - Query param: `days: int = Query(default=30, ge=1, le=365)`.
  - Cutoff date in `America/Sao_Paulo` local time: `cutoff = (today_sp - timedelta(days=days - 1)).isoformat()`.
  - DB Helper `get_watchlist_compare(conn, days: int = 30)` in `backend/database.py`:
    - Joins `products`, `sku_links`, `stores`, `store_sessions` (for `pickup_branch_name`), latest `price_history` row per `sku_link_id`, and `MIN(price)` / `MIN(unit_price)` over `price_history WHERE scraped_date >= cutoff AND in_stock = 1 AND price IS NOT NULL` per `sku_link_id`.
    - For each offer: `is_30d_low = bool(in_stock and price is not None and min_30d_price is not None and price <= min_30d_price)`; `delta_from_30d_low_pct = round(((price - min_30d_price) / min_30d_price) * 100.0, 2)` when `min_30d_price and min_30d_price > 0 and price is not None` else `None`.
    - For each product's in-stock offers: mark `is_cheapest_offer = True` on the offer(s) tying for lowest `unit_price` (if all in-stock offers have non-null `unit_price` and identical `unit_type`), else lowest `price`.
    - Populate product-level `best_store_slug`, `best_sku_link_id`, `best_price`, `best_unit_price`, `best_unit_type`, `product_min_30d_price`, `product_is_30d_low`.
  - Response Models (`backend/models.py`):
    - `CompareStoreOffer`: `sku_link_id`, `store_slug`, `store_name`, `sku_id`, `title`, `public_url: str | None = None`, `pickup_branch_name: str | None = None`, `latest_scraped_date: str | None = None`, `in_stock: bool = False`, `shipping_estimate: str | None = None`, `in_store_now: bool = False`, `price: float | None = None`, `list_price: float | None = None`, `unit_price: float | None = None`, `unit_type: str | None = None`, `wholesale_price: float | None = None`, `wholesale_min_qty: int | None = None`, `min_30d_price: float | None = None`, `min_30d_unit_price: float | None = None`, `is_30d_low: bool = False`, `delta_from_30d_low_pct: float | None = None`, `is_cheapest_offer: bool = False`.
    - `CompareProductRow`: `product_id`, `name`, `target_query`, `unit_type: str | None = None`, `created_at`, `best_store_slug: str | None = None`, `best_sku_link_id: int | None = None`, `best_price: float | None = None`, `best_unit_price: float | None = None`, `best_unit_type: str | None = None`, `product_min_30d_price: float | None = None`, `product_is_30d_low: bool = False`, `offers: list[CompareStoreOffer]`.
    - `WatchlistCompareResponse`: `as_of_date: str`, `window_days: int`, `stores: list[StoreSummary]`, `products: list[CompareProductRow]`.
- **`GET /api/products/{product_id}/history`**:
  - Query param: `days: int = Query(default=30, ge=1, le=365)`.
  - Return `404` if `product_id` does not exist in `products`.
  - DB Helper `get_product_history(conn, product_id: int, days: int = 30)`: returns all `sku_links` for `product_id` with `price_history` rows where `scraped_date >= cutoff` ordered by `scraped_date ASC`.
  - Response Models (`backend/models.py`):
    - `HistoryPoint`: `scraped_date`, `in_stock: bool`, `price: float | None = None`, `list_price: float | None = None`, `unit_price: float | None = None`, `unit_type: str | None = None`, `wholesale_price: float | None = None`, `wholesale_min_qty: int | None = None`, `shipping_estimate: str | None = None`, `in_store_now: bool = False` (set `price = None` when `in_stock is False` so Chart.js leaves a gap instead of plotting `0`).
    - `HistorySeries`: `sku_link_id`, `store_slug`, `store_name`, `sku_id`, `title`, `min_price: float | None = None`, `min_unit_price: float | None = None`, `points: list[HistoryPoint]`.
    - `ProductHistoryResponse`: `product_id`, `name`, `target_query`, `unit_type: str | None = None`, `days: int`, `dates: list[str]` (sorted union of all `scraped_date`s across series), `series: list[HistorySeries]`.

### Slice `S1C-3`: `POST /api/cart/simulate` & `StaticFiles` Mount
- **Request/Response Models & Pure Solver (`simulate_split_cart` in `backend/models.py`)**:
  - `CartItemInput`: `product_id: int`, `quantity: int = Field(default=1, ge=1, le=99)` (coalesce duplicate `product_id`s by summing `quantity`).
  - `CartSimulateRequest`: `items: list[CartItemInput] = Field(..., min_length=1)`, `in_store_only: bool = False`, `use_wholesale: bool = True`.
  - Return `404` if any requested `product_id` does not exist in SQLite `products`.
  - **Eligibility & Wholesale Pricing**:
    - An offer (`sku_link` + `latest_price`) is eligible iff `in_stock is True and price is not None` and (`not request.in_store_only or in_store_now is True`).
    - `unit_price_paid = wholesale_price` (`wholesale_applied = True`) when `request.use_wholesale and wholesale_price is not None and wholesale_min_qty is not None and quantity >= wholesale_min_qty and wholesale_price < price`, else `price` (`wholesale_applied = False`).
    - `line_subtotal = round(unit_price_paid * quantity, 2)`.
    - If a product has multiple linked SKUs in the same store, pick the eligible SKU with the lowest `line_subtotal`.
  - **Single-Store Evaluation (`single_store_options`, `best_single_store`)**:
    - Evaluate every configured store in `stores`: aggregate `items` (`CartLineAssignment`), `missing_items` (`CartMissingItem` with `reason: Literal["not_linked", "out_of_stock", "not_in_store_now"]`), `total_price`, `available_count`, `missing_count`, `complete_coverage`.
    - Choose `best_single_store` by `(-available_count, total_price, store_slug)` (so `complete_coverage=True` / highest coverage always wins over cheaper incomplete baskets).
  - **Optimal Split-Cart (`optimal_split`)**:
    - For each requested item, choose the eligible offer across all stores with lowest `(line_subtotal, 0 if in_store_now else 1, store_slug)`; items with no eligible offer at any store go to `unavailable_items`.
    - Group chosen lines by store into `store_groups: list[CartSplitStoreGroup]` (`store_slug`, `store_name`, `pickup_branch_name`, `store_subtotal`, `items`) and compute `total_price`, `store_count`, `covered_count`, `unavailable_count`.
  - **Savings & Recommendation (`CartSimulateResponse`)**:
    - If `best_single_store` covers the exact same covered item set as `optimal_split`: `savings_vs_best_single = round(max(0.0, best_single_store.total_price - optimal_split.total_price), 2)`, `savings_pct` against `best_single_store.total_price`, `full_cart_only_via_split = False`.
    - If `optimal_split` covers strictly more items than `best_single_store` (`covered_count > best_single_store.available_count`): `full_cart_only_via_split = True`, `recommend_split = True`, and compute `savings_vs_best_single` apples-to-apples over the subset of items covered by `best_single_store` (`max(0.0, best_single_store.total_price - split_subset_total)`).
    - Otherwise `recommend_split = (optimal_split.store_count > 1 and savings_vs_best_single > 0)`.
- **`StaticFiles` Mount (`backend/main.py`)**:
  - Mount `frontend/` at `/` via `StaticFiles(directory=str(_FRONTEND_DIR), html=True)` **after** all `@app.*("/api/...")` route declarations.
  - Keep dev server default host/port `127.0.0.1:8001` (`ADR-004`).

---

## 4. Phase 1C Frontend (`S1C-1`, `S1C-2`, `S1C-3`)

### Design System & Hygiene Rules (`ADR-004`, `design_audit_gate.py`)
- Zero build step: pure HTML + CSS + vanilla ES6 modules (`type="module"`).
- **Mandatory Tokens (`frontend/styles.css`)**: define `--scout-surface`, `--scout-border`, `--scout-accent` (plus dark-mode elevated surface, text, muted, warning/danger, and badge tokens).
- **Strict Bans**: ZERO `<datalist>` elements and ZERO `autocomplete="on"` anywhere in `frontend/**/*.html` or `frontend/**/*.js` (set `autocomplete="off"` on all forms/inputs).
- **Relative API URLs**: all `fetch(...)` calls use relative `/api/...` paths.
- **XSS Safety**: escape all untrusted store titles, branch names, and URLs before inserting into HTML; allow only `http://` / `https://` links.
- **Chart.js 4.4.7**: load `https://cdn.jsdelivr.net/npm/chart.js@4.4.7/dist/chart.umd.min.js` in `frontend/index.html`; guard `window.Chart` gracefully if offline.

### Module Breakdown
1. **`frontend/index.html` & `frontend/styles.css`**:
   - Responsive dark-mode single-page workbench:
     - Top bar: BH Grocery Scout title, CEP input (`31270110`, `autocomplete="off"`), branch badges (`store_sessions`), and **Run Scrape** button (`POST /api/scrape/run`).
     - **Search & Pin Panel (`S1C-1`)**: search query form (`autocomplete="off"`, NO `<datalist>`), `In-Store Now Only` checkbox, store filter pills, and results cards with shelf-presence badge (`In Store · 2h` / `Transfer · 2bd` / `Out of Stock`) + Pin to Watchlist control (new product or attach to existing product).
     - **Watchlist Comparison Table (`S1C-2`)**: dense comparison grid across Carrefour / Supernosso columns showing `R$ price`, `R$ unit_price/unit_type`, wholesale tier callout, `30d Low` badge (`is_30d_low`), `In Store Now` badge, cheapest-offer highlight (`is_cheapest_offer`), `Trend` button, `+ Cart` button, and `Delete` button.
     - **30-Day Price Trend Panel (`S1C-2`)**: `<canvas id="price-history-canvas">`, range selector (`7d`, `30d`, `90d`), and close/summary header.
     - **Click & Collect Split-Cart Simulator (`S1C-3`)**: basket quantity controls, `In-Store Only` & `Apply Wholesale` toggles, **Best Single-Store** card vs. **Optimal Split-Cart** card with per-store pickup breakdown, missing-item alerts, and `R$` / `%` savings banner.
2. **`frontend/js/api.js`**:
   - Exports typed/documented async helpers: `getHealth`, `getSessions`, `updateSession`, `searchProducts`, `pinWatchlistSku`, `getWatchlistCompare`, `deleteWatchlistProduct`, `getProductHistory`, `triggerScrape`, `simulateCart`.
3. **`frontend/js/state.js`**:
   - Lightweight reactive state store (`getState`, `setState`, `subscribe`) tracking CEP, sessions, search results, compare rows, active history product/days, and cart quantities/options/simulation output.
4. **`frontend/js/search.js`**:
   - Binds search form + CEP + `in_store_only` toggle (`GET /api/search`), renders candidate cards with shelf-presence and unit-price badges, and handles `POST /api/watchlist/pin` followed by compare refresh.
5. **`frontend/js/charts.js`**:
   - Manages a single persistent `Chart` instance on `#price-history-canvas`; updates `chart.data.labels` and `chart.data.datasets` **in place** and calls `chart.update('none')` (`ADR-004`).
6. **`frontend/js/cart.js`**:
   - Manages basket item quantities (`+`/`-`/`remove` + `"Add All Watchlist Items"`), toggles `in_store_only` and `use_wholesale`, calls `POST /api/cart/simulate`, and renders single-store vs. split-cart savings comparison.
7. **`frontend/js/dashboard.js`**:
   - Entrypoint imported by `frontend/index.html`; hydrates initial `/api/health`, `/api/stores/sessions`, and `/api/watchlist/compare`, mounts `search.js`, `charts.js`, and `cart.js`, renders the dense comparison table, and wires `Run Scrape`, `Trend`, `+ Cart`, and `Delete`.

---

## 5. Acceptance Criteria (Mocked Pytest + `design_audit_gate.py`)

All verification must run **offline** under `.venv/bin/pytest -v` (`-m 'not live'`) with `tmp_path` SQLite isolation (`tests/conftest.py`) and zero real network calls:

1. **Scraper Shelf-Presence & Multi-Pack Unit-Price (`tests/test_vtex_adapter.py`)**:
   - Mocked `orderForms/simulation` returning `shippingEstimate` `"0bd"` and `"2h"` yield `in_store_now=True` and matching `shipping_estimate`; `"1bd"`, `"3bd"`, omitted `shippingEstimate`, and out-of-stock SLAs yield `in_store_now=False`.
   - When two `pickup-in-point` SLAs tie on `price=0`, immediate shelf SLA (`0bd`/`2h`) beats `2bd`.
   - `normalize_unit_price` accurately multiplies weight/volume by pack count for `"Kit Arroz Camil 5kg 3 Unidades"` (`15.0 kg`), `"Arroz Camil 5kg c/ 3"` (`15.0 kg`), `"Kit 3 Arroz Camil 5kg"` (`15.0 kg`), `"Kit 3x Arroz Camil 5kg"` (`15.0 kg`), `"Arroz Camil 5kg 3x"` (`15.0 kg`), and `"Cerveja 350ml c/ 12"` (`4.2 L`), while keeping `"Arroz Tipo 1 Camil 5kg"` (`5.0 kg`) and `"Pack 6x350ml"` (`2.1 L`) uncorrupted.
2. **SQLite Migration & Analytics Helpers (`tests/test_database.py`)**:
   - Pre-existing Phase 1B `price_history` schema without `shipping_estimate` / `in_store_now` is migrated cleanly by `init_db()`.
   - `upsert_price_history` atomically preserves intra-day lowest price along with `shipping_estimate` and `in_store_now`.
   - `get_watchlist_compare(..., days=30)` ignores in-stock prices older than 30 days (`America/Sao_Paulo`) when computing `min_30d_price` and `is_30d_low`.
3. **Phase 1C FastAPI & Split-Cart Suite (`tests/test_api.py`)**:
   - `GET /api/search` (via `app.dependency_overrides[get_adapter_factory]` with `FakeStoreAdapter` / `httpx.MockTransport`): returns normalized `SearchResponse`, handles partial store errors gracefully (`store_errors`), respects `in_store_only=true`, validates blank `q`/bad `cep` (`422`), and never holds SQLite write locks across `await`.
   - `POST /api/watchlist/pin`: creates new product OR attaches to existing `product_id`, avoids duplicate orphan products on repeat pin of same `(store_slug, sku_id)`, seeds immediate quote into `price_history`, and returns `404` for missing `product_id` or `store_slug`.
   - `GET /api/watchlist/compare`: returns 30-day low flags (`is_30d_low`), `min_30d_price`, `is_cheapest_offer`, `in_store_now`, and `pickup_branch_name`.
   - `GET /api/products/{id}/history`: returns sorted `dates`, multi-store `series`, `price=None` on `in_stock=False`, and `404` on unknown product.
   - `POST /api/cart/simulate`: verifies best single-store vs. optimal split savings (`recommend_split=True`), wholesale tier threshold application (`quantity >= wholesale_min_qty`), `in_store_only=True` exclusion, partial-coverage `full_cart_only_via_split=True` math, and `404` on unknown `product_id`.
4. **Frontend Serving & Design System Gate (`tests/test_frontend.py` + `design_audit_gate.py`)**:
   - `GET /`, `GET /styles.css`, and `GET /js/{api,state,search,dashboard,charts,cart}.js` return HTTP `200` via FastAPI `TestClient`.
   - `python3 .agents/hooks/design_audit_gate.py` exits `0` (`--scout-surface`, `--scout-border`, `--scout-accent` present; zero `<datalist>`; zero `autocomplete="on"`; `chart.update('none')` present in `frontend/js/charts.js`).
   - `.venv/bin/pytest -v` passes with zero skipped/relaxed assertions on all offline tests.
