# Current Iteration (`iter-2026-12-12-13`)

- **Goal (`S1C-7` + `S1C-8` — In-Store Aisle Checklist, Pack-Size Best Unit Value, Store Fee Rules, Landed Cost & UTF-8 BOM CSV Export)**:
  1. **`S1C-7` Pack-Size Variance & Best Unit Value (`backend/database.py`, `backend/models.py`)**:
     - Detect differing package sizes / `unit_multiplier` across linked SKUs per watchlist product (`has_pack_size_variance: bool`) in `GET /api/watchlist/compare`.
     - Surface `best_unit_value_store_slug` on `CompareProductRow` and `is_best_unit_value` on `CompareStoreOffer` (lowest `unit_price` even when package sticker `price` is higher).
  2. **`S1C-8` Store Fee Rules & Landed Cost (`backend/database.py`, `backend/models.py`, `backend/main.py`)**:
     - Idempotent Expand-Contract columns on `stores`: `min_order_pickup REAL NOT NULL DEFAULT 0.0`, `min_order_delivery REAL NOT NULL DEFAULT 0.0` (seeding `atacadao` with `250.0` when at default / during migration), `base_delivery_fee REAL`, `free_delivery_above REAL`.
     - Expose `GET /api/stores` and `PATCH /api/stores/{store_slug}/rules` (and expose store rules on `StoreSummary` and `StoreSessionResponse` in `GET /api/stores`, `GET /api/stores/sessions`, `GET /api/health`, `GET /api/watchlist/compare`).
     - Add `transport_cost_per_km REAL NOT NULL DEFAULT 1.20` to `user_settings` (`GET/PUT /api/settings`).
     - Extend `POST /api/cart/simulate` (`simulate_split_cart`) with `fulfillment_mode: Literal["pickup", "delivery"] = "pickup"` and `include_transport_cost: bool = True`, computing `transport_fee`, `delivery_fee`, `fee_total`, `landed_total = items_subtotal + fee_total`, `extra_detour_cost`, `below_min_order`, and `min_order_shortfall` across single-store and split-cart options so savings and `recommend_split` reflect true landed cost.
  3. **`S1C-8` UTF-8 BOM CSV Expense Export (`backend/models.py`, `backend/main.py`)**:
     - Add `POST /api/cart/export-csv` returning `text/csv; charset=utf-8` (`Content-Disposition: attachment; filename="bh-grocery-scout-YYYY-MM-DD.csv"`) prefixed with UTF-8 BOM (`\ufeff`).
     - Export exact 13 columns (`date,store,fulfillment_mode,category,product_name,sku_title,qty,unit_type,unit_price_brl,item_subtotal_brl,allocated_fee_brl,line_total_brl,estimated_savings_brl`), allocating store transport/delivery fees proportionally by item subtotal with exact integer-centavo reconciliation on the final store line.
  4. **Frontend `S1C-7` + `S1C-8` (`frontend/index.html`, `frontend/styles.css`, `frontend/js/{api,state,ui-select,dashboard,cart,checklist}.js`)**:
     - Render `Best Unit Value` and `Different Pack Size` badges in the Watchlist Comparison Table (`dashboard.js`).
     - Build mobile-friendly In-Store Shopping Checklist (`frontend/js/checklist.js`) grouped by `Store (address & Google Maps link) -> Aisle Category` with `localStorage` tap-to-check persistence and checked vs. remaining subtotal counters.
     - Add `Pickup` vs `Delivery` `ui-select.js` selector, `Include Fuel/Transport Cost` toggle, `transport_cost_per_km` input in Home Origin Settings, store rules editor modal + min-order warning badges (e.g. Atacadão R$ 250 shortfall), and `"Export CSV"` download button in Split-Cart Simulator (`cart.js`).
- **Active Phase**: `S1C-7` + `S1C-8` (`iter-2026-12-12-13`)
- **Invariants**: `ADR-001`, `ADR-002`, `ADR-003`, `ADR-004`, `ADR-005`, `ADR-006`
- **Dispatch Topology (Parallelizable After Contract Freeze)**:
  - **`backend-agent`** (Sections 1, 2 & 3, parallel with `frontend-agent`):
    - Code: `backend/database.py`, `backend/models.py`, `backend/main.py`.
    - Tests: `tests/test_database.py`, `tests/test_api.py`.
    - Docs: `utils/memory/modules/backend.md`.
  - **`frontend-agent`** (Section 4, parallel with `backend-agent`; or `ui-design-architect` first on `index.html`/`styles.css` then `frontend-agent` on `js/*.js` + `tests/test_frontend.py` — never concurrently on overlapping files):
    - Code: `frontend/index.html`, `frontend/styles.css`, `frontend/js/api.js`, `frontend/js/state.js`, `frontend/js/ui-select.js` (only if helper needed; keep existing public exports stable), `frontend/js/dashboard.js`, `frontend/js/cart.js`, `frontend/js/checklist.js` (new).
    - Tests: `tests/test_frontend.py`.
    - Docs: `utils/memory/modules/frontend.md`.
  - **`test-runner-agent`** (after `backend-agent` and `frontend-agent` finish):
    - Run `.venv/bin/pytest -v`, `python3 .agents/hooks/design_audit_gate.py`, and `node --check frontend/js/*.js`.
  - **`critic-agent`** (final read-only gate):
    - Two-axis Spec + Standards adversarial review (`APPROVE` / `REJECT` JSON).
- **File Ownership Guard**: `backend-agent` must NOT edit `frontend/**` or `tests/test_frontend*.py`. `frontend-agent` / `ui-design-architect` must NOT edit `backend/**` or non-frontend `tests/test_*.py`. Neither agent edits `backend/scrapers/vtex.py`. Keep Docker packaging (`S1D-1`) queued right after `S1C-5`, `S1C-6`, `S1C-7`, and `S1C-8`.

