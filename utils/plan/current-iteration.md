# Current Iteration (`iter-2026-12-12-10`)

- **Goal (`S1C-4` — Latency, Batch Simulation, Connection Pooling, Caching & Cancellation)**:
  1. **Batch VTEX Simulation & Connection Pooling**:
     - Add `StoreAdapter.quote_pickup_batch(candidates, session, quantity=1)` default fallback and `VtexAdapter.quote_pickup_batch(candidates, session, quantity=1)` chunking up to `15` SKUs per `POST /api/checkout/pub/orderForms/simulation`, mapping `items` + `logisticsInfo` back by `itemIndex` (preserving `pickup-in-point`, `shipping_estimate`, `in_store_now`, `wholesale_price`/`wholesale_min_qty`, session reroute/backfill, and safe single-SKU fallback on partial/mismatched batch responses).
     - Manage a shared stateless `httpx.AsyncClient` pool (`limits=httpx.Limits(max_connections=40, max_keepalive_connections=20)`) inside `backend/main.py` `lifespan` and inject it into `VtexAdapter` via `get_adapter_factory()`.
     - Safely parallelize `VtexAdapter.search_catalog` fallback queries (e.g., Carrefour `KI-003` regional/un-regioned fallbacks).
     - Update `VtexAdapter` CLI (`_run_cli`) to share a pooled `httpx.AsyncClient`, run stores concurrently, and call `quote_pickup_batch`.
  2. **Short-TTL Search Cache & Frontend `AbortController`**:
     - Add a bounded in-memory LRU+TTL cache on `app.state.search_cache` in `backend/main.py` (5-minute TTL = `300.0s`, max `64` entries, keyed by `(cep, normalized_query, stores_tuple)`, bypassed when `refresh=true`) so toggling `in_store_only` or repeating queries returns immediately.
     - Add `AbortSignal` forwarding in `frontend/js/api.js` (`apiFetch` and `searchProducts`) and `AbortController` request cancellation in `frontend/js/search.js` so starting a new search or toggling store filters aborts any in-flight `/api/search` request without displaying an error banner or error toast on `AbortError`.
  3. **Concurrent Store-Batched Watchlist Scraping & SQLite Composite Indexes**:
     - Update `run_watchlist_scrape()` in `backend/scheduler.py` to group active `sku_links` by `store_slug`, execute stores concurrently via `asyncio.gather()`, and quote each store's SKUs via `quote_pickup_batch` (with zero SQLite write locks held across `await httpx`) before short synchronous SQLite upsert commits.
     - Add composite indexes on `price_history(sku_link_id, in_stock, scraped_date)` and `sku_links(product_id, store_id)` in `backend/database.py`.
- **Active Phase**: `S1C-4` Latency & Concurrency Optimization (`iter-2026-12-12-10`)
- **Invariants**: `ADR-001`, `ADR-002`, `ADR-003`, `ADR-004`, `ADR-005`, `ADR-006`
- **Dispatch Topology (Parallelizable After Contract Freeze)**:
  - **`backend-agent`** (Sections 1, 2.1, 3):
    - Code: `backend/scrapers/base.py`, `backend/scrapers/vtex.py`, `backend/database.py`, `backend/scheduler.py`, `backend/main.py`.
    - Tests: `tests/test_vtex_adapter.py`, `tests/test_database.py`, `tests/test_api.py`, `tests/test_scheduler.py`.
    - Docs: `utils/memory/modules/backend.md`, `utils/memory/modules/scrapers.md`.
  - **`frontend-agent`** (Section 2.2, parallel with `backend-agent`):
    - Code: `frontend/js/api.js`, `frontend/js/search.js`.
    - Tests: `tests/test_frontend.py`.
    - Docs: `utils/memory/modules/frontend.md`.
  - **`test-runner-agent`** (after both complete):
    - Run `.venv/bin/pytest -v`, `python3 .agents/hooks/design_audit_gate.py`, and `node --check frontend/js/*.js`.
  - **`critic-agent`** (final read-only gate):
    - Two-axis Spec + Standards adversarial review (`APPROVE` / `REJECT` JSON).
