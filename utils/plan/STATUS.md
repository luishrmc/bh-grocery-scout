# Project Status (`bh-grocery-scout`)

- **Active Phase**: **Phase 1B (`S1B-1`..`S1B-4`) Complete** — Ready for **Phase 1C (`S1C-1`..`S1C-3` Live Search, Dashboard & Split-Cart)**
- **Completed**:
  - Unified `.agents/` AI harness, `GEMINI.md`, `pyproject.toml` (`-m 'not live'`), vertical tracer-bullet roadmap (`S1A-1`..`S2-2`), and `ADR-006`.
  - **Phase 1A & `S1B-4` Recall**: `VtexAdapter` verified offline (`36 passed, 2 deselected`) and live (`2 passed, 36 deselected`) for Carrefour (`HIPERMERCADO PAMPULHA`, 9 in-stock 5kg rice SKUs via `regionId` + `count=30` + `trade-policy/2` augmentation + base-token 5kg filtering, `KI-003`) and Supernosso (8 in-stock 5kg rice SKUs).
  - **Phase 1B (`S1B-1`..`S1B-3`)**: `backend/database.py`, `backend/models.py`, `backend/main.py`, `backend/scheduler.py`, and `backend/cli.py` verified offline.
- **Next Action**:
  - Proceed to **Phase 1C (`S1C-1`..`S1C-3`)**: Concurrent `/api/search`, `/api/watchlist/pin`, `/api/watchlist/compare`, `/api/products/{id}/history`, `/api/cart/simulate`, and zero-build `frontend/` ES modules + Chart.js 4.4.7.