---

## 1. `S1C-7` Pack-Size Variance & Best Unit Value (`backend/database.py`, `backend/models.py`)

### 1.1 Pydantic Schema Extensions (`backend/models.py`)
- **`CompareStoreOffer`**:
  Add fields (preserving all existing fields and defaults):
  ```python
  measurement_unit: str | None = None
  unit_multiplier: float = 1.0
  is_best_unit_value: bool = False
  ```
- **`CompareProductRow`**:
  Add fields:
  ```python
  has_pack_size_variance: bool = False
  best_unit_value_store_slug: str | None = None
  ```

### 1.2 Pack-Size Variance & Unit-Value Detection (`backend/database.py`)
Reuse `extract_pack_units` from `backend.scrapers.base` inside `backend/database.py` (without duplicating regex logic) and hydrate `measurement_unit` / `unit_multiplier` from `sku_links` in `get_watchlist_compare(conn, days=30)`:

1. **Offer Metadata Hydration**:
   - `SELECT sl.*` already fetches `measurement_unit` and `unit_multiplier`.
   - Include on every `offer` dict in `get_watchlist_compare`:
     ```python
     "measurement_unit": link["measurement_unit"],
     "unit_multiplier": float(link["unit_multiplier"] or 1.0),
     "is_best_unit_value": False,
     ```

2. **Deterministic Pack-Size Variance Helper (`_detect_pack_size_variance(offers: list[dict[str, Any]]) -> bool`)**:
   - If `len(offers) < 2`: return `False`.
   - For each `offer` in `offers`:
     - Compute `parsed = extract_pack_units(str(offer.get("title") or ""), measurement_unit=offer.get("measurement_unit"), unit_multiplier=float(offer.get("unit_multiplier") or 1.0))`.
     - Record `parsed_sig = (round(parsed[0], 4), parsed[1]) if parsed is not None else None`.
     - Record `raw_mult = round(float(offer.get("unit_multiplier") or 1.0), 4)`.
   - Rules (avoiding false positives on equivalent units like `5kg` vs `5000g` while catching both title pack differences and explicit `unit_multiplier` differences):
     - If `len({sig for sig in parsed_sigs if sig is not None}) > 1`: return `True` (e.g., `(0.5, "kg")` vs `(0.25, "kg")`, or `(5.0, "kg")` vs `(1.0, "kg")`, or `(1.0, "kg")` vs `(1.0, "L")`).
     - If all offers have `parsed_sig is not None` and `len(set(parsed_sigs)) == 1`: return `False` (same physical pack size regardless of raw VTEX `unitMultiplier` differences).
     - Otherwise (at least one offer lacks parseable pack units): if `len(set(raw_mults)) > 1`, return `True`; else return `False`.

3. **Best Unit Value Selection (`best_unit_value_store_slug` & `is_best_unit_value`)**:
   - Preserve existing `best_offer` / `is_cheapest_offer` / `best_store_slug` logic untouched (`all_have_unit` -> min `unit_price`, else min `price`).
   - Independently compute `best_unit_offer` across `in_stock_offers` that have `unit_price is not None`:
     - Let `unit_priced = [o for o in in_stock_offers if o.get("unit_price") is not None]`.
     - If `unit_priced`:
       - Determine target `unit_type`:
         1. If `prod["unit_type"]` is present and at least one offer in `unit_priced` has `o.get("unit_type") == prod["unit_type"]`, filter `comparable = [o for o in unit_priced if o.get("unit_type") == prod["unit_type"]]`.
         2. Else if `len({o.get("unit_type") for o in unit_priced if o.get("unit_type")}) <= 1`, `comparable = unit_priced`.
         3. Else (mixed unit types with no product `unit_type`), select the most common `unit_type` in `unit_priced` (tie-breaking by `best_offer.get("unit_type")` if present, else deterministic count/order) and filter `comparable` to that `unit_type`.
       - Compute `min_unit = min(float(o["unit_price"]) for o in comparable)`.
       - Mark every `o` in `comparable` with `float(o["unit_price"]) == min_unit` as `o["is_best_unit_value"] = True`.
       - Set `best_unit_offer` to the first matching offer (so `best_unit_value_store_slug = best_unit_offer["store_slug"]`).
       - Keep `best_unit_price = best_offer["unit_price"] if (best_offer and best_offer["unit_price"] is not None) else (best_unit_offer["unit_price"] if best_unit_offer else None)` and `best_unit_type = best_offer["unit_type"] if (best_offer and best_offer["unit_type"] is not None) else (best_unit_offer["unit_type"] if best_unit_offer else None)`.
     - Else: `best_unit_value_store_slug = None`.
   - Attach `"has_pack_size_variance": has_pack_size_variance` and `"best_unit_value_store_slug": best_unit_value_store_slug` to each row in `compare_products`.

---

## 2. `S1C-8` Store Fee Rules, Transport Cost & Landed Cost (`backend/database.py`, `backend/models.py`, `backend/main.py`)

