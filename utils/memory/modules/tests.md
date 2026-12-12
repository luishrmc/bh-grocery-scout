# Module Digest: `tests`

## Sources
  - tests/__init__.py sha256=75a53f7d64d30e053ef3485b56b6ee90df5542d0187f0c01b8105da509a68396
  - tests/conftest.py sha256=481e3363259632f37c83c90a5e13ae457d248aff74896c02ab719fe853666156
  - tests/test_api.py sha256=465ea49a7ae98e42f87c8e4b7de6e349998e6a0410c6cb5b274673578deb590c
  - tests/test_database.py sha256=5e3a862f00302a8826ea8d66803b1caa64887827341de583406df880c219a070
  - tests/test_scheduler.py sha256=45621ee6ed784fd760a3080dd71f17162e72d09ac9f31780f9dcad0b891aeee6
  - tests/test_smoke.py sha256=d0a38a967afc3bac0545f04a628521b3d135d8cf6632f22a7c3a7e61f19c860e
  - tests/test_vtex_adapter.py sha256=12a1470cb4bd081f66ad789ff1abfab7e9eaa40eacb188283c59914236656d36
## Summary
- Offline suite passing (`36 passed, 2 deselected` via `addopts = "-m 'not live'"` in `pyproject.toml`):
  - `tests/test_api.py`: 4 passed (FastAPI `TestClient` `/api/health`, `/api/watchlist`, `/api/stores/sessions`).
  - `tests/test_database.py`: 6 passed (SQLite WAL/FK/busy_timeout pragmas, cascade deletes, atomic lowest-price upserts, `America/Sao_Paulo` local dates, sessions/watchlist helpers).
  - `tests/test_scheduler.py`: 6 passed (`FakeStoreAdapter` at public seam, `asyncio.Lock` serialization/skip, no SQLite write lock across `await`, partial error resilience, `POST /api/scrape/run` + lifespan, CLI `--help`/`seed`/`scrape`).
  - `tests/test_smoke.py`: 1 passed (package imports).
  - `tests/test_vtex_adapter.py`: 19 passed, 2 `@pytest.mark.live` deselected (mocked `httpx.MockTransport` VTEX unit-price, pickup vs. delivery, branch resolution, error handling, Carrefour IS & recall fallback).
- `tests/conftest.py` provides `autouse=True` `isolated_db_path(tmp_path, monkeypatch)` overriding `DB_PATH` for every test.
