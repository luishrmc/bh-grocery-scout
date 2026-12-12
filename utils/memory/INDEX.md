# Memory Index (`bh-grocery-scout`)

Last Updated: 2026-12-12

## Core Logs
- [decisions.md](decisions.md) — Append-only Architectural Decision Records (`ADR-001`..`ADR-005`)
- [known-issues.md](known-issues.md) — Store HTTP/CEP quirks, test warnings, and mitigations
- [../plan/STATUS.md](../plan/STATUS.md) — Current milestone, completed work, and next actions

## Module Digests (`utils/memory/modules/`)
- [backend.md](modules/backend.md) — FastAPI routes, SQLite WAL/busy_timeout, APScheduler, CLI
- [scrapers.md](modules/scrapers.md) — VTEX Click & Collect (`pickup-in-point`) & Verdemar adapters
- [frontend.md](modules/frontend.md) — Zero-build ES modules, Tailwind CDN, Chart.js 4.4.7
- [tests.md](modules/tests.md) — Offline `tmp_path` + mocked `httpx` suites (`@pytest.mark.live` isolated)

## Active Handoffs
- Ready for **Phase 1A**: VTEX Adapter Prototype (`mercado.carrefour.com.br` & `supernosso.com`)