- **File Ownership Guard**: `backend-agent` must NOT edit `frontend/**` or `tests/test_frontend*.py`. `frontend-agent` must NOT edit `backend/**` or non-frontend `tests/test_*.py`.

---

## 1. Batch VTEX Simulation, Catalog Parallelism & HTTP Connection Pooling (`backend/scrapers/base.py`, `backend/scrapers/vtex.py`, `backend/main.py`)

### 1.1 `StoreAdapter.quote_pickup_batch` Seam & Safe Adapter Dispatch (`backend/scrapers/base.py`)
- Add `import asyncio` to `backend/scrapers/base.py`.
- Extend `StoreAdapter` (`@runtime_checkable class StoreAdapter(Protocol)`) with a concrete default fallback method:
  ```python
  async def quote_pickup_batch(
      self,
      candidates: list[CatalogCandidate],
      session: StoreSessionConfig,
      quantity: int = 1,
  ) -> list[PickupQuote]:
      """Default fallback quoting candidates concurrently via quote_pickup."""
      if not candidates:
          return []
      sem = asyncio.Semaphore(5)

      async def _quote_one(cand: CatalogCandidate) -> PickupQuote:
          async with sem:
              if quantity == 1:
                  return await self.quote_pickup(cand, session)
              return await self.quote_pickup(cand, session, quantity=quantity)

      return list(await asyncio.gather(*(_quote_one(cand) for cand in candidates)))
  ```
  - **Backward-Compatibility Note**: Existing duck-typed test adapters (`TrackingAdapter`, `FakeAdapter`, `FourStoreAdapter`, `LocationFakeAdapter`, `FakeStoreAdapter`) do not inherit `StoreAdapter`, and some omit `quantity` from `quote_pickup(candidate, session)`. Checking `if quantity == 1:` avoids `TypeError` on 2-arg test fakes.
- Export shared caller helper `invoke_quote_pickup_batch` in `backend/scrapers/base.py` so `backend/main.py` and `backend/scheduler.py` never duplicate duck-typed dispatch logic:
  ```python
  async def invoke_quote_pickup_batch(
      adapter: StoreAdapter,
      candidates: list[CatalogCandidate],
      session: StoreSessionConfig,
      quantity: int = 1,
  ) -> list[PickupQuote]:
      """Call adapter.quote_pickup_batch if defined, else fall back to StoreAdapter.quote_pickup_batch."""
      if not candidates:
          return []
      batch_fn = getattr(adapter, "quote_pickup_batch", None)
      if callable(batch_fn):
          if quantity == 1:
              return await batch_fn(candidates, session)
          return await batch_fn(candidates, session, quantity=quantity)
      return await StoreAdapter.quote_pickup_batch(
          adapter, candidates, session, quantity=quantity
      )
  ```

