# Milestones (`bh-grocery-scout`)

- **Phase 1A — VTEX Adapter Prototype**: Probe `mercado.carrefour.com.br` and `supernosso.com` (`pickup-in-point` via `orderForms/simulation`), normalize `R$/kg`, `R$/L`, `R$/un`, and add mocked + `@pytest.mark.live` tests.
- **Phase 1B — Core Backend & Watchlist DB**: Implement `database.py`, `models.py`, `main.py`, `scheduler.py`, `cli.py`, and isolated `tmp_path` API tests.
- **Phase 1C — Live Search, Pinning & Dashboard**: Implement concurrent search, one-click watchlist pinning, Chart.js 30-day trend charts, and Click & Collect split-cart simulator in `frontend/`.
- **Phase 1D — Containerization**: Package `Dockerfile` (`python:3.12-slim`) and `docker-compose.yml` on `127.0.0.1:8001`.
- **Phase 2 — Apoio Mineiro & Verdemar**: Add wholesale tier pricing (`apoioentrega.com`) and custom adapter (`loja.verdemaratevoce.com.br`).
