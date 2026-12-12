# Module Digest: `tests`

## Sources
  - tests/__init__.py sha256=75a53f7d64d30e053ef3485b56b6ee90df5542d0187f0c01b8105da509a68396
  - tests/conftest.py sha256=481e3363259632f37c83c90a5e13ae457d248aff74896c02ab719fe853666156
  - tests/test_api.py sha256=15433757de25328be02a25eadd57755b6458473280a6202b5bd103922972bc54
  - tests/test_database.py sha256=54461b40aca36da6451277eb3edaa6f4557801245aa40e1b86590992d8501729
  - tests/test_frontend.py sha256=d33574261585c73fd599a8360dc4c675279a754273fe5bb70de213f752b911c1
  - tests/test_scheduler.py sha256=6f2bea847e308eff661a33f4b2676a889c8e56afb801d5e5a9e6c63eef42fc4f
  - tests/test_smoke.py sha256=d0a38a967afc3bac0545f04a628521b3d135d8cf6632f22a7c3a7e61f19c860e
  - tests/test_vtex_adapter.py sha256=1f5b37f89320a32a44f9cf7ba6551b5f97843e72d43047f67c57841dc
## Summary
- Offline suite passing (`99 passed, 4 deselected` via `addopts = "-m 'not live'"` in `pyproject.toml`):
  - `tests/test_api.py`: 23 passed (FastAPI `TestClient` `/api/health`, `/api/watchlist` + `PATCH /api/watchlist/{id}`, `/api/stores/sessions`, `/api/search` + cache invalidation, `/api/watchlist/pin`, `/api/watchlist/compare`, `/api/products/{id}/history`, `/api/cart/simulate` incl. 4-store/wholesale/detour/landed-cost math, `/api/cart/export-csv` UTF-8 BOM & centavo reconciliation, `/api/grocery-list`, `/api/settings`, `/api/stores`, `PATCH /api/stores/{slug}/rules`, `/api/stores/manual`, `/api/watchlist/manual-price`, travel geometry/loop solver, lifespan pool).
  - `tests/test_database.py`: 20 passed (SQLite WAL/FK/busy_timeout pragmas, store seeding, cascade deletes, atomic lowest-price upserts, `America/Sao_Paulo` local dates, sessions/watchlist/30d compare, branch location, Expand-Contract `products.category` + `grocery_list` + `stores.source_type` + store rules + `user_settings.transport_cost_per_km` migrations, composite indexes, `create_manual_store`, `log_manual_price`, `price_age_days`, `has_pack_size_variance`, `best_unit_value_store_slug`).
  - `tests/test_frontend.py`: 15 passed (design tokens, banned `<datalist>`/`autocomplete="on"`/native `<select>` hygiene, static asset `200` serving, dynamic multi-store & wholesale rendering, `AbortController`, Node DOM-mock tests for `ui-select.js`, `search.js`, `grocery-list.js`, S1C-6 travel/detour/manual/stale badges & modals, and S1C-7/S1C-8 pack-size/unit-value badges, checklist, fulfillment/store-rules modals & CSV export).
  - `tests/test_scheduler.py`: 11 passed (`FakeStoreAdapter`, `asyncio.Lock`, no SQLite write lock across `await`, per-store batch concurrency & fallback, partial error resilience, `POST /api/scrape/run`, CLI, wholesale & branch persistence, manual store skip).
  - `tests/test_smoke.py`: 1 passed (package imports).
  - `tests/test_vtex_adapter.py`: 29 passed, 4 `@pytest.mark.live` deselected (mocked `httpx.MockTransport` VTEX unit-price & multipack variants, pickup vs. delivery, `shippingEstimate` / `in_store_now`, branch resolution & location/Maps URL extraction, reroute backfill, Carrefour IS & recall fallback, Atacadão/Apoio presets & wholesale extraction/probing, `quote_pickup_batch` chunking/fallback & pooled CLI).
- `tests/conftest.py` provides `autouse=True` `isolated_db_path(tmp_path, monkeypatch)` overriding `DB_PATH` for every test.
