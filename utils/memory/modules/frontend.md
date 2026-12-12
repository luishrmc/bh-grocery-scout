# Module Digest: `frontend`

## Sources
  - frontend/index.html sha256=a5a188f7e162b1a0fb24db05dfa162a3a522bf54f32d870e7f5a29b5b9edfcf9
  - frontend/styles.css sha256=6cfb67c2f4e34d2019e52616b56b81b59c34b0a0d8171d81b7cb14539648bf08
  - frontend/js/api.js sha256=929cf22c3b3c3e5642ce24bc82ae4561cca8eafc1973c073bbc35f1e26723453
  - frontend/js/state.js sha256=d59e8248a110705b471e06fc2e00161da17c84d57bbff62e778e3cd457734368
  - frontend/js/search.js sha256=a51a3ed49e1ec1b7bdbb438638936425bd57258e2ff1bdb64c7f611b06459b5b
  - frontend/js/charts.js sha256=a920b7279eab9df16c697fa954f8387a3b2f6767dbe28cfb482e1cfcf91e47d6
  - frontend/js/cart.js sha256=c1381f01726ea13f5367cdfee7a4a5cc198cc6403a8c45a324a9df164b671858
  - frontend/js/dashboard.js sha256=a4264fe555405c76c1bae1cc938992a2562cfa2ae32a5d7f41b1511ecc34325a
## Summary
- Zero-build dark-mode ES module dashboard (`--scout-surface`, `--scout-border`, `--scout-accent`, `tabular-nums`, `autocomplete="off"`, zero `<datalist>`).
- `api.js` / `state.js`: relative `/api/...` `apiFetch` client, reactive state store, BRL/unit-price formatters, and XSS-safe URL/HTML escaping.
- `search.js`: live Click & Collect search (`/api/search`), shelf-presence badges (`shipping_estimate` / `in_store_now`), and one-click `/api/watchlist/pin`.
- `dashboard.js` / `charts.js`: dense watchlist comparison table (`/api/watchlist/compare`) with 30-day low badges, `/api/scrape/run` trigger, and in-place Chart.js 4.4.7 trend panel (`/api/products/{id}/history`, `chart.update('none')`).
- `cart.js`: Click & Collect split-cart simulator (`/api/cart/simulate`) comparing best single-store vs. optimal multi-store split with `in_store_only` and `use_wholesale` toggles.