### 2.1 Expand-Contract SQLite Migrations & Helpers (`backend/database.py`)
- **Expand `_SCHEMA_SQL`**:
  - On `stores`:
    ```sql
    CREATE TABLE IF NOT EXISTS stores (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        slug TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        base_url TEXT NOT NULL,
        adapter_type TEXT NOT NULL DEFAULT 'vtex',
        source_type TEXT NOT NULL DEFAULT 'vtex' CHECK (source_type IN ('vtex', 'manual')),
        min_order_pickup REAL NOT NULL DEFAULT 0.0,
        min_order_delivery REAL NOT NULL DEFAULT 0.0,
        base_delivery_fee REAL,
        free_delivery_above REAL,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    ```
  - On `user_settings`:
    ```sql
    CREATE TABLE IF NOT EXISTS user_settings (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        home_address TEXT NOT NULL,
        cep TEXT NOT NULL,
        home_lat REAL NOT NULL,
        home_lng REAL NOT NULL,
        transport_cost_per_km REAL NOT NULL DEFAULT 1.20,
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    ```
- **Idempotent `init_db()` Migrations**:
  - Inspect `PRAGMA table_info(stores)`:
    - Track `had_min_order_delivery = "min_order_delivery" in store_cols`.
    - For `(col_name, ddl)` in:
      - `("min_order_pickup", "REAL NOT NULL DEFAULT 0.0")`
      - `("min_order_delivery", "REAL NOT NULL DEFAULT 0.0")`
      - `("base_delivery_fee", "REAL")`
      - `("free_delivery_above", "REAL")`
      execute `ALTER TABLE stores ADD COLUMN {col_name} {ddl}` if absent.
    - If `not had_min_order_delivery`:
      execute `UPDATE stores SET min_order_delivery = 250.0 WHERE slug = 'atacadao' AND min_order_delivery = 0.0` (migrating existing legacy rows without clobbering subsequent user edits to `0.0`).
  - Inspect `PRAGMA table_info(user_settings)`:
    - If `"transport_cost_per_km"` not in `settings_cols`:
      `ALTER TABLE user_settings ADD COLUMN transport_cost_per_km REAL NOT NULL DEFAULT 1.20`.
  - Seed default `user_settings` (`id = 1`) with `DEFAULT_TRANSPORT_COST_PER_KM` (`1.20`) via `INSERT OR IGNORE`.
  - Seed `_DEFAULT_STORES` via `INSERT OR IGNORE INTO stores (slug, name, base_url, adapter_type, min_order_delivery) VALUES (?, ?, ?, ?, ?)` using `250.0` for `atacadao` and `0.0` for all other default stores (keeping exported `DEFAULT_STORES = _DEFAULT_STORES` 4-tuple signature intact).
- **Database Functions (`backend/database.py`)**:
  - `upsert_user_settings(conn, *, home_address, cep, home_lat, home_lng, transport_cost_per_km: float | None = None) -> dict[str, Any]`:
    - When `transport_cost_per_km is None`, preserve existing `user_settings.transport_cost_per_km` if `id = 1` exists, else default to `DEFAULT_TRANSPORT_COST_PER_KM` (`1.20`). Preserves backward compatibility with 4-keyword callers.
  - `update_store_rules(conn: sqlite3.Connection, store_slug: str, *, fields_set: set[str], min_order_pickup: float | None = None, min_order_delivery: float | None = None, base_delivery_fee: float | None = None, free_delivery_above: float | None = None) -> dict[str, Any] | None`:
    - Return `None` if `get_store_by_slug(conn, store_slug)` is `None`.
    - Build `SET` updates only for keys in `fields_set` (`min_order_pickup`, `min_order_delivery`, `base_delivery_fee`, `free_delivery_above`), allowing `None` for nullable `base_delivery_fee` / `free_delivery_above`.
    - Return updated `get_store_by_slug(conn, store_slug)`.
  - `create_manual_store(...)`: accept optional `min_order_pickup: float = 0.0`, `min_order_delivery: float = 0.0`, `base_delivery_fee: float | None = None`, `free_delivery_above: float | None = None` and persist on `INSERT INTO stores (...)`.
  - `list_store_sessions(conn)` and `upsert_store_session(...)`: add `s.min_order_pickup AS min_order_pickup`, `s.min_order_delivery AS min_order_delivery`, `s.base_delivery_fee AS base_delivery_fee`, `s.free_delivery_above AS free_delivery_above` to the `SELECT` projection.

### 2.2 Pydantic Models & Store/Settings Endpoints (`backend/models.py`, `backend/main.py`)
- **Constants (`backend/models.py`)**:
  - `DEFAULT_TRANSPORT_COST_PER_KM = 1.20`
  - Update `DEFAULT_USER_SETTINGS` to include `"transport_cost_per_km": DEFAULT_TRANSPORT_COST_PER_KM`.
  - Define `FulfillmentMode = Literal["pickup", "delivery"]`.
- **Store & Settings Schemas (`backend/models.py`)**:
  - `StoreSummary`: add `min_order_pickup: float = 0.0`, `min_order_delivery: float = 0.0`, `base_delivery_fee: float | None = None`, `free_delivery_above: float | None = None`.
  - `StoreSessionResponse`: add the same 4 store rule fields (`min_order_pickup: float = 0.0`, `min_order_delivery: float = 0.0`, `base_delivery_fee: float | None = None`, `free_delivery_above: float | None = None`).
  - `StoreRulesUpdate(BaseModel)`:
    ```python
    min_order_pickup: float | None = Field(default=None, ge=0.0, le=100000.0)
    min_order_delivery: float | None = Field(default=None, ge=0.0, le=100000.0)
    base_delivery_fee: float | None = Field(default=None, ge=0.0, le=10000.0)
    free_delivery_above: float | None = Field(default=None, ge=0.0, le=100000.0)
    ```
  - `ManualStoreCreate`: add optional `min_order_pickup: float = Field(default=0.0, ge=0.0, le=100000.0)`, `min_order_delivery: float = Field(default=0.0, ge=0.0, le=100000.0)`, `base_delivery_fee: float | None = Field(default=None, ge=0.0, le=10000.0)`, `free_delivery_above: float | None = Field(default=None, ge=0.0, le=100000.0)`.
  - `UserSettingsUpdate`: add `transport_cost_per_km: float | None = Field(default=None, ge=0.0, le=100.0)`.
  - `UserSettingsResponse`: add `transport_cost_per_km: float = DEFAULT_TRANSPORT_COST_PER_KM`.
