# Current Iteration (`iter-2026-12-12-15`)

- **Goal (App URL, SVG Favicon, Home Geocoding/Directions Origin, and Proximity-First Pampulha Click & Collect Branches)**:
  1. **App URL & Inline SVG Favicon**: Standardize the browser-facing app URL to `http://grocery-scout.localhost:8001` in `.vscode/tasks.json` and `README.md` (keeping `127.0.0.1:8001` for Uvicorn bind and `curl` healthcheck), and add an inline SVG `<link rel="icon" type="image/svg+xml">` in `frontend/index.html`.
  2. **Accurate Indaiá Default Coordinates, Expand-Contract Repair, Nominatim Auto-Geocoding & Address-Based Directions**:
     - Update default coordinates for `R. Barão de Nepomuceno, 38, Belo Horizonte - MG` from `(-19.8659, -43.9721)` to `(-19.8634, -43.9667)` across `backend/models.py`, `frontend/js/state.js`, and `frontend/index.html`.
     - Add an idempotent Expand-Contract repair in `backend/database.py` (`init_db`) that updates `user_settings` (`id = 1`) from `(-19.8659, -43.9721)` to `(-19.8634, -43.9667)` only when the row still holds the legacy default address and coordinates.
     - Add `geocode_address_nominatim(address, *, client=None)` in `backend/models.py` and wire `PUT /api/settings` (`async def update_settings`) to auto-geocode `home_address` via Nominatim when `home_address` is updated without explicit `home_lat`/`home_lng`, with graceful fallback to existing coordinates on Nominatim errors/empty results (never holding SQLite connections open across `await httpx`).
     - Update `build_directions_url(...)` in `backend/models.py` to accept `origin_address: str | None = None` and emit `origin={urllib.parse.quote(origin_address.strip(), safe="")}` when present (falling back to `origin_lat,origin_lng`), wiring `compute_store_travel` and `simulate_split_cart` to pass `origin["home_address"]`.
  3. **Proximity-First Pampulha Branch Selection (`<= 6.0 km`) & Live CEP `31270110` Verification**:
     - Extend `StoreAdapter` (`backend/scrapers/base.py`) and `VtexAdapter` (`backend/scrapers/vtex.py`) public seams (`resolve_pickup_session`, `quote_pickup`, `quote_pickup_batch`, and `StoreSessionConfig.home_lat`/`home_lng`) to accept optional `home_lat: float | None = None, home_lng: float | None = None`.
     - Sort candidate `pickup-in-point` branches in `resolve_pickup_session` and unpinned `pickup-in-point` SLAs in `quote_pickup` / `quote_pickup_batch` by Haversine distance from `(home_lat, home_lng)`, preferring branches within `<= 6.0 km` (`MAX_PREFERRED_PICKUP_DISTANCE_KM = 6.0`) while preserving strict `pickup_point_id` filtering when `pickup_point_pinned=True`.
     - Pass `home_lat`/`home_lng` from `user_settings` in `backend/main.py`, `backend/scheduler.py`, and `backend/cli.py`.
     - Verify live CEP `31270110` branch selection for `carrefour`, `supernosso`, `atacadao`, and `apoio`.

- **Active Phase**: Post-`S1D-1` UX & Accuracy Polish (`iter-2026-12-12-15`)
- **Invariants**: `ADR-001`, `ADR-002`, `ADR-004`, `ADR-005`, `ADR-006`, `KI-001`, `KI-004`, `KI-005`
- **Dispatch Topology**:
  - **Parallel Worker Dispatch (after `planner-architect-agent`)**:
    - **`backend-agent`**:
      - Code/Docs/Config: `backend/models.py`, `backend/database.py`, `backend/main.py`, `backend/scheduler.py`, `backend/cli.py`, `backend/scrapers/base.py`, `backend/scrapers/vtex.py`, `.vscode/tasks.json`, `README.md`.
      - Offline Tests: `tests/test_api.py`, `tests/test_vtex_adapter.py`, `tests/test_scheduler.py` (as needed for seam updates + new `MockTransport` Nominatim & VTEX proximity tests).
    - **`frontend-agent`**:
      - Code: `frontend/index.html`, `frontend/js/state.js`, `frontend/js/dashboard.js` (and `frontend/js/cart.js` only if any UI copy adjustment is needed; `directions_url` is already consumed from API).
      - Offline Tests: `tests/test_frontend_smoke.py` (if applicable for favicon / default coords / optional lat-lng submission).
  - **`test-runner-agent`**:
    - Run `.venv/bin/pytest -v` (offline suite, `@pytest.mark.live` deselected).
    - Run `python3 .agents/hooks/design_audit_gate.py` (since `frontend/` changed).
    - Run live CEP `31270110` probe: `.venv/bin/python -m backend.scrapers.vtex --cep 31270110 --store all "arroz 5kg"` (or `@pytest.mark.live` verification) to confirm selected Pampulha branches for `carrefour`, `supernosso`, `atacadao`, and `apoio`.
  - **`critic-agent`** (final read-only gate):
    - Two-axis Spec + Standards adversarial review (`APPROVE` / `REJECT` JSON).

