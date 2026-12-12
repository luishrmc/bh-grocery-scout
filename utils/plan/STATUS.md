# Project Status (`bh-grocery-scout`)

- **Active Phase**: **Phase 1C (`S1C-1`..`S1C-3`) Complete** — Ready for **Phase 1D (`S1D-1` Docker Packaging on `127.0.0.1:8001`)**
- **Completed**:
  - **Scraper Refinements (`iter-2026-12-12-07`)**: Added `shipping_estimate` + `in_store_now` (`0bd`, `<N>h`, `<N>m`) shelf-presence detection in `PickupQuote`/`price_history`, and fixed multi-pack `normalize_unit_price` (`extract_pack_units`, e.g. `5kg 3 Unidades` -> `15.0 kg` / `R$ 6.60/kg`), verified live on CEP `31270110` (`"arroz 5kg"`).
  - **Phase 1C (`S1C-1`..`S1C-3`)**: Implemented `GET /api/search`, `POST /api/watchlist/pin`, `GET /api/watchlist/compare`, `GET /api/products/{id}/history`, `POST /api/cart/simulate` (single-store vs. optimal split-cart), `StaticFiles` `/` mount, and zero-build `frontend/` ES modules + `--scout-*` tokens + Chart.js 4.4.7 (`48 passed, 2 deselected` offline; `design_audit_gate.py` exit `0`).
- **Next Action**:
  - Proceed to **Phase 1D (`S1D-1`)**: Containerize FastAPI + `frontend/` (`python:3.12-slim`, `/data/grocery.db` persistent volume, `127.0.0.1:8001`).
