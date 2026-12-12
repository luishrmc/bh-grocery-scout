# Module Digest: `frontend`

## Sources
  - frontend/index.html sha256=1a3b38b2cb26452b1668c77f6b8eaa189c6ec8e34337847f325d08d21ac64d3c
  - frontend/styles.css sha256=ac7546f87feb3bb4f999adf34befe4a96289f5223416359354192c40008b6ad2
  - frontend/js/api.js sha256=929cf22c3b3c3e5642ce24bc82ae4561cca8eafc1973c073bbc35f1e26723453
  - frontend/js/state.js sha256=d59e8248a110705b471e06fc2e00161da17c84d57bbff62e778e3cd457734368
  - frontend/js/search.js sha256=4262cb30470c49fa169574ab96e65f5a9bca1a17a85fafd63f2e23c4d4437db1
  - frontend/js/charts.js sha256=a920b7279eab9df16c697fa954f8387a3b2f6767dbe28cfb482e1cfcf91e47d6
  - frontend/js/cart.js sha256=36e924aaf070c3681b876a8880b02a10451a53b7f0a390765c598d44f1606a88
  - frontend/js/dashboard.js sha256=81e774ee783f5cd0b9839a4d56db1c3e10797298d01f500743bdd78934915edf
## Summary
- Zero-build dark-mode ES module dashboard (`--scout-surface`, `--scout-border`, `--scout-accent`, `--scout-wholesale`, `.scout-badge-wholesale`, `.scout-table-wrap`, `tabular-nums`, `autocomplete="off"`, zero `<datalist>`).
- `api.js` / `state.js`: relative `/api/...` `apiFetch` client, reactive state store, BRL/unit-price formatters, and XSS-safe URL/HTML escaping.
- `search.js`: dynamic N-store filter pills (plus `"All Stores"` reset), live Click & Collect search (`/api/search`), shelf-presence + wholesale tier badges, and one-click `/api/watchlist/pin`.
- `dashboard.js` / `charts.js`: dynamic N-store header session badges, search subtitle, dense watchlist comparison table (`/api/watchlist/compare`) with best-offer-per-store selection, 30-day low & wholesale badges, `/api/scrape/run` trigger, backend-delegated CEP session defaults, and in-place Chart.js 4.4.7 trend panel (`chart.update('none')`).
- `cart.js`: Click & Collect split-cart simulator (`/api/cart/simulate`) comparing all active `single_store_options` vs. optimal multi-store split with `.scout-badge-wholesale` line badges, `in_store_only`, and `use_wholesale` toggles.
