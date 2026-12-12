# Module Digest: `tests`

## Sources
  - tests/__init__.py sha256=75a53f7d64d30e053ef3485b56b6ee90df5542d0187f0c01b8105da509a68396
  - tests/conftest.py sha256=481e3363259632f37c83c90a5e13ae457d248aff74896c02ab719fe853666156
  - tests/test_api.py sha256=9526885d913529f674d44fd5aaa252dec5a101d8d3a518f3cf158e0444d13986
  - tests/test_database.py sha256=28acf299935381f3f93f7f26e877ffad4a3a0cb91a7d33802e38540c492605a6
  - tests/test_scheduler.py sha256=45621ee6ed784fd760a3080dd71f17162e72d09ac9f31780f9dcad0b891aeee6
  - tests/test_smoke.py sha256=d0a38a967afc3bac0545f04a628521b3d135d8cf6632f22a7c3a7e61f19c860e
  - tests/test_vtex_adapter.py sha256=ea29f367395c7dc571d4cbc911af9dda9e789b35f5ab330346949270dc7aa012
## Summary
- Offline suite passing (`48 passed, 2 deselected` via `addopts = "-m 'not live'"` in `pyproject.toml`):
  - `tests/test_api.py`: 9 passed (FastAPI `TestClient` `/api/health`, `/api/watchlist`, `/api/stores/sessions` including CEP-only `sales_channel` preservation and stale branch/region reset on CEP/pickup change, `/api/search`, `/api/watchlist/pin`, `/api/watchlist/compare`, `/api/products/{id}/history`, `/api/cart/simulate`).
  - `tests/test_database.py`: 8 passed (SQLite WAL/FK/busy_timeout pragmas, cascade deletes, atomic lowest-price upserts, `America/Sao_Paulo` local dates, sessions/watchlist helpers, `price_history` shelf-presence migration, 30d window).
  - `tests/test_frontend.py`: 3 passed (design tokens, banned `<datalist>`/`autocomplete="on"`, static asset `200` serving).
  - `tests/test_scheduler.py`: 6 passed (`FakeStoreAdapter` at public seam, `asyncio.Lock` serialization/skip, no SQLite write lock across `await`, partial error resilience, `POST /api/scrape/run` + lifespan, CLI `--help`/`seed`/`scrape`).
  - `tests/test_smoke.py`: 1 passed (package imports).
  - `tests/test_vtex_adapter.py`: 21 passed, 2 `@pytest.mark.live` deselected (mocked `httpx.MockTransport` VTEX unit-price & multipack variants, pickup vs. delivery, `shippingEstimate` / `in_store_now` shelf presence, branch resolution, error handling, Carrefour IS & recall fallback).
- `tests/conftest.py` provides `autouse=True` `isolated_db_path(tmp_path, monkeypatch)` overriding `DB_PATH` for every test.