- **Routes (`backend/main.py`)**:
  - `GET /api/stores` -> `list[StoreSummary]`: returns all stores with rules from `list_stores(conn)`.
  - `PATCH /api/stores/{store_slug}/rules` -> `StoreSummary`:
    - Check `fields = payload.model_fields_set`. If `"min_order_pickup"` or `"min_order_delivery"` is in `fields` and `None`, raise HTTP `422` (`f"Field '{field_name}' cannot be null"`).
    - Update via `update_store_rules(...)`; return `404` if store does not exist; return `StoreSummary`.
  - `PUT /api/settings`:
    - Include `"transport_cost_per_km"` in null-rejection check (`422` if explicitly `null`) and partial-merge logic (`float(current.get("transport_cost_per_km", DEFAULT_TRANSPORT_COST_PER_KM))`), passing `transport_cost_per_km=resolved_transport_cost` to `upsert_user_settings`.

### 2.3 Extended `simulate_split_cart` Landed-Cost & Centavo Allocation Math (`backend/models.py`, `backend/main.py`)
- **Integer-Centavo Proportional Allocator (`allocate_centavos` in `backend/models.py`)**:
  ```python
  def allocate_centavos(total_brl: float, weights_brl: list[float]) -> list[float]:
      """Allocate a BRL total across weights in integer centavos with exact reconciliation on the final item."""
      if not weights_brl:
          return []
      total_cents = int(round(max(0.0, total_brl) * 100))
      if total_cents == 0:
          return [0.0] * len(weights_brl)
      weight_cents = [max(0, int(round(w * 100))) for w in weights_brl]
      weight_sum = sum(weight_cents)
      allocated: list[int] = []
      running = 0
      last_idx = len(weights_brl) - 1
      for idx, w_cents in enumerate(weight_cents):
          if idx == last_idx:
              share = total_cents - running
          elif weight_sum > 0:
              share = (total_cents * w_cents) // weight_sum
          else:
              share = 0
          allocated.append(share)
          running += share
      return [round(c / 100.0, 2) for c in allocated]
  ```
  - Guarantees `sum(allocated) == round(total_brl, 2)` with zero negative shares and exact centavo reconciliation on the final element.
- **Cart Model Extensions (`backend/models.py`)**:
  - `CartSimulateRequest`:
    ```python
    fulfillment_mode: FulfillmentMode = "pickup"
    include_transport_cost: bool = True
    ```
  - `CartLineAssignment`:
    Add `category: str | None = None` and `unit_type: str | None = None` (populated from `prod.get("category")` and `offer.get("unit_type") or prod.get("unit_type")` inside `_build_cart_assignment` / `simulate_split_cart`).
  - `CartSingleStoreOption`:
    Preserve `total_price: float` (= `items_subtotal` for backwards compatibility), and add:
    ```python
    items_subtotal: float = 0.0
    transport_fee: float = 0.0
    delivery_fee: float = 0.0
    fee_total: float = 0.0
    landed_total: float = 0.0
    min_order_required: float = 0.0
    below_min_order: bool = False
    min_order_shortfall: float = 0.0
    ```
  - `CartSplitStoreGroup`:
    Preserve `store_subtotal: float`, and add:
    ```python
    transport_fee: float = 0.0
    delivery_fee: float = 0.0
    fee_total: float = 0.0
    landed_total: float = 0.0
    min_order_required: float = 0.0
    below_min_order: bool = False
    min_order_shortfall: float = 0.0
    ```
  - `CartOptimalSplit`:
    Preserve `total_price: float` (= `items_subtotal` for backwards compatibility), and add:
    ```python
    items_subtotal: float = 0.0
    transport_fee: float = 0.0
    delivery_fee: float = 0.0
    fee_total: float = 0.0
    landed_total: float = 0.0
    extra_detour_cost: float | None = None
    below_min_order: bool = False
    min_order_shortfall: float = 0.0
    ```
  - `CartSimulateResponse`:
    Add:
    ```python
    fulfillment_mode: FulfillmentMode = "pickup"
    include_transport_cost: bool = True
    transport_cost_per_km: float = DEFAULT_TRANSPORT_COST_PER_KM
    extra_detour_cost: float | None = None
    ```