### 1.2 `VtexAdapter.quote_pickup_batch` (`backend/scrapers/vtex.py`)
- Define module constant `_BATCH_SIM_CHUNK_SIZE = 15`.
- Extract shared helper(s) inside `VtexAdapter` (e.g., `_filter_pickup_slas(sim_log, session)`, `_build_quote_from_sim_entry(...)`) used by **both** `quote_pickup` and `quote_pickup_batch` so `pickup-in-point` SLA selection, `shipping_estimate`, `in_store_now`, unpinned `pickup_point_id` / branch location reroute & backfill, price parsing, unit normalization, and wholesale extraction share one code path.
- **`VtexAdapter.quote_pickup_batch(self, candidates: list[CatalogCandidate], session: StoreSessionConfig, quantity: int = 1) -> list[PickupQuote]`**:
  1. If `not candidates`, return `[]`.
  2. Split `candidates` into sequential slices of at most `15` SKUs:
     `chunks = [candidates[i : i + _BATCH_SIM_CHUNK_SIZE] for i in range(0, len(candidates), _BATCH_SIM_CHUNK_SIZE)]`
  3. Execute chunks concurrently bounded by `asyncio.Semaphore(4)` (so multi-chunk watchlists complete fast without bursting a single origin).
  4. For each `chunk`:
     - Send ONE `POST /api/checkout/pub/orderForms/simulation` request (`params={"sc": session.sales_channel}`, `cookies=session.cookies`, `user_agent=session.user_agent`) with JSON body:
       ```python
       {
           "items": [
               {
                   "id": cand.sku_id,
                   "quantity": quantity,
                   "seller": cand.seller_id or session.seller_id,
               }
               for cand in chunk
           ],
           "postalCode": digits_cep,
           "country": "BRA",
       }
       ```
     - **Chunk-level HTTP/payload error fallback**: If `len(chunk) > 1` and the batch POST raises `StoreAdapterError`, fall back to `await asyncio.gather(*(self.quote_pickup(c, session, quantity=quantity) for c in chunk))` (bounded by `Semaphore(5)`) so a single malformed SKU never fails healthy SKUs in the chunk. If `len(chunk) == 1`, propagate `StoreAdapterError`.
     - **Mapping `items` + `logisticsInfo` by `itemIndex`**:
       - Parse `items = data.get("items") or []` and `logistics_info = data.get("logisticsInfo") or []`.
       - Build `logistics_by_index: dict[int, dict[str, Any]]`: for `pos, entry` in `enumerate(logistics_info)` (when `isinstance(entry, dict)`), key by `entry["itemIndex"]` when `"itemIndex"` is an `int` (not `bool`), else `pos`.
       - Build `items_by_req_idx` safely:
         - If response `items` entries carry integer `"requestIndex"`, key by `requestIndex`.
         - Otherwise, when `len(items) == len(chunk)`, pair positional `(resp_idx = req_idx, sim_item = items[req_idx])` ONLY if `isinstance(sim_item, dict)` and `str(sim_item.get("id") or "") == str(cand.sku_id)`.
         - If `items` is reordered (same length or subset, unambiguous `sku_id` match when `chunk` has unique `sku_id`s), map `resp_idx` -> `cand` ONLY when `str(sim_item.get("id") or "") == str(cand.sku_id)` AND `resp_idx in logistics_by_index`.
       - **Partial / Mismatched Fallback**: Any `cand` in `chunk` whose `sim_item` is missing, has a mismatched `id`, or lacks a matching `logistics_by_index[resp_idx]` (when `logistics_info` did not cover that `resp_idx`) is placed in a `fallback_indices` list and resolved via `await self.quote_pickup(cand, session, quantity=quantity)` (bounded by `Semaphore(5)`).
     - **Wholesale Preservation & Cross-Item Isolation**:
       - Always check item-scoped `sim_item.get("priceTables")`, `sim_item.get("priceTable")`, and `sim_item.get("priceTags")`.
       - Only pass cart-level `data.get("ratesAndBenefitsData")` / `data.get("priceTables")` into `_extract_wholesale_from_simulation` when `len(chunk) == 1` (or when `data` has no unscoped multi-item wholesale teasers/tables). If `len(chunk) > 1` and `data.get("ratesAndBenefitsData")` or `data.get("priceTables")` contains non-payment wholesale entries that cannot be tied unambiguously to a single `sim_item`, verify in-stock candidates via single-item `self.quote_pickup(cand, session, quantity=quantity)` so one item's wholesale teaser never leaks onto another item in the batch.
       - For any in-stock batched quote where `wholesale_price is None and quantity == 1`, invoke `await self._probe_wholesale_tier(cand, session, sim_item, price)` concurrently (bounded by `Semaphore(5)`). Carrefour/Supernosso (`probe_wholesale=False`, `wholesale_min_qty=None`) and Atacadão/Apoio items with `priceDefinition.reason is None` or `in_stock=False` immediately short-circuit with zero extra HTTP calls.
  5. Preserve exact input `candidates` ordering in the returned `list[PickupQuote]`.

