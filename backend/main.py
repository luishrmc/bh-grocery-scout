"""FastAPI application and REST API routes for BH Grocery Scout."""

from __future__ import annotations

import asyncio
import re
import time
from collections import OrderedDict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.staticfiles import StaticFiles

import backend.scheduler as sched_mod
from backend.database import (
    create_product,
    delete_product,
    get_db,
    get_db_path,
    get_product_history,
    get_watchlist_compare,
    init_db,
    link_sku,
    list_store_sessions,
    list_stores,
    list_watchlist,
    pin_watchlist_sku,
    upsert_store_session,
)
from backend.models import (
    CartSimulateRequest,
    CartSimulateResponse,
    HealthResponse,
    ProductCreate,
    ProductHistoryResponse,
    ProductResponse,
    ScrapeRunResponse,
    SearchResponse,
    SearchResultItem,
    SearchStoreError,
    StoreSessionResponse,
    StoreSessionUpdate,
    StoreSummary,
    WatchlistCompareResponse,
    WatchlistPinRequest,
    simulate_split_cart,
)
from backend.scheduler import AdapterFactory, run_watchlist_scrape, start_scheduler, stop_scheduler
from backend.scrapers.base import (
    StoreAdapterError,
    StoreSessionConfig,
    build_maps_url,
    invoke_quote_pickup_batch,
)
from backend.scrapers.vtex import (
    _DEFAULT_HEADERS,
    _DEFAULT_SALES_CHANNEL,
    _DEFAULT_TIMEOUT,
    HTTP_POOL_LIMITS,
    VtexAdapter,
    _StatelessCookieJar,
)

_BASE_SCHEDULER_ADAPTER_FACTORY = sched_mod._default_adapter_factory

SEARCH_CACHE_TTL_SECONDS: float = 300.0
SEARCH_CACHE_MAX_ENTRIES: int = 64
_SearchCacheKey = tuple[str, str, tuple[str, ...]]


@dataclass(slots=True)
class _SearchCacheEntry:
    created_at: float
    limit: int
    results: list[SearchResultItem]
    store_errors: list[SearchStoreError]


def _sort_search_results(items: list[SearchResultItem]) -> list[SearchResultItem]:
    items.sort(
        key=lambda r: (
            not r.in_stock,
            not r.in_store_now,
            r.unit_price is None,
            r.unit_price if r.unit_price is not None else 0.0,
            r.price is None,
            r.price if r.price is not None else 0.0,
        )
    )
    return items


def get_adapter_factory(request: Request) -> AdapterFactory:
    """FastAPI dependency returning the active store adapter factory."""
    if sched_mod._default_adapter_factory is not _BASE_SCHEDULER_ADAPTER_FACTORY:
        return sched_mod._default_adapter_factory
    http_client = getattr(request.app.state, "http_client", None)
    return lambda store_slug, base_url: VtexAdapter(
        store_slug=store_slug, base_url=base_url, client=http_client
    )


