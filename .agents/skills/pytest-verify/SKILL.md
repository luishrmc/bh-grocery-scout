---
name: pytest-verify
description: Offline/mocked Pytest verification rules, @pytest.mark.live isolation, and test anti-pattern bans.
---

# Pytest Verification Protocol

1. `pyproject.toml` configures `addopts = "-m 'not live'"` by default. Never remove or bypass this filter.
2. All unit, SQLite, FastAPI, and mocked-scraper tests must run 100% offline using `tmp_path` (`DB_PATH` override) and `httpx.MockTransport` / fixtures.
3. Any test making real HTTP requests to stores MUST be decorated with `@pytest.mark.live` and run manually via `.venv/bin/pytest -m live -v`.
4. Reject implementation-coupled mocks, tautological expected-value formulas, and skipped/relaxed assertions.
