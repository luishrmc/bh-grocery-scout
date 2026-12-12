# Module Digest: `tests`

## Sources
  - tests/__init__.py sha256=75a53f7d64d30e053ef3485b56b6ee90df5542d0187f0c01b8105da509a68396
  - tests/conftest.py sha256=481e3363259632f37c83c90a5e13ae457d248aff74896c02ab719fe853666156
  - tests/test_api.py sha256=d2bf183560650452eff4e73ee7a330f2746c7fe5f51a04c84efa580c3fb75c35
  - tests/test_database.py sha256=1fec71a46ab8dd543bc18d4c5635a9d08cd67a28ae33cdd139bf5fad0b21fce2
  - tests/test_scheduler.py sha256=20ef57228c2671878adb5520c79328e51aa724536c9f14c31df926458bd569a9
  - tests/test_smoke.py sha256=d0a38a967afc3bac0545f04a628521b3d135d8cf6632f22a7c3a7e61f19c860e
  - tests/test_vtex_adapter.py sha256=7f7cfde2062a82b59b6597873a9a6ac3bce3d2eb5cb388698e8da8ccceae35f9
## Summary
- Offline suite passing (`57 passed, 4 deselected` via `addopts = "-m 'not live'"` in `pyproject.toml`):
  - `tests/test_api.py`: 10 passed (FastAPI `TestClient` `/api/health`, `/api/watchlist`, `/api/stores/sessions` including CEP-only `sales_channel` preservation and stale branch/region reset, `/api/search`, `/api/watchlist/pin`, `/api/watchlist/compare`, `/api/products/{id}/history`, `/api/cart/simulate` incl. 4-store & wholesale split-cart).
  - `tests/test_database.py`: 9 passed (SQLite WAL/FK/busy_timeout pragmas, idempotent store seeding, cascade deletes, atomic lowest-price upserts, `America/Sao_Paulo` local dates, sessions/watchlist helpers, `price_history` shelf-presence migration, 30d window).
  - `tests/test_frontend.py`: 5 passed (design tokens, banned `<datalist>`/`autocomplete="on"`, static asset `200` serving, dynamic multi-store & wholesale hygiene/rendering).
  - `tests/test_scheduler.py`: 7 passed (`FakeStoreAdapter` at public seam, `asyncio.Lock` serialization/skip, no SQLite write lock across `await`, partial error resilience, `POST /api/scrape/run` + lifespan, CLI `--help`/`seed`/`scrape`, wholesale tier persistence).
  - `tests/test_smoke.py`: 1 passed (package imports).
  - `tests/test_vtex_adapter.py`: 25 passed, 4 `@pytest.mark.live` deselected (mocked `httpx.MockTransport` VTEX unit-price & multipack variants, pickup vs. delivery, `shippingEstimate` / `in_store_now`, branch resolution, error handling, Carrefour IS & recall fallback, Atacadão/Apoio presets & wholesale extraction/probing).
- `tests/conftest.py` provides `autouse=True` `isolated_db_path(tmp_path, monkeypatch)` overriding `DB_PATH` for every test.