@asynccontextmanager
async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
    """Initialize SQLite schema, shared HTTP pool, search cache, and APScheduler."""
    init_db()
    http_client = httpx.AsyncClient(
        timeout=_DEFAULT_TIMEOUT,
        headers=_DEFAULT_HEADERS,
        follow_redirects=True,
        limits=HTTP_POOL_LIMITS,
        cookies=_StatelessCookieJar(),
    )
    app_instance.state.http_client = http_client
    app_instance.state.search_cache = OrderedDict()
    start_scheduler()
    try:
        yield
    finally:
        stop_scheduler()
        search_cache = getattr(app_instance.state, "search_cache", None)
        if isinstance(search_cache, OrderedDict):
            search_cache.clear()
        app_instance.state.http_client = None
        await http_client.aclose()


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
def put_store_session(
    store_slug: str, payload: StoreSessionUpdate, request: Request
) -> StoreSessionResponse:
    """Create or update the Click & Collect session configuration for a store."""
    slug = store_slug.strip()
    normalized_cep = re.sub(r"\D", "", payload.cep)
    if len(normalized_cep) != 8:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="CEP must contain 8 digits",
        )
    fields = payload.model_fields_set
    with get_db() as conn:
        existing = {row["store_slug"]: row for row in list_store_sessions(conn)}.get(slug)
        cep_changed = existing is not None and str(existing["cep"]) != normalized_cep
        explicit_pickup = "pickup_point_id" in fields

        if "sales_channel" in fields:
            sales_channel = payload.sales_channel.strip()
        elif existing is not None and existing.get("sales_channel"):
            sales_channel = str(existing["sales_channel"])
        else:
            sales_channel = _DEFAULT_SALES_CHANNEL.get(slug, "1")

        if "seller_id" in fields:
            seller_id = payload.seller_id.strip()
        elif existing is not None and existing.get("seller_id"):
            seller_id = str(existing["seller_id"])
        else:
            seller_id = "1"

        if explicit_pickup:
            pickup_point_id = payload.pickup_point_id
        elif cep_changed:
            pickup_point_id = None
        else:
            pickup_point_id = existing.get("pickup_point_id") if existing is not None else None

        pickup_reset = explicit_pickup and payload.pickup_point_id is None

        if "pickup_branch_name" in fields:
            pickup_branch_name = payload.pickup_branch_name
        elif cep_changed or pickup_reset:
            pickup_branch_name = None
        else:
            pickup_branch_name = existing.get("pickup_branch_name") if existing is not None else None

        if "region_id" in fields:
            region_id = payload.region_id
        elif cep_changed or pickup_reset:
            region_id = None
        else:
            region_id = existing.get("region_id") if existing is not None else None

        def _resolve_field(field_name: str, default: object = None) -> object:
            if field_name in fields:
                return getattr(payload, field_name)
            if cep_changed or pickup_reset:
                return None
            return existing.get(field_name) if existing is not None else default

        branch_address = _resolve_field("branch_address")
        branch_neighborhood = _resolve_field("branch_neighborhood")
        latitude = _resolve_field("latitude")
        longitude = _resolve_field("longitude")
        if "maps_url" in fields:
            maps_url = payload.maps_url
        elif "latitude" in fields or "longitude" in fields:
            maps_url = build_maps_url(latitude, longitude)
        elif cep_changed or pickup_reset:
            maps_url = None
        else:
            maps_url = existing.get("maps_url") if existing is not None else None
            if maps_url is None:
                maps_url = build_maps_url(latitude, longitude)

        cookies = (
            payload.cookies
            if "cookies" in fields
            else (existing.get("cookies") if existing is not None else {})
        )
        user_agent = (
            payload.user_agent
            if "user_agent" in fields
            else (existing.get("user_agent") if existing is not None else None)
        )

        try:
            session = upsert_store_session(
                conn,
                store_slug=slug,
                cep=normalized_cep,
                pickup_point_id=pickup_point_id,
                pickup_branch_name=pickup_branch_name,
                branch_address=branch_address,
                branch_neighborhood=branch_neighborhood,
                latitude=latitude,
                longitude=longitude,
                maps_url=maps_url,
                seller_id=seller_id,
                sales_channel=sales_channel,
                region_id=region_id,
                cookies=cookies,
                user_agent=user_agent,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    search_cache = getattr(request.app.state, "search_cache", None)
    if isinstance(search_cache, OrderedDict):
        search_cache.clear()
    return StoreSessionResponse.model_validate(session)


@app.post("/api/scrape/run", response_model=ScrapeRunResponse)
async def trigger_scrape_run(
    skip_if_locked: bool = False,
    adapter_factory: AdapterFactory = Depends(get_adapter_factory),
) -> ScrapeRunResponse:
    """Trigger an on-demand watchlist Click & Collect scrape."""
    summary = await run_watchlist_scrape(
        adapter_factory=adapter_factory, skip_if_locked=skip_if_locked
    )
    return ScrapeRunResponse.model_validate(summary)


@app.get("/api/search", response_model=SearchResponse)
async def search_products(
    request: Request,
    q: str = Query(..., min_length=1),
    cep: str = Query(default="31270110"),
    stores: str | None = Query(default=None),
    limit: int = Query(default=10, ge=1, le=30),
    in_store_only: bool = Query(default=False),
    refresh: bool = Query(default=False),
    adapter_factory: AdapterFactory = Depends(get_adapter_factory),
) -> SearchResponse:
    """Concurrently search stores and verify Click & Collect pickup availability."""
    clean_q = q.strip()
    if not clean_q:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Query 'q' must not be blank",
        )
    normalized_cep = re.sub(r"\D", "", cep)
    if len(normalized_cep) != 8:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="CEP must contain 8 digits",
        )

    # 1. Short SQLite read before any await HTTP call (ADR-001).
    with get_db() as conn:
        all_stores = list_stores(conn)
        saved_sessions = {row["store_slug"]: row for row in list_store_sessions(conn)}

    stores_by_slug = {row["slug"]: row for row in all_stores}
    if stores:
        requested_slugs = [s.strip() for s in stores.split(",") if s.strip()]
        unknown = [s for s in requested_slugs if s not in stores_by_slug]
        if unknown:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Unknown store slug(s): {', '.join(unknown)}",
            )
        target_stores = [stores_by_slug[s] for s in requested_slugs]
    else:
        target_stores = all_stores

    search_cache: OrderedDict[_SearchCacheKey, _SearchCacheEntry] | None = getattr(
        request.app.state, "search_cache", None
    )
    if not isinstance(search_cache, OrderedDict):
        search_cache = OrderedDict()
        request.app.state.search_cache = search_cache

    normalized_query = re.sub(r"\s+", " ", clean_q).casefold()
    stores_tuple = tuple(sorted(str(s["slug"]) for s in target_stores))
    cache_key: _SearchCacheKey = (normalized_cep, normalized_query, stores_tuple)
    now = time.monotonic()

    if not refresh:
        entry = search_cache.get(cache_key)
        if entry is not None:
            if (now - entry.created_at) >= SEARCH_CACHE_TTL_SECONDS:
                search_cache.pop(cache_key, None)
            elif entry.limit >= limit:
                search_cache.move_to_end(cache_key)
                if limit < entry.limit:
                    per_store_counts: dict[str, int] = {}
                    cached_items: list[SearchResultItem] = []
                    for item in entry.results:
                        count = per_store_counts.get(item.store_slug, 0)
                        if count < limit:
                            cached_items.append(item)
                            per_store_counts[item.store_slug] = count + 1
                else:
                    cached_items = list(entry.results)
                filtered = (
                    [r for r in cached_items if r.in_stock and r.in_store_now]
                    if in_store_only
                    else cached_items
                )
                _sort_search_results(filtered)
                return SearchResponse(
                    query=clean_q,
                    cep=normalized_cep,
                    in_store_only=in_store_only,
                    total=len(filtered),
                    results=filtered,
                    store_errors=list(entry.store_errors),
                )

    async def _search_store(
        store_row: dict,
    ) -> tuple[list[SearchResultItem], SearchStoreError | None, StoreSessionConfig | None]:
        slug = str(store_row["slug"])
        store_name = str(store_row["name"])
        base_url = str(store_row["base_url"])
        adapter = adapter_factory(slug, base_url)
        saved = saved_sessions.get(slug)
        session_to_persist: StoreSessionConfig | None = None

        try:
            if saved is None or str(saved["cep"]) != normalized_cep or not saved.get("pickup_point_id"):
                session = await adapter.resolve_pickup_session(normalized_cep)
                session_to_persist = session
            else:
                session = StoreSessionConfig(
                    store_slug=slug,
                    base_url=base_url,
                    cep=str(saved["cep"]),
                    pickup_point_id=saved.get("pickup_point_id"),
                    pickup_point_name=saved.get("pickup_branch_name"),
                    pickup_branch_name=saved.get("pickup_branch_name"),
                    pickup_point_pinned=bool(saved.get("pickup_point_id")),
                    branch_address=saved.get("branch_address"),
                    branch_neighborhood=saved.get("branch_neighborhood"),
                    latitude=saved.get("latitude"),
                    longitude=saved.get("longitude"),
                    maps_url=saved.get("maps_url"),
                    seller_id=str(saved.get("seller_id") or "1"),
                    sales_channel=str(saved.get("sales_channel") or "1"),
                    region_id=saved.get("region_id"),
                    user_agent=saved.get("user_agent"),
                    cookies=saved.get("cookies") or {},
                )

            pre_quote_snapshot = (
                session.pickup_point_id,
                session.pickup_branch_name,
                session.branch_address,
                session.branch_neighborhood,
                session.latitude,
                session.longitude,
                session.maps_url,
            )

            candidates = await adapter.search_catalog(clean_q, session, limit=limit)
            quotes = await invoke_quote_pickup_batch(adapter, candidates, session)
            quoted_pairs = list(zip(candidates, quotes))
            post_quote_snapshot = (
                session.pickup_point_id,
                session.pickup_branch_name,
                session.branch_address,
                session.branch_neighborhood,
                session.latitude,
                session.longitude,
                session.maps_url,
            )
            if (not session.pickup_point_pinned and session.pickup_point_id) or (
                post_quote_snapshot != pre_quote_snapshot and session.pickup_point_id
            ):
                session_to_persist = session

            items: list[SearchResultItem] = []
            for cand, quote in quoted_pairs:
                items.append(
                    SearchResultItem(
                        store_slug=slug,
                        store_name=store_name,
                        sku_id=cand.sku_id,
                        product_id=cand.product_id,
                        title=cand.title,
                        brand=cand.brand,
                        seller_id=quote.seller_id or cand.seller_id,
                        pickup_point_id=quote.pickup_point_id,
                        pickup_branch_name=quote.pickup_branch_name,
                        in_stock=quote.in_stock,
                        shipping_estimate=quote.shipping_estimate,
                        in_store_now=quote.in_store_now,
                        price=quote.price,
                        list_price=quote.list_price,
                        unit_price=quote.unit_price,
                        unit_type=quote.unit_type,
                        wholesale_price=quote.wholesale_price,
                        wholesale_min_qty=quote.wholesale_min_qty,
                        image_url=cand.image_url,
                        public_url=quote.public_url or cand.public_url,
                        measurement_unit=cand.measurement_unit,
                        unit_multiplier=cand.unit_multiplier,
                        scraped_date=quote.scraped_date,
                    )
                )
            return items, None, session_to_persist
        except (StoreAdapterError, Exception) as exc:
            return [], SearchStoreError(store_slug=slug, error=str(exc)), None

    store_outputs = await asyncio.gather(*(_search_store(s) for s in target_stores))

    all_results: list[SearchResultItem] = []
    store_errors: list[SearchStoreError] = []
    sessions_to_save: list[StoreSessionConfig] = []

    for items, err, sess in store_outputs:
        all_results.extend(items)
        if err is not None:
            store_errors.append(err)
        if sess is not None:
            sessions_to_save.append(sess)

    if sessions_to_save:
        with get_db() as conn:
            for sess in sessions_to_save:
                upsert_store_session(
                    conn,
                    store_slug=sess.store_slug,
                    cep=sess.cep,
                    pickup_point_id=sess.pickup_point_id,
                    pickup_branch_name=sess.pickup_branch_name or sess.pickup_point_name,
                    branch_address=sess.branch_address,
                    branch_neighborhood=sess.branch_neighborhood,
                    latitude=sess.latitude,
                    longitude=sess.longitude,
                    maps_url=sess.maps_url,
                    seller_id=sess.seller_id,
                    sales_channel=sess.sales_channel,
                    region_id=sess.region_id,
                    cookies=sess.cookies,
                    user_agent=sess.user_agent,
                )

    _sort_search_results(all_results)

    if all_results or not store_errors:
        now_store = time.monotonic()
        expired_keys = [
            k
            for k, v in search_cache.items()
            if (now_store - v.created_at) >= SEARCH_CACHE_TTL_SECONDS
        ]
        for k in expired_keys:
            search_cache.pop(k, None)
        if cache_key in search_cache:
            search_cache.pop(cache_key, None)
        while len(search_cache) >= SEARCH_CACHE_MAX_ENTRIES:
            search_cache.popitem(last=False)
        search_cache[cache_key] = _SearchCacheEntry(
            created_at=now_store,
            limit=limit,
            results=list(all_results),
            store_errors=list(store_errors),
        )
        search_cache.move_to_end(cache_key)

    filtered_results = (
        [r for r in all_results if r.in_stock and r.in_store_now]
        if in_store_only
        else all_results
    )
    _sort_search_results(filtered_results)

    return SearchResponse(
        query=clean_q,
        cep=normalized_cep,
        in_store_only=in_store_only,
        total=len(filtered_results),
        results=filtered_results,
        store_errors=store_errors,
    )


