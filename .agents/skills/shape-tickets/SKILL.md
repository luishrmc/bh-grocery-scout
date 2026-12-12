---
name: shape-tickets
description: Decompose specifications into tracer-bullet vertical slice tickets and Expand-Contract schema migrations.
---

# Tracer-Bullet Ticket Decomposition

1. **Vertical, Never Horizontal**: Each slice in `utils/plan/current-iteration.md` cuts a narrow complete path (schema/model + endpoint/scraper + seam test), not isolated horizontal layers.
2. **Expand-Contract for SQLite Migrations**: For wide column/table changes, (1) Expand (add column/table keeping old callers green), (2) Migrate callers, (3) Contract (drop legacy column/path).
3. **Phase Ordering**: Keep Phase 1A (live VTEX probe + recorded fixtures) and Phase 1B (SQLite + FastAPI) sequential before parallelizing `backend-agent` and `frontend-agent` in Phase 1C.