- **File Ownership Guard**:
  - `backend-agent` must NOT edit `frontend/**`.
  - `frontend-agent` must NOT edit `backend/**`, `.vscode/tasks.json`, or `README.md`.

---

## 1. Vertical Slices & Public Seam Contracts

### Slice 1: App URL (`grocery-scout.localhost:8001`) & Inline SVG Favicon
- **`.vscode/tasks.json`** (`backend-agent`):
  - Update `inputs[id="openDashboardBrowser"].args` to `["http://grocery-scout.localhost:8001"]`.
  - Update `inputs[id="openDocsBrowser"].args` to `["http://grocery-scout.localhost:8001/docs"]`.
  - Update echo messages in `Scout: Open Dashboard in VS Code` and `Scout: Open API Docs (Swagger)` to reference `http://grocery-scout.localhost:8001` and `http://grocery-scout.localhost:8001/docs`.
  - Keep Uvicorn `--host 127.0.0.1 --port 8001` unchanged (`ADR-004`).
- **`README.md`** (`backend-agent`):
  - Document `http://grocery-scout.localhost:8001` as the primary browser URL in both Local Development and Docker Compose sections while keeping `http://127.0.0.1:8001/api/health` for `curl` verification.
- **`frontend/index.html`** (`frontend-agent`):
  - Add `<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,...">` in `<head>` using a crisp inline emerald/slate shopping-basket SVG matching `--scout-*` tokens (no external file or network fetch).

### Slice 2: Accurate Indaiá Coordinates, Expand-Contract Repair, Nominatim Auto-Geocoding & Directions Origin
- **Constants & Expand-Contract DB Repair** (`backend-agent`):
  - `backend/models.py`: Set `DEFAULT_HOME_LAT = -19.8634`, `DEFAULT_HOME_LNG = -43.9667`.
  - `backend/database.py` (`init_db`): After `INSERT OR IGNORE INTO user_settings`, run an idempotent Expand-Contract repair:
    ```sql
    UPDATE user_settings
    SET home_lat = ?, home_lng = ?, updated_at = datetime('now')
    WHERE id = 1
      AND home_address = ?
      AND ABS(home_lat - (-19.8659)) < 1e-6
      AND ABS(home_lng - (-43.9721)) < 1e-6
    ```
    passing `(DEFAULT_HOME_LAT, DEFAULT_HOME_LNG, DEFAULT_HOME_ADDRESS)`. User-customized rows are untouched.
- **Public Geocoding Seam** (`backend-agent`):
  - `backend/models.py`:
    ```python
    NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"

    async def geocode_address_nominatim(
        address: str,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> tuple[float, float] | None:
    ```
  - Calls `GET https://nominatim.openstreetmap.org/search` with `params={"q": address.strip(), "format": "json", "limit": 1, "countrycodes": "br"}` and `headers={"User-Agent": "bh-grocery-scout/1.0 (local-first-app)"}`, `timeout=5.0`.
  - Validates the first result's `lat`/`lon` via `normalize_wgs84_coords(...)`. Returns `None` on empty list, non-200 status, invalid JSON/floats, or `httpx.HTTPError`.
  - If `client is None`, opens a short-lived `httpx.AsyncClient(timeout=5.0)` and closes it cleanly.
