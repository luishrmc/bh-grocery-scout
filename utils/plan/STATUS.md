# Project Status (`bh-grocery-scout`)

- **Active Phase**: **`S1C-4` Performance & Batching Complete (`iter-2026-12-12-10`)** — Ready for **Phase 1D (`S1D-1` Docker Packaging on `127.0.0.1:8001`)**
- **Completed**:
  - **UI & Branch Location Metadata (`iter-2026-12-12-09`)**: Fixed `CEP undefined`, enriched `store_sessions` with `branch_address`, `branch_neighborhood`, `latitude`, `longitude`, and `maps_url`, and documented EPA/Mineirão/Villefort/Daki probe exclusions (`KI-006`).
  - **`S1C-4` Batching, Pooling & Caching (`iter-2026-12-12-10`)**: Implemented `quote_pickup_batch` (15-SKU chunks), lifespan `httpx.AsyncClient` pool (`40/20` limits, `_StatelessCookieJar`), 5-min `/api/search` TTL cache + `AbortController`, concurrent store-batched `run_watchlist_scrape()`, and SQLite composite indexes (`70 passed, 4 deselected` offline; live 4-store `"arroz 5kg"` CLI probe cut from `60.87s` to `7.35s`).
- **Next Action**:
  - Proceed to **Phase 1D (`S1D-1`)**: Containerize FastAPI + `frontend/` (`python:3.12-slim`, `/data/grocery.db` persistent volume, `127.0.0.1:8001`), followed by `S2-2` (Verdemar).
