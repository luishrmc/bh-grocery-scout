# Module Digest: `backend`

## Sources
  - backend/__init__.py sha256=af5a788c33733e5e3e5a0a8e1dd424738abc6a99d0eb9c998e1336896ee76a8d
## Summary
- `backend/database.py`: SQLite persistence layer (`get_db_path`, `get_db` / `get_connection`, `init_db`, `local_today` in `America/Sao_Paulo`, `upsert_price_history`, and store/session/watchlist helpers) with `PRAGMA foreign_keys = ON`, `PRAGMA journal_mode = WAL`, `PRAGMA busy_timeout = 5000`, default `carrefour`/`supernosso` store seeds, and atomic daily lowest-price upserts (`excluded.in_stock = 1 AND (price_history.in_stock = 0 OR excluded.price <= price_history.price)`).
- `backend/models.py`: Pydantic v2 schemas for health (`StoreSummary`, `HealthResponse`), watchlist (`ProductCreate`, `SkuLinkCreate`, `ProductResponse`, `SkuLinkResponse`, `PriceQuoteResponse`), store sessions (`StoreSessionUpdate`, `StoreSessionResponse` with `pickup_branch_name`), and scrape summaries (`ScrapeRunResponse`).
- `backend/main.py`: FastAPI app with `lifespan` calling `init_db()` + `start_scheduler()` / `stop_scheduler()` and routes `GET /api/health`, `GET /api/watchlist`, `POST /api/watchlist`, `DELETE /api/watchlist/{product_id}`, `GET /api/stores/sessions`, `PUT /api/stores/sessions/{store_slug}`, and `POST /api/scrape/run`.
- `backend/scheduler.py`: Shared `SCRAPE_LOCK = asyncio.Lock()` guarding `run_watchlist_scrape(adapter_factory=None, skip_if_locked=False)` (reads `sku_links` + `store_sessions`, closes DB before any `await` HTTP call, resolves missing sessions, quotes concurrently, commits each quote atomically via `upsert_price_history`) and `APScheduler` (`AsyncIOScheduler` 2x/day `America/Sao_Paulo` cron at 08:00/18:00 via `start_scheduler()` / `stop_scheduler()`).
- `backend/cli.py`: CLI entrypoint (`python -m backend.cli scrape [--skip-if-locked]` and `python -m backend.cli seed <query> --cep <cep>`).