@app.post(
    "/api/watchlist/pin",
    response_model=ProductResponse,
    status_code=status.HTTP_201_CREATED,
)
def pin_to_watchlist(payload: WatchlistPinRequest) -> ProductResponse:
    """Pin a search result SKU to a new or existing watchlist product."""
    with get_db() as conn:
        try:
            product = pin_watchlist_sku(
                conn,
                product_id=payload.product_id,
                name=payload.name,
                target_query=payload.target_query,
                unit_type=payload.unit_type,
                sku_data=payload.sku.model_dump(),
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return ProductResponse.model_validate(product)


@app.get("/api/watchlist/compare", response_model=WatchlistCompareResponse)
def get_watchlist_comparison(
    days: int = Query(default=30, ge=1, le=365),
) -> WatchlistCompareResponse:
    """Return watchlist comparison table with 30-day low flags and cheapest-offer highlights."""
    with get_db() as conn:
        data = get_watchlist_compare(conn, days=days)
    return WatchlistCompareResponse.model_validate(data)


@app.get("/api/products/{product_id}/history", response_model=ProductHistoryResponse)
def get_watchlist_product_history(
    product_id: int,
    days: int = Query(default=30, ge=1, le=365),
) -> ProductHistoryResponse:
    """Return multi-store daily price trend series for a watchlist product."""
    with get_db() as conn:
        data = get_product_history(conn, product_id, days=days)
    if data is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Product {product_id} not found",
        )
    return ProductHistoryResponse.model_validate(data)


@app.post("/api/cart/simulate", response_model=CartSimulateResponse)
def simulate_cart(payload: CartSimulateRequest) -> CartSimulateResponse:
    """Evaluate single-store vs. optimal Click & Collect split-cart pricing."""
    with get_db() as conn:
        compare_data = get_watchlist_compare(conn, days=30)
    try:
        return simulate_split_cart(compare_data, payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


_FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
if _FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(_FRONTEND_DIR), html=True), name="frontend")
