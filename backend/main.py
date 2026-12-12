"""FastAPI application and REST API routes for BH Grocery Scout."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Response, status

from backend.database import (
    create_product,
    delete_product,
    get_db,
    get_db_path,
    init_db,
    link_sku,
    list_store_sessions,
    list_stores,
    list_watchlist,
    upsert_store_session,
)
from backend.models import (
    HealthResponse,
    ProductCreate,
    ProductResponse,
    ScrapeRunResponse,
    StoreSessionResponse,
    StoreSessionUpdate,
    StoreSummary,
)
from backend.scheduler import run_watchlist_scrape, start_scheduler, stop_scheduler


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Initialize SQLite schema, default stores, and 2x/day APScheduler on startup."""
    init_db()
    start_scheduler()
    try:
        yield
    finally:
        stop_scheduler()


app = FastAPI(
    title="BH Grocery Scout",
    version="0.1.0",
    lifespan=lifespan,
)


@app.get("/api/health", response_model=HealthResponse)
def health_check() -> HealthResponse:
    """Return service status, active DB path, and configured stores."""
    db_path = get_db_path()
    with get_db(db_path) as conn:
        stores = [StoreSummary.model_validate(row) for row in list_stores(conn)]
    return HealthResponse(status="ok", db_path=str(db_path), stores=stores)


@app.get("/api/watchlist", response_model=list[ProductResponse])
def get_watchlist() -> list[ProductResponse]:
    """Return all watchlist products with linked SKUs and latest price quotes."""
    with get_db() as conn:
        items = list_watchlist(conn)
    return [ProductResponse.model_validate(item) for item in items]


@app.post("/api/watchlist", response_model=ProductResponse, status_code=status.HTTP_201_CREATED)
def create_watchlist_product(payload: ProductCreate) -> ProductResponse:
    """Create a watchlist product and any initial store SKU links atomically."""
    with get_db() as conn:
        product = create_product(
            conn,
            name=payload.name.strip(),
            target_query=payload.target_query.strip(),
            unit_type=payload.unit_type,
        )
        created_links = []
        for link in payload.sku_links:
            try:
                created_link = link_sku(
                    conn,
                    product_id=int(product["id"]),
                    store_slug=link.store_slug.strip(),
                    sku_id=link.sku_id.strip(),
                    title=link.title.strip(),
                    seller_id=link.seller_id.strip(),
                    public_url=link.public_url,
                    measurement_unit=link.measurement_unit,
                    unit_multiplier=link.unit_multiplier,
                )
            except ValueError as exc:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
            created_link["latest_price"] = None
            created_links.append(created_link)
        product["sku_links"] = created_links
    return ProductResponse.model_validate(product)


@app.delete("/api/watchlist/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_watchlist_product(product_id: int) -> Response:
    """Delete a watchlist product and cascade to linked SKUs and price history."""
    with get_db() as conn:
        deleted = delete_product(conn, product_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Product {product_id} not found",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/api/stores/sessions", response_model=list[StoreSessionResponse])
def get_store_sessions() -> list[StoreSessionResponse]:
    """Return all saved Click & Collect store sessions."""
    with get_db() as conn:
        sessions = list_store_sessions(conn)
    return [StoreSessionResponse.model_validate(item) for item in sessions]


@app.put("/api/stores/sessions/{store_slug}", response_model=StoreSessionResponse)
def put_store_session(store_slug: str, payload: StoreSessionUpdate) -> StoreSessionResponse:
    """Create or update the Click & Collect session configuration for a store."""
    with get_db() as conn:
        try:
            session = upsert_store_session(
                conn,
                store_slug=store_slug.strip(),
                cep=payload.cep.strip(),
                pickup_point_id=payload.pickup_point_id,
                pickup_branch_name=payload.pickup_branch_name,
                seller_id=payload.seller_id.strip(),
                sales_channel=payload.sales_channel.strip(),
                region_id=payload.region_id,
                cookies=payload.cookies,
                user_agent=payload.user_agent,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return StoreSessionResponse.model_validate(session)


@app.post("/api/scrape/run", response_model=ScrapeRunResponse)
async def trigger_scrape_run(skip_if_locked: bool = False) -> ScrapeRunResponse:
    """Trigger an on-demand watchlist Click & Collect scrape."""
    summary = await run_watchlist_scrape(skip_if_locked=skip_if_locked)
    return ScrapeRunResponse.model_validate(summary)