- **Pure Fee & Landed-Cost Rules inside `simulate_split_cart`**:
  Let `rate_per_km = float(origin.get("transport_cost_per_km", DEFAULT_TRANSPORT_COST_PER_KM))`.
  - **Helper `_evaluate_min_order(subtotal: float, store_row: dict[str, Any], mode: FulfillmentMode) -> tuple[float, bool, float]`**:
    - `min_req = round(float(store_row.get("min_order_pickup" if mode == "pickup" else "min_order_delivery") or 0.0), 2)`
    - `below = bool(min_req > 0.0 and subtotal < min_req)`
    - `shortfall = round(max(0.0, min_req - subtotal), 2) if below else 0.0`
    - Return `(min_req, below, shortfall)`.
  - **Helper `_compute_delivery_fee(subtotal: float, store_row: dict[str, Any]) -> float`**:
    - If `subtotal <= 0.0`: return `0.0`.
    - `free_above = store_row.get("free_delivery_above")`
    - `base_fee = store_row.get("base_delivery_fee")`
    - If `free_above is not None and subtotal >= float(free_above)`: return `0.0`.
    - If `base_fee is not None`: return `round(float(base_fee), 2)`.
    - Return `0.0`.
  - **Single-Store Options**:
    - `items_subtotal = round(sum(line.line_subtotal for line in assigned_items), 2)` (`total_price = items_subtotal`).
    - Compute `(min_req, below_min, shortfall) = _evaluate_min_order(items_subtotal, store, request.fulfillment_mode)`.
    - If `request.fulfillment_mode == "pickup"`:
      - `delivery_fee = 0.0`
      - `transport_fee = round(round_trip_km * rate_per_km, 2) if (len(assigned_items) > 0 and request.include_transport_cost and round_trip_km is not None) else 0.0`
    - Else (`"delivery"`):
      - `transport_fee = 0.0`
      - `delivery_fee = _compute_delivery_fee(items_subtotal, store)`
    - `fee_total = round(transport_fee + delivery_fee, 2)`
    - `landed_total = round(items_subtotal + fee_total, 2)`
    - Select `best_single`:
      ```python
      best_single = (
          min(
              single_options,
              key=lambda opt: (-opt.available_count, opt.landed_total, opt.total_price, opt.store_slug),
          )
          if single_options
          else None
      )
      ```
  - **Optimal Split-Cart (`optimal_split`)**:
    - `split_items_subtotal = round(sum(g.store_subtotal for g in store_groups), 2)` (`total_price = split_items_subtotal`).
    - Per-group min-order evaluation: compute `(min_req, below_min, shortfall)` on every `CartSplitStoreGroup`.
    - If `request.fulfillment_mode == "pickup"`:
      - `split_delivery_fee = 0.0`
      - `split_transport_fee = round(total_route_km * rate_per_km, 2) if (len(store_groups) > 0 and request.include_transport_cost and total_route_km is not None) else 0.0`
      - Allocate `split_transport_fee` across `store_groups` using `allocate_centavos(split_transport_fee, [g.store_subtotal for g in store_groups])` so `sum(g.transport_fee) == split_transport_fee` and `g.fee_total = g.transport_fee`, `g.landed_total = round(g.store_subtotal + g.fee_total, 2)`.
      - `extra_detour_cost`:
        - If `extra_detour_km is None`: `None`
        - Elif `not request.include_transport_cost`: `0.0`
        - Else: `round(extra_detour_km * rate_per_km, 2)`
    - Else (`"delivery"`):
      - For each group `g`:
        - `g.transport_fee = 0.0`
        - `g.delivery_fee = _compute_delivery_fee(g.store_subtotal, stores_by_slug.get(g.store_slug, {}))`
        - `g.fee_total = g.delivery_fee`
        - `g.landed_total = round(g.store_subtotal + g.fee_total, 2)`
      - `split_transport_fee = 0.0`
      - `split_delivery_fee = round(sum(g.delivery_fee for g in store_groups), 2)`
      - `extra_detour_cost = 0.0`
    - `split_fee_total = round(split_transport_fee + split_delivery_fee, 2)`
    - `split_landed_total = round(split_items_subtotal + split_fee_total, 2)`
    - `split_below_min = any(g.below_min_order for g in store_groups)`
    - `split_shortfall = round(sum(g.min_order_shortfall for g in store_groups), 2)`
  - **Savings & Split Recommendation (Landed-Cost Aware)**:
    - When `optimal_split.covered_count > best_single.available_count`:
      - `full_cart_only_via_split = True`
      - `recommend_split = True`
      - `split_subset_total = round(sum(split_assignments_by_pid[pid].line_subtotal for pid in covered_pids if pid in split_assignments_by_pid), 2)`
      - `savings = round(max(0.0, best_single.landed_total - (split_subset_total + optimal_split.fee_total)), 2)`
    - Else (`optimal_split.covered_count == best_single.available_count`):
      - `savings = round(max(0.0, best_single.landed_total - optimal_split.landed_total), 2)`
      - `recommend_split = optimal_split.store_count > 1 and savings > 0.0`
    - Percentage: `if best_single.landed_total > 0 and savings > 0: savings_pct = round((savings / best_single.landed_total) * 100.0, 2)`.

---

## 3. `S1C-8` UTF-8 BOM CSV Expense Export (`backend/models.py`, `backend/main.py`)

### 3.1 Request & Pure CSV Builder (`backend/models.py`)
- **`CartExportRequest(CartSimulateRequest)`**:
  ```python
  class CartExportRequest(CartSimulateRequest):
      """Request payload for UTF-8 BOM CSV expense export of a simulated cart."""

      strategy: Literal["optimal_split", "best_single_store"] = "optimal_split"
  ```
- **Pure Function `build_cart_export_csv(compare_data: dict[str, Any], request: CartExportRequest, user_settings: dict[str, Any] | None = None, as_of_date: str | None = None) -> tuple[str, str]`**:
  - Calls `sim = simulate_split_cart(compare_data, request, user_settings=user_settings)`.
  - Resolves `export_date = as_of_date or str(compare_data.get("as_of_date") or local_today_iso)`.
  - Resolves `filename = f"bh-grocery-scout-{export_date}.csv"`.
  - Selects store groups & lines:
    - If `request.strategy == "best_single_store"` and `sim.best_single_store is not None` and `sim.best_single_store.items`:
      single group `[(sim.best_single_store.store_name, sim.best_single_store.fee_total, sim.best_single_store.items)]`, and `total_savings = 0.0`.
    - Else (`"optimal_split"`):
      `[(grp.store_name, grp.fee_total, grp.items) for grp in sim.optimal_split.store_groups if grp.items]`, and `total_savings = sim.savings_vs_best_single`.
  - Flattens rows and allocates:
    1. **Per-store fee allocation**: for each `(store_name, store_fee_brl, items)`, call `allocated_fees = allocate_centavos(store_fee_brl, [line.line_subtotal for line in items])`. This allocates `store_fee_brl` proportionally by `line.line_subtotal` and reconciles exact centavos on the final store line (`sum(allocated_fees) == round(store_fee_brl, 2)`).
    2. **Estimated savings allocation**: across all flattened CSV rows, call `allocated_savings = allocate_centavos(total_savings, [line.line_subtotal for (_, _, line, _) in all_rows])` so `sum(estimated_savings_brl) == round(total_savings, 2)` without Excel `SUM()` double-counting.
  - Writes UTF-8 BOM `"\ufeff"` followed by `csv.writer` (`lineterminator="\n"`) with exact header:
    `["date", "store", "fulfillment_mode", "category", "product_name", "sku_title", "qty", "unit_type", "unit_price_brl", "item_subtotal_brl", "allocated_fee_brl", "line_total_brl", "estimated_savings_brl"]`
  - Row formatting:
    - `date`: `export_date`
    - `store`: `store_name`
    - `fulfillment_mode`: `sim.fulfillment_mode`
    - `category`: `line.category or "Uncategorized"`
    - `product_name`: `line.product_name`
    - `sku_title`: `line.title`
    - `qty`: `str(line.quantity)`
    - `unit_type`: `line.unit_type or ""`
    - `unit_price_brl`: `f"{line.unit_price_paid:.2f}"`
    - `item_subtotal_brl`: `f"{line.line_subtotal:.2f}"`
    - `allocated_fee_brl`: `f"{alloc_fee:.2f}"`
    - `line_total_brl`: `f"{round(line.line_subtotal + alloc_fee, 2):.2f}"`
    - `estimated_savings_brl`: `f"{alloc_saving:.2f}"`