### 1.3 Safe Parallelization of `VtexAdapter.search_catalog` Fallbacks (`backend/scrapers/vtex.py`)
- In `VtexAdapter.search_catalog` (`preset.use_intelligent_search` branch):
  1. Execute the primary regional query first:
     `candidates = await self._search_intelligent(clean_query, clean_query, session, is_count, region_id=session.region_id)`
  2. When `candidates is not None and len(candidates) < 3`:
     - Assemble eligible fallback coroutines in canonical order:
       1. If `pack_info is not None`: `self._search_intelligent(base_query, clean_query, session, is_count, region_id=session.region_id, pack_filter=target_pack)` (`regional_base`)
       2. If `preset.allow_unregioned_is_fallback and session.region_id`:
          - `self._search_intelligent(clean_query, clean_query, session, is_count, region_id=None)` (`national_exact`)
          - If `pack_info is not None`: `self._search_intelligent(base_query, clean_query, session, is_count, region_id=None, pack_filter=target_pack)` (`national_base`)
     - Run all eligible fallback coroutines concurrently via `await asyncio.gather(*fallback_coros, return_exceptions=True)`.
     - For each fallback result: if `isinstance(res, StoreAdapterError)`, skip it (do not fail the search when primary succeeded); if `isinstance(res, Exception)`, re-raise; if `res` is a non-empty list, merge in canonical order via `_merge_candidates(candidates, res)`.
     - Sort merged candidates by `-_relevance_score(clean_query, cand.title)` and return `candidates[:limit]`.
     - Preserves `KI-003` deduplication/order and `KI-005` (`allow_unregioned_is_fallback=False` sends zero un-regioned requests for Atacadão).

### 1.4 Concurrent Batch CLI (`_run_cli` in `backend/scrapers/vtex.py`)
- Update `_run_cli(query: str, cep: str, store: str, limit: int) -> int`:
  - Open ONE shared `httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT, headers=_DEFAULT_HEADERS, follow_redirects=True, limits=httpx.Limits(max_connections=40, max_keepalive_connections=20))`.
  - Run `_probe_store(slug, base_url, client)` concurrently for all selected `targets` via `asyncio.gather(...)`.
  - Inside `_probe_store`: construct `VtexAdapter(slug, base_url, client=client)`, call `resolve_pickup_session`, `search_catalog`, and `await adapter.quote_pickup_batch(candidates, session)` (instead of sequential per-SKU `quote_pickup`).
  - Buffer each store's output lines into a list/string and print in `targets` order after `asyncio.gather(...)` completes so stdout never interleaves across stores.

### 1.5 Lifespan-Managed Shared `httpx.AsyncClient` Pool (`backend/main.py`)
- Define `_StatelessCookieJar(http.cookiejar.CookieJar)` in `backend/main.py` (or a shared helper imported by `backend/scheduler.py`) overriding `extract_cookies(self, response, request)` as a no-op so the long-lived shared pool never leaks `Set-Cookie` (`vtex_segment` / `checkout.vtex.com`) across CEPs or grows unbounded while explicit per-session `Cookie` headers still work normally.
- Define `HTTP_POOL_LIMITS = httpx.Limits(max_connections=40, max_keepalive_connections=20)`.
- Capture `_BASE_SCHEDULER_ADAPTER_FACTORY = sched_mod._default_adapter_factory` at module import time.
- Update `lifespan(app_instance: FastAPI)`:
  - Startup:
    - `init_db()`
    - `http_client = httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT, headers=_DEFAULT_HEADERS, follow_redirects=True, limits=HTTP_POOL_LIMITS, cookies=_StatelessCookieJar())`
    - `app_instance.state.http_client = http_client`
    - `app_instance.state.search_cache = OrderedDict()`
    - `start_scheduler()`
  - Shutdown (`finally:`):
    - `stop_scheduler()`
    - Clear `app_instance.state.search_cache`
    - Reset `app_instance.state.http_client = None` and `await http_client.aclose()`
- Update `get_adapter_factory(request: Request) -> AdapterFactory`:
  - If `sched_mod._default_adapter_factory is not _BASE_SCHEDULER_ADAPTER_FACTORY`: return `sched_mod._default_adapter_factory` (preserves `monkeypatch.setattr(sched_mod, "_default_adapter_factory", ...)` in existing scheduler/API tests).
  - Read `http_client = getattr(request.app.state, "http_client", None)`.
  - Return `lambda store_slug, base_url: VtexAdapter(store_slug=store_slug, base_url=base_url, client=http_client)`.