- **`PUT /api/settings` Async Handler (`backend/main.py`)** (`backend-agent`):
  - Convert `update_settings` to `async def update_settings(payload: UserSettingsUpdate) -> UserSettingsResponse`.
  - Read `current = get_user_settings(conn)` in a short `with get_db() as conn:` block and **close the connection before any `await`** (`ADR-001`).
  - Determine if auto-geocoding is needed:
    - If `"home_lat" in fields` and `"home_lng" in fields`: use explicit `payload.home_lat`, `payload.home_lng`.
    - Else if `"home_address" in fields` and `payload.home_address is not None` and (`"home_lat" not in fields` and `"home_lng" not in fields`):
      - Obtain `http_client = getattr(app.state, "http_client", None)`.
      - `geocoded = await geocode_address_nominatim(resolved_address, client=http_client)`
      - If `geocoded is not None`, use `geocoded`; otherwise fall back to `(float(current["home_lat"]), float(current["home_lng"]))`.
    - Else (partial update of one coord or unchanged address): use provided field or `current` fallback.
  - Validate with `normalize_wgs84_coords` (`422` if invalid) and persist in a fresh `with get_db() as conn: upsert_user_settings(...)` block.
- **Google Maps `directions_url` Seam (`backend/models.py`)** (`backend-agent`):
  - Update `build_directions_url`:
    ```python
    def build_directions_url(
        origin_lat: float | None,
        origin_lng: float | None,
        dest_lat: float | None,
        dest_lng: float | None,
        *,
        origin_address: str | None = None,
    ) -> str | None:
    ```
  - Require valid `dest = normalize_wgs84_coords(dest_lat, dest_lng)` (return `None` if `dest is None`).
  - If `origin_address` is non-empty after `.strip()`, encode `origin_param = urllib.parse.quote(origin_address.strip(), safe="")`; otherwise require valid `origin = normalize_wgs84_coords(origin_lat, origin_lng)` and use `f"{origin[0]},{origin[1]}"`.
  - Return `f"https://www.google.com/maps/dir/?api=1&origin={origin_param}&destination={dest[0]},{dest[1]}&travelmode=driving"`.
  - Update `compute_store_travel` and `simulate_split_cart` (both single-store branches and multi-stop groups) to pass `origin_address=origin.get("home_address")`.
- **Frontend Settings Alignment** (`frontend-agent`):
  - `frontend/js/state.js` & `frontend/index.html`: Update default `home_lat`/`home_lng` values to `-19.8634` and `-43.9667`.
  - `frontend/index.html`: Remove `required` from `#home-lat-input` and `#home-lng-input` so users can clear coordinates when changing `home_address` to trigger Nominatim auto-geocoding.
  - `frontend/js/dashboard.js`: In `#home-settings-form` submit handler:
    - If `homeAddress !== (getState().settings?.home_address || "")` and the user either left lat/lng blank OR did not modify lat/lng from the previously loaded values, omit `home_lat` and `home_lng` from `settingsPayload` so `PUT /api/settings` auto-geocodes `home_address`.
    - If only one of lat/lng is provided (and the other is blank), show validation toast.
    - If both lat/lng are provided and valid, include them in `settingsPayload`.

### Slice 3: Proximity-First Pampulha Branch Selection (`<= 6.0 km`)
- **Public Adapter Seam (`backend/scrapers/base.py`, `backend/scrapers/vtex.py`)** (`backend-agent`):
  - Add `home_lat: float | None = None` and `home_lng: float | None = None` to `StoreSessionConfig` (`backend/scrapers/base.py`).
  - Update `StoreAdapter` (`backend/scrapers/base.py`) and `VtexAdapter` (`backend/scrapers/vtex.py`):
    - `resolve_pickup_session(self, cep: str, pickup_point_id: str | None = None, *, home_lat: float | None = None, home_lng: float | None = None) -> StoreSessionConfig`
    - `quote_pickup(self, candidate: CatalogCandidate, session: StoreSessionConfig, quantity: int = 1, *, home_lat: float | None = None, home_lng: float | None = None) -> PickupQuote`
    - `quote_pickup_batch(self, candidates: list[CatalogCandidate], session: StoreSessionConfig, quantity: int = 1, *, home_lat: float | None = None, home_lng: float | None = None) -> list[PickupQuote]`
  - Define `MAX_PREFERRED_PICKUP_DISTANCE_KM = 6.0` in `backend/scrapers/vtex.py` (reusing Haversine math without circular imports, or a pure helper in `base.py` / `vtex.py`).
  - **In `VtexAdapter.resolve_pickup_session`**:
    - When `pickup_point_id is None` and valid `(home_lat, home_lng)` is supplied:
      - Extract `(lat, lng)` for each candidate item in `/api/checkout/pub/pickup-points` via `_extract_pickup_location`.
      - Compute `dist_km = _haversine_km(home_lat, home_lng, lat, lng)` when candidate has valid coords.
      - Sort by `(0 if dist_km <= 6.0 else 1, dist_km, vtex_distance_key)` so Pampulha branches within `<= 6.0 km` are strictly preferred and ordered closest-first; fall back to VTEX `distance` when coords are unavailable.
    - Persist `home_lat=home_lat, home_lng=home_lng` on the returned `StoreSessionConfig`.
  - **In `VtexAdapter._filter_pickup_slas` / `quote_pickup` / `quote_pickup_batch`**:
    - Resolve effective home coords as `(home_lat if home_lat is not None else session.home_lat, home_lng if home_lng is not None else session.home_lng)`.
    - When `session.pickup_point_pinned` is `True`: preserve strict `pickup_point_id` filtering (`KI-001` / `ADR-002`).
    - When `session.pickup_point_pinned` is `False` and `pickup-in-point` SLAs exist:
      - If any SLA matches `session.pickup_point_id` AND its coordinates (if present) are `<= 6.0 km` (or no closer `<= 6.0 km` SLA exists), keep it; otherwise rank `pickup-in-point` SLAs by `(0 if dist_km <= 6.0 else 1, dist_km, price)` so a Pampulha branch (`<= 6.0 km`) is preferred over distant branches (e.g., Belvedere/Contagem) when available in `slas`.