### 3.2 FastAPI Route (`backend/main.py`)
- **`POST /api/cart/export-csv`**:
  - Inside `with get_db() as conn:`, read `compare_data = get_watchlist_compare(conn, days=30)` and `user_settings = get_user_settings(conn)`.
  - Call `csv_content, filename = build_cart_export_csv(compare_data, payload, user_settings=user_settings)` (mapping `ValueError` to `404` identically to `POST /api/cart/simulate`).
  - Return `Response(content=csv_content.encode("utf-8"), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{filename}"'})`.

---

## 4. Frontend `S1C-7` + `S1C-8` (`frontend/index.html`, `frontend/styles.css`, `frontend/js/*`)

### 4.1 Design Tokens & Hygiene (`frontend/styles.css`, `frontend/index.html`)
- **`frontend/styles.css`**:
  - Add `.scout-badge-unit-value` (`rgba(20, 184, 166, 0.16)` / `#2dd4bf` / border `rgba(20, 184, 166, 0.42)`).
  - Add `.scout-badge-pack-variance` (`rgba(245, 158, 11, 0.14)` / `#fcd34d` / border `rgba(245, 158, 11, 0.35)`).
  - Add `.scout-badge-min-order` (`rgba(244, 63, 94, 0.14)` / `#fda4af` / border `rgba(244, 63, 94, 0.38)`).
  - Add mobile-friendly `.scout-checklist-item` (`min-height: 48px`, `cursor: pointer`, transition) and `.scout-checklist-item[data-checked="true"]` dimmed/emerald-accented styles.
- **`frontend/index.html`** (strictly zero native dropdown tags, zero `<datalist>`, `autocomplete="off"` on EVERY `<input>` and `<form>`):
  - **Inside `#home-settings-modal` (`#home-settings-form`)**:
    - Add `#home-transport-cost-input` (`name="transport_cost_per_km"`, `type="number"`, `step="0.05"`, `min="0"`, `value="1.20"`, `autocomplete="off"`).
  - **Inside `#cart-section` header controls**:
    - `#cart-fulfillment-container` (custom `ui-select.js` mount for Pickup vs Delivery).
    - `<label>` wrapping `#cart-include-transport` (`type="checkbox"`, `checked`, `autocomplete="off"`, `"Include Fuel/Transport Cost"`).
    - `#open-store-rules-btn` (`type="button"`, `"Store Fee Rules"`).
    - `#cart-export-csv-btn` (`type="button"`, `"Export CSV"`).
  - **New `#checklist-section`** (below `#cart-section`):
    - `#checklist-heading` (`"In-Store Shopping Checklist"`), `#checklist-counters` (checked vs. remaining count & BRL subtotals), `#checklist-clear-checks-btn` (`"Reset Checks"`), `#checklist-groups`, `#checklist-empty`.
  - **New `#store-rules-modal`** (`role="dialog"`, `aria-modal="true"`, `hidden` by default):
    - `#store-rules-form` (`autocomplete="off"`):
      - `#store-rules-store-container` (custom `ui-select.js` store selector)
      - `#store-rules-min-pickup` (`type="number"`, `step="0.01"`, `min="0"`, `autocomplete="off"`)
      - `#store-rules-min-delivery` (`type="number"`, `step="0.01"`, `min="0"`, `autocomplete="off"`)
      - `#store-rules-base-delivery` (`type="number"`, `step="0.01"`, `min="0"`, `autocomplete="off"`)
      - `#store-rules-free-above` (`type="number"`, `step="0.01"`, `min="0"`, `autocomplete="off"`)
      - `#store-rules-cancel-btn`, `#store-rules-save-btn`
  - **Module script loading**: `checklist.js` imported by `cart.js` / `dashboard.js` cleanly via standard ES modules.

### 4.2 API Client & Reactive State (`frontend/js/api.js`, `frontend/js/state.js`)
- **`frontend/js/api.js`**:
  - `getStores()` -> `apiFetch("/api/stores")`
  - `updateStoreRules(storeSlug, payload)` -> `PATCH /api/stores/${encodeURIComponent(storeSlug)}/rules`
  - Update `simulateCart({ items, inStoreOnly = false, useWholesale = true, fulfillmentMode = "pickup", includeTransportCost = true })` to send `fulfillment_mode: fulfillmentMode` and `include_transport_cost: Boolean(includeTransportCost)`.
  - Add `exportCartCsv({ items, inStoreOnly = false, useWholesale = true, fulfillmentMode = "pickup", includeTransportCost = true, strategy = "optimal_split" })`:
    - `fetch("/api/cart/export-csv", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(...) })`
    - Throws `ApiError` on `!response.ok`.
    - Extracts `filename` from `Content-Disposition` (fallback `bh-grocery-scout-${localToday}.csv`) and returns `{ blob, text, filename }`.