- Update `trigger_scrape_run` (`POST /api/scrape/run`) to accept `adapter_factory: AdapterFactory = Depends(get_adapter_factory)` and forward it to `await run_watchlist_scrape(adapter_factory=adapter_factory, skip_if_locked=skip_if_locked)`.
- Update `_search_store` in `backend/main.py` to replace the per-SKU `asyncio.Semaphore(5)` `quote_pickup` loop with `quotes = await invoke_quote_pickup_batch(adapter, candidates, session)` and `zip(candidates, quotes)`.

---

## 2. Short-TTL Search Cache & Frontend `AbortController` (`backend/main.py`, `frontend/js/api.js`, `frontend/js/search.js`)

### 2.1 Bounded In-Memory `/api/search` TTL Cache (`backend/main.py`)
- **Constants & Types**:
  - `SEARCH_CACHE_TTL_SECONDS: float = 300.0` (5 minutes)
  - `SEARCH_CACHE_MAX_ENTRIES: int = 64`
  - `_SearchCacheKey = tuple[str, str, tuple[str, ...]]` -> `(normalized_cep, normalized_query, stores_tuple)`
    - `normalized_cep`: 8-digit string (`re.sub(r"\D", "", cep)`)
    - `normalized_query`: `re.sub(r"\s+", " ", clean_q).casefold()`
    - `stores_tuple`: `tuple(sorted(str(s["slug"]) for s in target_stores))` (normalizes store order and treats `stores=None` identically to passing all configured store slugs)
  - `@dataclass(slots=True) class _SearchCacheEntry`:
    - `created_at: float` (`time.monotonic()`)
    - `limit: int`
    - `results: list[SearchResultItem]` (unfiltered, sorted, pre-`in_store_only`)
    - `store_errors: list[SearchStoreError]`
- **Endpoint Signature (`GET /api/search`)**:
  - Add `request: Request` and `refresh: bool = Query(default=False)` to `search_products(...)`.
- **Cache Behavior**:
  - Obtain `cache: OrderedDict[_SearchCacheKey, _SearchCacheEntry]` from `request.app.state.search_cache` (lazily initialized if missing).
  - **Hit path** (only when `not refresh`):
    - Lookup `entry = cache.get(cache_key)`.
    - If `entry is not None` and `(time.monotonic() - entry.created_at) >= SEARCH_CACHE_TTL_SECONDS`: evict expired entry (`cache.pop(cache_key, None)`) and treat as miss.
    - If `entry is not None` and `entry.limit >= limit`:
      - `cache.move_to_end(cache_key)` (LRU update).
      - If `limit < entry.limit`, slice up to `limit` items per `store_slug` preserving order; else take `list(entry.results)`.
      - Filter `if in_store_only: filtered = [r for r in items if r.in_stock and r.in_store_now]` and re-sort with the same comparator.
      - Return `SearchResponse(query=clean_q, cep=normalized_cep, in_store_only=in_store_only, total=len(filtered), results=filtered, store_errors=list(entry.store_errors))` with zero calls to `adapter_factory`.
  - **Miss or `refresh=True` path**:
    - Run `_search_store` concurrently across `target_stores`, persist new/mutated `store_sessions` after `await` (`ADR-001`), sort full `all_results`.
    - Store in cache **only if** `all_results or not store_errors` (never poison the 5-minute cache on a total multi-store outage):
      - Prune expired entries first, then while `len(cache) >= SEARCH_CACHE_MAX_ENTRIES`: `cache.popitem(last=False)` (evicts LRU oldest).
      - Insert/overwrite `cache[cache_key] = _SearchCacheEntry(created_at=time.monotonic(), limit=limit, results=list(all_results), store_errors=list(store_errors))` and `cache.move_to_end(cache_key)`.
    - Apply `in_store_only` filter for the returned `SearchResponse`.
  - **Invalidation on Session Change**:
    - `put_store_session` (`PUT /api/stores/sessions/{store_slug}`) takes `request: Request` and clears `search_cache` after successfully updating `store_sessions` so changing CEP or pinning a different pickup branch never returns stale branch prices.

