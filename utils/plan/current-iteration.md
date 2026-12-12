# Current Iteration (`iter-2026-12-12-05`)

- **Goal**: Execute **Phase 1B (`S1B-1`, `S1B-2`, `S1B-3`)** sequentially to build SQLite persistence (`backend/database.py`), Pydantic/FastAPI watchlist & session API (`backend/models.py`, `backend/main.py` on `127.0.0.1:8001`), and `asyncio.Lock()`-guarded `APScheduler` + CLI (`backend/scheduler.py`, `backend/cli.py`), plus the 3 Phase 1A scraper refinements.
- **Active Phase**: Phase 1B — Core Backend & Watchlist DB
- **Sequencing Gate**: Implement and test `S1B-1` -> `S1B-2` -> `S1B-3` in strict vertical order (`dev-tdd`). Do NOT create `frontend/` files (`Phase 1C`).

---

## 1. Phase 1A Scraper Refinements
1. **Consumer Storefront `public_url`**:
   - Add `public_url: str | None = None` to `PickupQuote` (and `CatalogCandidate` if helpful) in `backend/scrapers/base.py`.
   - Map `carrefourbrfood.vtexcommercestable.com.br` product URLs to `https://mercado.carrefour.com.br/...` for `public_url` while keeping `carrefourbrfood.vtexcommercestable.com.br` as the backend API host.
2. **Clean `pickup_branch_name` on `StoreSessionConfig` / `PickupQuote`**:
   - Persist and expose the winning simulation SLA's human-readable `pickup_branch_name` (e.g., `Supernosso Loja 56`, `HIPERMERCADO PAMPULHA`) in `store_sessions`.
3. **Carrefour `trade-policy/1` vs `trade-policy/2` Check**:
   - Verify whether `trade-policy/1` alongside `trade-policy/2` surfaces additional 5kg rice SKUs at `HIPERMERCADO PAMPULHA` without breaking `pickup-in-point` availability, and document findings in `utils/memory/known-issues.md` (`KI-002`).

---

## 2. Slice `S1B-1`: SQLite Schema & Atomic Upsert (`backend/database.py`)
- **Invariants (`ADR-001`, `ADR-003`)**:
  - Resolve `DB_PATH` from `os.environ.get("DB_PATH")` (default `~/.local/share/bh-grocery-scout/grocery.db`), creating parent directories automatically.
  - Enable `PRAGMA foreign_keys = ON`, `PRAGMA journal_mode = WAL`, and `PRAGMA busy_timeout = 5000` on every connection.
  - Never hold SQLite write transactions open across `await httpx` network calls.
  - Use `America/Sao_Paulo` local dates (`YYYY-MM-DD`) for `scraped_date`.
- **Tables**:
  - `stores` (`id`, `slug` UNIQUE, `name`, `base_url`, `adapter_type`, `created_at`) — seed `carrefour` and `supernosso`.
  - `store_sessions` (`id`, `store_id` FK -> `stores.id` UNIQUE, `cep`, `pickup_point_id`, `pickup_branch_name`, `seller_id`, `sales_channel`, `region_id`, `cookies_json`, `user_agent`, `updated_at`).
  - `products` (`id`, `name`, `target_query`, `unit_type`, `created_at`).
  - `sku_links` (`id`, `product_id` FK -> `products.id` ON DELETE CASCADE, `store_id` FK -> `stores.id`, `sku_id`, `seller_id`, `title`, `public_url`, `measurement_unit`, `unit_multiplier`, UNIQUE(`store_id`, `sku_id`)).
  - `price_history` (`id`, `sku_link_id` FK -> `sku_links.id` ON DELETE CASCADE, `scraped_date`, `in_stock`, `price`, `list_price`, `unit_price`, `unit_type`, `wholesale_price`, `wholesale_min_qty`, `updated_at`, UNIQUE(`sku_link_id`, `scraped_date`)).
- **Atomic Lowest-Price `UPSERT` (`upsert_price_history`)**:
  - On `(sku_link_id, scraped_date)` conflict, update `price`, `list_price`, `unit_price`, `unit_type`, `wholesale_price`, `wholesale_min_qty`, `in_stock`, `updated_at` together **only when** `excluded.in_stock = 1 AND (price_history.in_stock = 0 OR excluded.price <= price_history.price)`.
- **Tests (`tests/conftest.py`, `tests/test_database.py`)**:
  - `tests/conftest.py` overrides `DB_PATH` with `tmp_path / "test_grocery.db"`.
  - Verify WAL mode, `foreign_keys = ON`, `busy_timeout = 5000`, intra-day lowest-price preservation, out-of-stock non-overwrite, and `America/Sao_Paulo` `scraped_date`.

---

## 3. Slice `S1B-2`: Pydantic Models & FastAPI Watchlist API (`backend/models.py`, `backend/main.py`)
- **Public Seam**:
  - `GET /api/health` -> `{"status": "ok", "db_path": ..., "stores": [...]}`
  - `GET /api/watchlist` -> list of products with linked `sku_links` and latest `price_history` quote.
  - `POST /api/watchlist` -> create a watchlist product (optionally with initial `sku_links` or `target_query`).
  - `DELETE /api/watchlist/{product_id}` -> delete product + cascaded `sku_links` / `price_history` (404 if missing).
  - `GET /api/stores/sessions` -> list store sessions (`cep`, `pickup_point_id`, `pickup_branch_name`, `sales_channel`, etc.).
  - `PUT /api/stores/sessions/{store_slug}` -> update/resolve Click & Collect session config for a store.
- **Tests (`tests/test_api.py`)**:
  - FastAPI `TestClient` + `tmp_path` DB tests verifying health, watchlist CRUD + 404/422 handling, and `store_sessions` GET/PUT persistence.

---

## 4. Slice `S1B-3`: Scrape Orchestrator, APScheduler & CLI (`backend/scheduler.py`, `backend/cli.py`, `POST /api/scrape/run`)
- **Public Seam**:
  - `backend/scheduler.py`:
    - Shared `asyncio.Lock()` (`SCRAPE_LOCK`) guarding `run_watchlist_scrape(...)`.
    - Fetch `sku_links` + `store_sessions` from SQLite -> close/release read connection -> `await` `VtexAdapter.quote_pickup(...)` over HTTP (zero open SQLite write transactions during `await httpx`) -> atomically commit each quote via `upsert_price_history`.
    - `APScheduler` (`AsyncIOScheduler`) configured with 2x/day cron/interval job inside FastAPI `lifespan`.
  - `POST /api/scrape/run` in `backend/main.py`: triggers `run_watchlist_scrape` (returns summary counts: `scraped`, `in_stock`, `errors`, `skipped_locked`).
  - `backend/cli.py`: `python -m backend.cli scrape` (plus optional `python -m backend.cli seed "arroz 5kg" --cep 31270110` if helpful) entrypoint.
- **Tests (`tests/test_scheduler.py`)**:
  - Mocked `VtexAdapter` (`httpx.MockTransport` / fake `StoreAdapter` at public seam) + `tmp_path` DB verifying `asyncio.Lock()` serialization, atomic per-SKU commits, `POST /api/scrape/run`, and `python -m backend.cli scrape` exit code `0`.