- **`frontend/js/state.js`**:
  - Add `transport_cost_per_km: 1.2` to `state.settings`.
  - Add `fulfillmentMode: "pickup"` and `includeTransportCost: true` to `state.cart`.
  - Add `checklist: { storageKey: "bh_scout_checklist_v1", checkedKeys: {} }` plus safe `loadChecklistChecks()` / `saveChecklistChecks()` helpers (try/catch guarded for Node DOM-mock runs without `localStorage`).

### 4.3 Watchlist Badges & Modals (`frontend/js/dashboard.js`)
- **Minimal DOM-Mock Safety**: Guard every new DOM lookup (`if (el) ...`) so minimal DOM-mock tests never throw.
- **Pack-Size & Best Unit Value Badges (`renderCompareTable` & `renderOfferCell`)**:
  - In `renderCompareTable()`: when `product.has_pack_size_variance` is truthy, render `<span class="scout-badge scout-badge-pack-variance">Different Pack Size</span>` beside `30d Low` and `categoryBadge`.
  - In `renderOfferCell(offer, product, store)`:
    - Compute `inStockUnitCount = (product?.offers || []).filter((o) => o?.in_stock && o?.unit_price !== null && o?.unit_price !== undefined).length`.
    - Compute `isBestUnitValue = Boolean(offer.in_stock && (offer.is_best_unit_value || (product?.best_unit_value_store_slug && offer.store_slug === product.best_unit_value_store_slug && offer.unit_price !== null && offer.unit_price !== undefined)))`.
    - When `isBestUnitValue && (Boolean(product?.has_pack_size_variance) || inStockUnitCount >= 2)`:
      render `<span class="scout-badge scout-badge-unit-value">Best Unit Value</span>`.
- **Home Origin Settings (`transport_cost_per_km`)**:
  - Populate `#home-transport-cost-input` in `openHomeSettingsModal()`.
  - Parse/validate `transport_cost_per_km >= 0` in `#home-settings-form` submit and pass to `updateSettings(...)`; refresh sessions & compare (which re-runs `runCartSimulation()`).
- **Store Fee Rules Modal (`#store-rules-modal`)**:
  - Export `openStoreRulesModal(storeSlug = "")`, mount `#store-rules-store-select` via `mountSelect` (`ui-select.js`), load selected store's `min_order_pickup`, `min_order_delivery`, `base_delivery_fee`, `free_delivery_above`, submit via `updateStoreRules(...)`, refresh `state.stores` / `refreshSessions()` / `refreshCompare()`, and bind `Escape` + backdrop dismissal.
  - Delegate `[data-store-rules-trigger]` clicks on `#cart-results` and `#open-store-rules-btn` click to `openStoreRulesModal(...)`.
- **`bootstrap()`**: initialize `initChecklist()` and `renderChecklist()`.

### 4.4 Split-Cart Simulator (`frontend/js/cart.js`)
- Mount `#cart-fulfillment-select` via `mountSelect` (`ui-select.js`) inside `#cart-fulfillment-container` (`"pickup"` = `"Pickup (Click & Collect)"`, `"delivery"` = `"Home Delivery"`).
- Wire `#cart-include-transport` (`disabled = state.cart.fulfillmentMode === "delivery"`) and pass `{ fulfillmentMode, includeTransportCost }` in `runCartSimulation()`.
- Wire `#cart-export-csv-btn` to call `exportCartCsv(...)` and trigger file download via `Blob` + temporary `<a download>` element (handling missing `URL.createObjectURL` safely in headless environments).
- In `renderCart()`:
  - Preserve all existing `S1C-6` text/badges (`+X min detour (+Y km)`, `Round-trip: ...`, `Loop: ...`, `Directions`, `scout-badge-manual`) AND cleanly fall back to `total_price` / `store_subtotal` when `landed_total` is omitted by older mock payloads!
  - Render `landed_total` as headline total and itemized fee line (`Items: R$ ... · Transport: R$ ...` or `Delivery: R$ ...` / `Free delivery`) when fees apply or `fee_total` is present.
  - Render `extra_detour_cost` beside detour badge when `extra_detour_cost > 0`.
  - Render min-order warning badge (`<span class="scout-badge scout-badge-min-order tabular-nums">Min order R$ ... (short R$ ...)</span>` + `<button type="button" data-store-rules-trigger="true" data-store-slug="...">Rules</button>`) on single-store options and split-cart store groups where `below_min_order` is true (e.g. Atacadão R$ 250.00 shortfall).
  - Invoke `renderChecklist()` at the end of `renderCart()`.

### 4.5 Mobile-Friendly In-Store Shopping Checklist (`frontend/js/checklist.js`)
- Export `buildChecklistGroups(simulation, compareProducts)`, `computeChecklistStats(groups, checkedKeys)`, `toggleChecklistItem(key)`, `clearChecklistChecks()`, `renderChecklist()`, and `initChecklist()`.
- Group `simulation.optimal_split.store_groups` by `Store` -> `Aisle Category`:
  - Store header: `store_name`, `Manual` badge if `source_type === "manual"`, `branch_address || pickup_branch_name`, travel metadata (`formatTravelMeta(group)`), and Google Maps link (`Directions` via `safeHttpUrl(group.directions_url)` with `safeHttpUrl(group.maps_url)` fallback).
  - Inside each store, group `group.items` by `category` (resolving fallback from `compareProducts` if absent on the line item, `"Uncategorized"` last), ordered by canonical `AISLE_CATEGORIES`.
  - Each checklist row has deterministic key `${group.store_slug}:${line.sku_link_id || line.product_id}`, full-width touch button/control (`min-h-[48px]`, `data-checklist-key`), quantity + `product_name`, `sku_title` (pack size hint for aisle pickup), and `formatBrl(line.line_subtotal)`.