### 2.2 Frontend `AbortController` Cancellation (`frontend/js/api.js`, `frontend/js/search.js`)
- **`frontend/js/api.js`**:
  - Document and support `options.signal` (`AbortSignal`) in `apiFetch(path, options = {})` (forwarded directly to `fetch(path, { ...options, headers })`, allowing `AbortError` to propagate cleanly without wrapping in `ApiError`).
  - Update `searchProducts` signature cleanly (backward-compatible 2nd options arg):
    ```javascript
    export async function searchProducts(
        { q, cep = "31270110", stores = [], limit = 10, inStoreOnly = false, refresh = false },
        { signal } = {}
    ) {
        const params = new URLSearchParams();
        params.set("q", q);
        if (cep) params.set("cep", cep);
        if (Array.isArray(stores) && stores.length > 0) {
            params.set("stores", stores.join(","));
        }
        params.set("limit", String(limit));
        params.set("in_store_only", inStoreOnly ? "true" : "false");
        if (refresh) {
            params.set("refresh", "true");
        }
        return apiFetch(`/api/search?${params.toString()}`, signal ? { signal } : {});
    }
    ```
- **`frontend/js/search.js`**:
  - Maintain module state `let activeSearchController = null;` and `let activeSearchSeq = 0;`.
  - Export `abortActiveSearch()`:
    ```javascript
    export function abortActiveSearch() {
        if (activeSearchController) {
            activeSearchController.abort();
            activeSearchController = null;
        }
    }
    ```
  - Update `runSearch(query)`:
    1. Call `abortActiveSearch()` before creating a new `AbortController` (`activeSearchController = controller`) and incrementing `const requestSeq = ++activeSearchSeq;`.
    2. Do **not** lock `#search-submit-btn` (`disabled = true`) across the fetch so users can submit a refined query immediately to abort an in-flight search.
    3. Pass `{ signal: controller.signal }` to `searchProducts(...)`.
    4. After `await searchProducts(...)`: if `controller.signal.aborted || requestSeq !== activeSearchSeq`, return early without mutating state or calling `onSearchedCallback`.
    5. In `catch (err)`:
       - Detect cancellation via `const isAbort = err?.name === "AbortError" || controller.signal.aborted;`.
       - If `isAbort`: do **not** call `showToastCallback` and do **not** set `s.search.error`; if `requestSeq === activeSearchSeq`, reset `s.search.loading = false; s.search.error = null;`. Return without treating abort as failure.
       - If `!isAbort` and `requestSeq === activeSearchSeq`: record `s.search.loading = false; s.search.error = err.message; s.search.results = []; s.search.storeErrors = []; s.search.total = 0;`.
    6. In `finally`: if `activeSearchController === controller`, set `activeSearchController = null;`. Only call `renderSearchResults()` when `requestSeq === activeSearchSeq`.
  - Update store-filter interactions in `initSearch`:
    - `#search-store-pills` `click` (`data-store-reset` or `data-store-slug`): call `abortActiveSearch()`, update `s.search.selectedStores`, call `renderStorePills()`, and if `getState().search.query` is non-empty, call `await runSearch(getState().search.query)`.
    - `#search-in-store-only` `change`: update `s.search.inStoreOnly`, call `abortActiveSearch()`, and if `q` is non-empty, call `await runSearch(q)`.

---

## 3. Concurrent Store-Batched Watchlist Scraping & SQLite Composite Indexes (`backend/scheduler.py`, `backend/database.py`)

