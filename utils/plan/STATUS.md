# Project Status (`bh-grocery-scout`)

- **Active Phase**: **`.vscode/` + `S2-1` (4-Store VTEX & Wholesale Tiers) Complete** — Ready for **Phase 1D (`S1D-1` Docker Packaging on `127.0.0.1:8001`)**
- **Completed**:
  - **`.vscode/` Setup (`iter-2026-12-12-08`)**: Created `.vscode/{extensions,launch,settings,tasks}.json` for `127.0.0.1:8001` Uvicorn debugging, Pytest, CLI scrape/probe tasks, and VS Code Simple Browser preview.
  - **4-Store VTEX & `S2-1` Wholesale Tiers**: Added `atacadao` (`Atacadão`) and `apoio` (`Apoio Mineiro`) via `VTEX_STORE_PRESETS` and idempotent DB seeding; extracted `wholesale_price` / `wholesale_min_qty` across `VtexAdapter`, `price_history`, `CompareStoreOffer`, `CartLineAssignment`, and `simulate_split_cart` (`KI-004`, `KI-005`). Verified live at CEP `31270110` (`4 passed, 57 deselected`) and offline (`57 passed, 4 deselected`).
  - **Dynamic Multi-Store Frontend**: Updated `frontend/` for N-store filter pills, dynamic comparison columns, `.scout-badge-wholesale` badges, and `.scout-table-wrap` overflow containment (`design_audit_gate.py` exit `0`).
- **Next Action**:
  - Proceed to **Phase 1D (`S1D-1`)**: Containerize FastAPI + `frontend/` (`python:3.12-slim`, `/data/grocery.db` persistent volume, `127.0.0.1:8001`), followed by `S2-2` (Verdemar).