- Persist check state to `localStorage` (`"bh_scout_checklist_v1"`).
- Render checked vs. remaining item counts and BRL subtotals (`Checked: X/Y (R$ A) · Remaining: Z (R$ B)`) in `#checklist-counters` and toggle visual completion state immediately on tap without re-running `/api/cart/simulate`.

---

## 5. Acceptance Criteria (Mocked Pytest + Node DOM-Mock + Design Gate)

### Offline / Mocked Verification (`.venv/bin/pytest -v`, `-m 'not live'`, `tmp_path` SQLite)
1. **Database Migrations & `S1C-7`/`S1C-8` Persistence (`tests/test_database.py`)**:
   - Fresh `init_db()` creates `stores` with `min_order_pickup`, `min_order_delivery` (`atacadao == 250.0`, others `0.0`), `base_delivery_fee`, `free_delivery_above`, and `user_settings` with `transport_cost_per_km == 1.20`.
   - Legacy DB migration test: pre-`S1C-8` DB upgrades idempotently via `init_db()` twice, seeding `atacadao` `min_order_delivery = 250.0` while preserving all existing products/links/prices; subsequent `update_store_rules(..., min_order_delivery=0.0)` is NOT overwritten by another `init_db()`.
   - `get_watchlist_compare()` detects `has_pack_size_variance = True` for differing pack sizes (`500g` vs `250g`, or differing `unit_multiplier` `5.0` vs `2.0`), returns `False` for equivalent `5kg` vs `5000g`, and sets `best_unit_value_store_slug` & `is_best_unit_value` to the lowest `unit_price` store even when its package sticker price is higher.
2. **Store Rules, Settings, Landed Cost & UTF-8 BOM CSV API Tests (`tests/test_api.py`)**:
   - `GET /api/watchlist/compare` surfaces `has_pack_size_variance`, `best_unit_value_store_slug`, `is_best_unit_value`, `measurement_unit`, and `unit_multiplier`.
   - `GET /api/stores` and `PATCH /api/stores/{slug}/rules` persist rules (`422` on explicit `null` for `min_order_pickup`/`min_order_delivery` or negative values, `200` clearing `base_delivery_fee`/`free_delivery_above` with `null`, `404` on unknown slug), and expose rules on `GET /api/stores` and `GET /api/stores/sessions`.
   - `GET/PUT /api/settings` persists `transport_cost_per_km` (rejects negative or explicit `null` with `422`).
   - `POST /api/cart/simulate`:
     - Pickup mode with `include_transport_cost=True` vs `False`: verifies `transport_fee = round(route_km * transport_cost_per_km, 2)`, `extra_detour_cost`, `landed_total = items_subtotal + fee_total`, and shows `recommend_split` flipping to `False` when transport detour outweighs item savings.
     - Delivery mode: verifies `base_delivery_fee`, `free_delivery_above` waiver (`delivery_fee = 0.0`), `below_min_order = True` and `min_order_shortfall` against Atacadão R$ `250.00`, and landed-cost `best_single_store` / `savings_vs_best_single`.
   - `POST /api/cart/export-csv`:
     - Verifies `200`, `Content-Type` `text/csv; charset=utf-8`, `Content-Disposition` `attachment; filename="bh-grocery-scout-YYYY-MM-DD.csv"`, leading UTF-8 BOM (`b"\xef\xbb\xbf"` / `"\ufeff"`), exact 13 column headers, and proportional fee allocation where multi-item store lines reconcile `sum(allocated_fee_brl) == store_fee` and `sum(line_total_brl) == landed_total` to the exact centavo (e.g., 3 equal items splitting `R$ 10.00` fee -> `3.33`, `3.33`, `3.34`).
3. **Frontend UI, Checklist, Badges & Design Gate (`tests/test_frontend.py`, `design_audit_gate.py`, `node --check`)**:
   - `python3 .agents/hooks/design_audit_gate.py` exits `0` (zero native dropdown tags, zero `<datalist>`, zero `autocomplete="on"`, `--scout-*` tokens intact, Chart.js `.update('none')` preserved).
   - `tests/test_frontend.py` verifies every `<input>` in `frontend/index.html` carries `autocomplete="off"`, new badge/checklist CSS classes exist in `frontend/styles.css`, and static assets (`checklist.js`, etc.) serve HTTP `200`.
   - `node --check frontend/js/*.js` exits `0`.
   - Node DOM-mock tests in `tests/test_frontend.py` verify:
     - `renderCompareTable()` renders `Different Pack Size` and `Best Unit Value` badges on the lowest `unit_price` cell even when its sticker price is higher.
     - `renderCart()` renders `Pickup` vs `Delivery` selector, `Include Fuel/Transport Cost` toggle, landed totals, Atacadão R$ `250.00` min-order warning badge, and `"Export CSV"` action invoking `POST /api/cart/export-csv`.
     - `checklist.js` groups Split-Cart results by `Store (with address & Google Maps link) -> Aisle Category` in canonical order, toggles tap-to-check state persisted to `localStorage`, and updates checked vs. remaining count and BRL subtotal counters accurately.
     - `#home-settings-modal` submits `transport_cost_per_km` to `/api/settings` and `#store-rules-modal` submits store rules via `PATCH /api/stores/{slug}/rules`.