### 3.1 Store-Batched `run_watchlist_scrape()` (`backend/scheduler.py`)
- Capture `_BASE_DEFAULT_ADAPTER_FACTORY = _default_adapter_factory` at module import time.
- Inside `run_watchlist_scrape(adapter_factory: AdapterFactory | None = None, skip_if_locked: bool = False)` (under `SCRAPE_LOCK`, preserving `ADR-001`):
  1. **Short SQLite Read** (`with get_db() as conn:`): load `sku_links`, `session_rows`, `stores`, and close DB before any HTTP `await`.
  2. **Pooled Client Scope**: If `adapter_factory is None` and `_default_adapter_factory is _BASE_DEFAULT_ADAPTER_FACTORY`, open one `httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT, headers=_DEFAULT_HEADERS, follow_redirects=True, limits=httpx.Limits(max_connections=40, max_keepalive_connections=20), cookies=_StatelessCookieJar())` across HTTP steps 2–3 (`_resolve_missing_sessions` and batch quoting) and inject it into `VtexAdapter(..., client=pool_client)` so scheduled / CLI scrapes also reuse connections.
  3. **Group & Batch Per Store**:
     - Group eligible `sku_links` into `links_by_slug: dict[str, list[dict[str, Any]]]` (counting links whose store session failed resolution or is missing in `pre_errors`).
     - Define `async def _quote_store_batch(slug: str, store_links: list[dict[str, Any]]) -> list[tuple[int, PickupQuote | None]]`:
       - Build `candidates = [_candidate_from_link(link) for link in store_links]` and `link_ids = [int(link["id"]) for link in store_links]`.
       - If `callable(getattr(adapters[slug], "quote_pickup_batch", None))`:
         - Call `quotes = await invoke_quote_pickup_batch(adapters[slug], candidates, sessions_by_slug[slug])` inside `try ... except (StoreAdapterError, Exception)`.
         - On success with `len(quotes) == len(link_ids)`: return `list(zip(link_ids, quotes))`.
         - On exception (or length mismatch): log warning; if `len(store_links) == 1`, return `[(link_ids[0], None)]`; if `len(store_links) > 1`, fall back to bounded concurrent `_quote_single_link` (`asyncio.Semaphore(5)`) so one broken SKU does not drop healthy SKUs at that store.
       - Else (duck-typed adapter without `quote_pickup_batch`): execute `_quote_single_link` concurrently for `store_links` (bounded by `asyncio.Semaphore(5)`), preserving `FakeStoreAdapter` per-SKU error isolation and `SCRAPE_LOCK` tests.
     - Run all stores concurrently: `store_batches = await asyncio.gather(*(_quote_store_batch(slug, store_links) for slug, store_links in links_by_slug.items()))`.
  4. **Short SQLite Commits After All `await httpx` Calls**:
     - Persist any newly resolved or quote-mutated/backfilled `store_sessions` in a short `with get_db() as conn:` block.
     - Commit valid quotes in short synchronous SQLite `with get_db() as conn:` blocks (grouped per store or per quote, never across `await httpx`) via `upsert_price_history(...)`.

### 3.2 Composite SQLite Indexes (`backend/database.py`)
- Add the following composite index DDL statements to `_SCHEMA_SQL` in `backend/database.py` (idempotent on fresh and existing DBs via `init_db()`):
  ```sql
  CREATE INDEX IF NOT EXISTS idx_sku_links_product_store ON sku_links(product_id, store_id);
  CREATE INDEX IF NOT EXISTS idx_price_history_sku_stock_date ON price_history(sku_link_id, in_stock, scraped_date);
  ```
- Retain existing `idx_sku_links_product_id` and `idx_price_history_sku_date` so no legacy schema assertions break.

---

## 4. Acceptance Criteria (Mocked Pytest + Design Gate + Syntax Checks)

### Offline / Mocked Verification (`.venv/bin/pytest -v`, `-m 'not live'`, `tmp_path` SQLite)
1. **Batch VTEX Simulation, Catalog Parallelism & CLI (`tests/test_vtex_adapter.py`)**:
   - `StoreAdapter.quote_pickup_batch` fallback test: a minimal adapter implementing only `quote_pickup` (without `quote_pickup_batch`) quotes all candidates concurrently via `StoreAdapter.quote_pickup_batch` / `invoke_quote_pickup_batch`, preserving 2-arg `quote_pickup(cand, session)` compatibility.
   - `VtexAdapter.quote_pickup_batch` chunking & `itemIndex` mapping test: quoting 18 candidates issues exactly 2 `POST /api/checkout/pub/orderForms/simulation` requests (15 + 3 items), maps reordered/non-sequential `logisticsInfo[*].itemIndex` entries back to the right `sku_id`, preserves `pickup-in-point`, `shipping_estimate`, `in_store_now`, `wholesale_price`/`wholesale_min_qty`, and updates unpinned `session` branch location metadata.
   - Partial/mismatched batch fallback test: when `orderForms/simulation` returns fewer `items`, mismatched SKU `id`, missing `logisticsInfo` for an item, or multi-SKU HTTP 500 on a batch chunk, `VtexAdapter.quote_pickup_batch` falls back cleanly via single-SKU simulation for affected items without assigning wrong prices or leaking cross-item cart teasers.
   - `VtexAdapter.search_catalog` parallel fallback test: Carrefour `KI-003` fallbacks still return the exact merged/sorted candidate set and zero un-regioned requests are sent for Atacadão (`allow_unregioned_is_fallback=False`).
   - CLI `_run_cli` concurrency & batch test: mocking `httpx.AsyncClient` / `VtexAdapter`, verify `_run_cli(..., store="all")` executes stores concurrently and quotes candidates via `quote_pickup_batch`.
