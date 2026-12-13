# BH Grocery Scout

Local-first Belo Horizonte Click & Collect grocery price monitor (UI at `http://grocery-scout.localhost:8001`, bound to `127.0.0.1:8001`).

Tracks pickup-in-point prices, unit-normalized values, 30-day history, and split-cart optimization across Belo Horizonte supermarkets with SQLite persistence.

## Local Development (`.venv`)

```bash
# Start the FastAPI + vanilla ES module UI server (open http://grocery-scout.localhost:8001 in your browser)
.venv/bin/uvicorn backend.main:app --reload --port 8001

# Run a manual watchlist scrape via CLI
.venv/bin/python -m backend.cli scrape

# Run the offline/mocked test suite
.venv/bin/pytest -v

# Run manual live store probes (never run automatically)
.venv/bin/pytest -m live -v
```

## Docker Compose Deployment

Create the host data directory before the first `docker compose up` so Docker does not create it as `root:root` (the container runs as `${UID:-1000}:${GID:-1000}`):

```bash
mkdir -p ~/.local/share/bh-grocery-scout
docker compose up -d --build
```

Verify the service and open the UI:

```bash
curl -sf http://127.0.0.1:8001/api/health
# Open http://grocery-scout.localhost:8001 in your browser
```

Run a manual CLI scrape inside the running container:

```bash
docker compose exec scout python -m backend.cli scrape
```

Stop the container (SQLite data persists in `~/.local/share/bh-grocery-scout/grocery.db`):

```bash
docker compose down
```
