# Module Digest: `frontend`

## Sources
  - frontend/index.html sha256=1a3b38b2cb26452b1668c77f6b8eaa189c6ec8e34337847f325d08d21ac64d3c
  - frontend/styles.css sha256=ac7546f87feb3bb4f999adf34befe4a96289f5223416359354192c40008b6ad2
  - frontend/js/api.js sha256=ab53584cbb1bb4ce47c6413eaf0f687b1578835a7eb6484ee38aed7246015a00
  - frontend/js/state.js sha256=c0e7fe8d9f4eb6dd5c2c5b60c253c27b5ff153ec21104507a7cef9b07f263723
  - frontend/js/search.js sha256=da05a003edb60359f6ea5dd95495f00e40c3632c67bd17f6e21086c71e61c6b7
  - frontend/js/charts.js sha256=a920b7279eab9df16c697fa954f8387a3b2f6767dbe28cfb482e1cfcf91e47d6
  - frontend/js/cart.js sha256=f24c51b0e3ea77f69ba8af0f954fa150ce70d799a0ca8500ac745d86a19a83c2
  - frontend/js/dashboard.js sha256=f3b2dcfb81988bac55c102ca0676c2d0b4095bd1620ddfdaad50b4c7869c076b
## Summary
- Zero-build dark-mode ES module dashboard (`--scout-surface`, `--scout-border`, `--scout-accent`, `--scout-wholesale`, `.scout-badge-wholesale`, `.scout-table-wrap`, `tabular-nums`, `autocomplete="off"`, zero `<datalist>`).
- `api.js` / `state.js`: relative `/api/...` `apiFetch(path, options)` (forwards `AbortSignal`), `searchProducts(..., { signal, refresh })`, reactive state store (`state.search.cep` synced with `state.cep`), BRL/unit-price formatters, and XSS-safe URL/HTML escaping (`escapeHtml`, `safeHttpUrl`).
- `search.js`: dynamic N-store filter pills (plus `"All Stores"` reset), `abortActiveSearch()` + `AbortController`/sequence-counter cancellation for superseded `/api/search` requests and store/in-store filter toggles (ignoring `AbortError` cleanly), `CEP` display & `onSearched` session-badge refresh callback, shelf-presence + wholesale tier badges, and one-click `/api/watchlist/pin`.
- `dashboard.js` / `charts.js`: exported `renderSessionBadges()` with `pickup_branch_name`, `branch_neighborhood`, `branch_address` tooltip, and sanitized `maps_url` Maps link; `refreshSessions()` on search/scrape; dense watchlist comparison table (`/api/watchlist/compare`) with best-offer-per-store selection, 30-day low & wholesale badges, `/api/scrape/run` trigger, and in-place Chart.js 4.4.7 trend panel (`chart.update('none')`).
- `cart.js`: Click & Collect split-cart simulator (`/api/cart/simulate`) comparing `single_store_options` vs. optimal multi-store split with DRY `renderBranchLocationMeta(branch)` (branch, neighborhood, address tooltip, sanitized Maps link), `.scout-badge-wholesale` line badges, `in_store_only`, and `use_wholesale` toggles.