2. **Lifespan Connection Pool & Bounded `/api/search` TTL Cache (`tests/test_api.py`)**:
   - Lifespan pool test: entering `with TestClient(app)` initializes `app.state.http_client` as an `httpx.AsyncClient` with `max_connections=40` and `max_keepalive_connections=20` (and closes it on exit), and `get_adapter_factory()` injects that shared client into `VtexAdapter` when un-overridden.
   - Search TTL cache test:
     - First `GET /api/search?q=  Arroz  5kg &cep=31270-110` invokes adapters once; repeating with normalized query/CEP (`q=arroz 5kg&cep=31270110`) or toggling `in_store_only=true` hits cache (`0` extra adapter calls) and still filters `in_store_now` accurately.
     - Store order normalization (`stores=supernosso,carrefour` vs `stores=carrefour,supernosso`) shares cache key.
     - Passing `refresh=true` bypasses cache and invokes adapters again.
     - TTL expiry test (advancing `time.monotonic` past `300.0`s via `monkeypatch`) invalidates stale cache entries and re-queries adapters.
     - Max-capacity (`64` entries) LRU eviction test: inserting 65 distinct keys evicts the least-recently-used entry while retaining the remaining 64.
     - `PUT /api/stores/sessions/{slug}` invalidates cached search entries.
     - Existing `GET /api/search` tests using `FakeAdapter` / `TrackingAdapter` / `FourStoreAdapter` / `LocationFakeAdapter` remain green.
3. **Concurrent Store-Batched Watchlist Scraping & Composite Indexes (`tests/test_scheduler.py`, `tests/test_database.py`)**:
   - `tests/test_scheduler.py`:
     - Multi-store batch test with a batch-capable fake adapter (`quote_pickup_batch`) having multiple SKUs per store (`carrefour`: 3 SKUs, `supernosso`: 2 SKUs): verify `quote_pickup_batch` is called once per store (not 5 separate `quote_pickup` calls), stores run concurrently, zero SQLite write locks are held across `await`, and all 5 `price_history` rows commit cleanly.
     - Partial batch error fallback test: when one store's `quote_pickup_batch` fails for a multi-SKU store, healthy SKUs at that store still commit via per-SKU fallback while failing SKU increments `errors`.
   - `tests/test_database.py`:
     - Verify `PRAGMA index_list('sku_links')` contains `idx_sku_links_product_store` over `(product_id, store_id)` and `PRAGMA index_list('price_history')` contains `idx_price_history_sku_stock_date` over `(sku_link_id, in_stock, scraped_date)` on both freshly initialized DBs and legacy DBs upgraded via `init_db()`.
4. **Frontend `AbortController` Cancellation & Design Gate (`tests/test_frontend.py`, `design_audit_gate.py`, `node --check`)**:
   - `python3 .agents/hooks/design_audit_gate.py` exits `0`.
   - `node --check frontend/js/*.js` exits `0`.
   - Node DOM-mock tests in `tests/test_frontend.py` verify:
     - `apiFetch` forwards `AbortSignal` to `fetch` and `searchProducts(..., { signal })` passes `signal` cleanly.
     - Starting a second `runSearch` aborts the first in-flight request's `AbortSignal`, discards the aborted response / `AbortError` silently, produces zero error banner (`#search-meta` never shows `"Search failed"`) and zero `showToast(..., "error")` calls, and keeps the second request's results intact.
     - Clicking a store filter pill (`data-store-slug` / `data-store-reset`) or toggling `#search-in-store-only` aborts an in-flight `/api/search` request without triggering an error toast or `"Search failed"`.
     - Genuine non-abort errors still set `search.error` and display `"Search failed: ..."`.