- **Caller Wiring** (`backend-agent`):
  - `backend/main.py`, `backend/scheduler.py`, `backend/cli.py`: Pass `home_lat=user_settings["home_lat"], home_lng=user_settings["home_lng"]` when calling `resolve_pickup_session(...)` (using `get_user_settings(conn)` in short DB blocks before `await`), and populate `session.home_lat`/`session.home_lng` when reconstructing `StoreSessionConfig` from `store_sessions` in `backend/main.py` and `backend/scheduler.py`.
  - Ensure any existing fake adapters in `tests/test_api.py` and `tests/test_scheduler.py` accept `home_lat: float | None = None, home_lng: float | None = None` on `resolve_pickup_session`.

---

## 2. Offline & Live Verification Criteria

1. **Offline Pytest Suite (`.venv/bin/pytest -v`, `@pytest.mark.live` deselected)**:
   - **Expand-Contract DB Repair**: Existing DB row with `(-19.8659, -43.9721)` and default address is repaired to `(-19.8634, -43.9667)` by `init_db()`; custom user coords are preserved untouched.
   - **Nominatim `MockTransport` Tests**:
     - `PUT /api/settings` with new `home_address` and omitted `home_lat`/`home_lng` calls Nominatim (`httpx.MockTransport`), updates `home_lat`/`home_lng` to the mocked coordinates, and returns `200`.
     - `PUT /api/settings` with Nominatim `500` / `[]` / network error falls back gracefully to existing coordinates and still returns `200`.
     - `PUT /api/settings` with explicit `home_lat`/`home_lng` skips Nominatim (`MockTransport` asserts 0 requests).
   - **Directions URL Test**: `directions_url` in `/api/sessions`, `/api/compare`, and `/api/cart/simulate` uses `origin=<URL-encoded home_address>` instead of raw lat/lng.
   - **VTEX Proximity `MockTransport` Tests**:
     - `resolve_pickup_session(..., home_lat=-19.8634, home_lng=-43.9667)` picks a Pampulha branch (`<= 6.0 km`) over a closer-reported or earlier-listed distant branch when VTEX `distance` order differs from Haversine.
     - Unpinned `quote_pickup` / `quote_pickup_batch` prefers a `<= 6.0 km` `pickup-in-point` SLA over a distant `pickup-in-point` SLA (e.g., Belvedere/Contagem) when both are returned in `orderForms/simulation`.
     - Pinned `pickup_point_pinned=True` preserves strict `pickup_point_id` filtering.
   - **Frontend & Design Audit**: `python3 .agents/hooks/design_audit_gate.py` exits `0` (zero `--scout-*` / `<select>` / `<datalist>` / `autocomplete="on"` violations) and `frontend/index.html` contains the inline SVG favicon.
2. **Live CEP `31270110` Verification (Manual / `test-runner-agent`)**:
   - Run `.venv/bin/python -m backend.scrapers.vtex --cep 31270110 --store all "arroz 5kg"` (or `@pytest.mark.live`) and record the selected branch IDs, friendly names, and Haversine distances from `(-19.8634, -43.9667)` for `carrefour`, `supernosso`, `atacadao`, and `apoio`.
