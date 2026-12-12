# Module Digest: `tests`

## Sources
  - tests/__init__.py sha256=75a53f7d64d30e053ef3485b56b6ee90df5542d0187f0c01b8105da509a68396
  - tests/conftest.py sha256=481e3363259632f37c83c90a5e13ae457d248aff74896c02ab719fe853666156
  - tests/test_api.py sha256=ac14701cc0b573008f95ff7efbd76d75701fbca228561e0c00816ebe49386dec
  - tests/test_database.py sha256=12c4a3e0801fe9ab976df9bc757339b6941058196e84bbabd0bab0568b1ad682
  - tests/test_scheduler.py sha256=9122be886106dae89719b05c30369020d5518803220a410b758be64b8c48e0c0
  - tests/test_smoke.py sha256=d0a38a967afc3bac0545f04a628521b3d135d8cf6632f22a7c3a7e61f19c860e
  - tests/test_vtex_adapter.py sha256=1f5b37f89320a32a44f9cf83d9cdf7ba6551b5f97843e72d43047f67c57841dc
## Summary
- Offline suite passing (`70 passed, 4 deselected` via `addopts = "-m 'not live'"` in `pyproject.toml`):
  - `tests/test_api.py`: 13 passed (FastAPI `TestClient` `/api/health`, `/api/watchlist`, `/api/stores/sessions` incl. CEP-only `sales_channel` preservation, stale branch/region reset & branch location propagation, `/api/search` incl. TTL/LRU cache & session invalidation, `/api/watchlist/pin`, `/api/watchlist/compare`, `/api/products/{id}/history`, `/api/cart/simulate` incl. 4-store, wholesale & branch location, lifespan shared HTTP pool).
  - `tests/test_database.py`: 11 passed (SQLite WAL/FK/busy_timeout pragmas, idempotent store seeding, cascade deletes, atomic lowest-price upserts, `America/Sao_Paulo` local dates, sessions/watchlist helpers, `price_history` shelf-presence & `store_sessions` branch location migrations, composite indexes on fresh/legacy DBs, 30d window).
  - `tests/test_frontend.py`: 6 passed (design tokens, banned `<datalist>`/`autocomplete="on"`, static asset `200` serving, dynamic multi-store & wholesale hygiene/rendering, search `AbortController` cancellation).
  - `tests/test_scheduler.py`: 10 passed (`FakeStoreAdapter` at public seam, `asyncio.Lock` serialization/skip, no SQLite write lock across `await`, per-store batch concurrency & per-SKU fallback, partial error resilience, `POST /api/scrape/run` + lifespan, CLI `--help`/`seed`/`scrape`, wholesale tiers & branch location persistence).
  - `tests/test_smoke.py`: 1 passed (package imports).
  - `tests/test_vtex_adapter.py`: 29 passed, 4 `@pytest.mark.live` deselected (mocked `httpx.MockTransport` VTEX unit-price & multipack variants, pickup vs. delivery, `shippingEstimate` / `in_store_now`, branch resolution & location/Maps URL extraction, reroute backfill, error handling, Carrefour IS & recall fallback, Atacadão/Apoio presets & wholesale extraction/probing, `quote_pickup_batch` chunking/fallback & pooled CLI).
- `tests/conftest.py` provides `autouse=True` `isolated_db_path(tmp_path, monkeypatch)` overriding `DB_PATH` for every test.
