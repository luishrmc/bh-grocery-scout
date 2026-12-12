---
name: backend-sqlite
description: SQLite WAL/busy_timeout lifecycle, DB_PATH isolation, asyncio.Lock concurrency, and atomic lowest-price upserts.
---

# Backend SQLite Protocol

1. Resolve `DB_PATH` from environment, falling back to `~/.local/share/bh-grocery-scout/grocery.db`.
2. In `get_connection()`, always set:
   - `PRAGMA foreign_keys = ON;`
   - `PRAGMA journal_mode = WAL;`
   - `PRAGMA busy_timeout = 5000;`
3. Never hold a SQLite write transaction open across `await httpx` network calls. Fetch concurrently first, then commit in a short synchronous block.
4. Guard scheduled and manual scrape runs with a shared `asyncio.Lock()` in `backend/scheduler.py`.
5. For `price_history`, `ON CONFLICT(sku_link_id, scraped_date) DO UPDATE` must conditionally update `price`, `unit_price`, `wholesale_price`, and `wholesale_min_qty` together when `excluded.in_stock = 1 AND (price_history.in_stock = 0 OR excluded.price <= price_history.price)`.
