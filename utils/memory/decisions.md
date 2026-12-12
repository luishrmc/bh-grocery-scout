# Architectural Decisions (`bh-grocery-scout`)

## ADR-001: SQLite WAL, Concurrency Guards & Path Isolation
- **Context**: `APScheduler`, `POST /api/scrape/run`, and `python -m backend.cli scrape` can overlap with UI writes.
- **Decision**: Resolve `DB_PATH` from env (default `~/.local/share/bh-grocery-scout/grocery.db`), enable `PRAGMA foreign_keys = ON`, `PRAGMA journal_mode = WAL`, and `PRAGMA busy_timeout = 5000`. Guard scrapes with a shared `asyncio.Lock()`, never hold SQLite write transactions open across `await httpx` calls, and override `DB_PATH` with `tmp_path` in `tests/conftest.py`.

## ADR-002: VTEX Click & Collect (`pickup-in-point`) Simulation
- **Context**: VTEX catalog search defaults to home-delivery sellers, which can differ in price and stock from Belo Horizonte in-store pickup.
- **Decision**: Separate catalog discovery from pickup verification (`POST /api/checkout/pub/orderForms/simulation` with `"selectedDeliveryChannel": "pickup-in-point"`). Cache `cep`, `pickup_point_id`, `seller_id`, `sales_channel`, and cookies in `store_sessions`.

## ADR-003: Atomic Daily Lowest-Price Upsert
- **Context**: Scraping 2x/day must preserve intra-day flash lows without leaving `unit_price` or `wholesale_*` columns out of sync.
- **Decision**: On `(sku_link_id, scraped_date)` conflict, conditionally update `price`, `unit_price`, `wholesale_price`, and `wholesale_min_qty` together only when `excluded.in_stock = 1 AND (price_history.in_stock = 0 OR excluded.price <= price_history.price)`.

## ADR-004: Zero-Build Frontend & Port `8001`
- **Context**: `habit-tracking` occupies `127.0.0.1:8000` and proves zero-build ES modules + Tailwind CDN + Chart.js 4.4.7 keeps container RSS ~61 MB.
- **Decision**: Bind `bh-grocery-scout` to `127.0.0.1:8001`, serve `frontend/` via FastAPI `StaticFiles`, use relative `/api/...` calls, and update Chart.js in place via `chart.update('none')`.

## ADR-005: Unified `.agents/` Harness & Live-Test Isolation
- **Context**: Avoid `.gemini/` vs `.agents/` drift and prevent `Stop` / `pre-commit` hooks from firing live HTTP requests at stores.
- **Decision**: Consolidate all agents, skills, and hooks under `.agents/`, configure `pyproject.toml` with `addopts = "-m 'not live'"`, and require `@pytest.mark.live` on any live store probe.

## ADR-006: `StoreAdapter` Public Seam & `httpx.MockTransport` Injection
- **Context**: `VtexAdapter` (Carrefour, Supernosso, Apoio Mineiro) and future `VerdemarAdapter` share identical caller needs (session resolution, catalog search, `pickup-in-point` quote, and unit-price normalization) and must be testable offline without monkeypatching private HTTP helpers.
- **Decision**: Define `StoreAdapter` in `backend/scrapers/base.py` as the sole public async seam returning normalized DTOs (`StoreSessionConfig`, `CatalogCandidate`, `PickupQuote`), inject `httpx.AsyncClient` via constructor for `httpx.MockTransport` offline testing, and encapsulate VTEX `pickup-in-point` parsing and unit-price normalization (`R$/kg`, `R$/L`, `R$/un`) behind the adapter boundary.
