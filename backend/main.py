"""FastAPI application and REST API routes for BH Grocery Scout."""

from __future__ import annotations

import asyncio
import re
import time
from collections import OrderedDict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.staticfiles import StaticFiles

import backend.scheduler as sched_mod
from backend.database import (
    DuplicateSlugError,
    create_grocery_list_item,
    create_manual_store,
    create_product,
    delete_grocery_list_item,
    delete_product,
    get_db,
    get_db_path,
    get_product_history,
    get_store_by_slug,
    get_user_settings,
    get_watchlist_compare,
    init_db,
    link_sku,
    list_grocery_list,
    list_store_sessions,
    list_stores,
    list_watchlist,
    log_manual_price,
    pin_watchlist_sku,
    update_grocery_list_item,
    update_product,
    update_store_rules,
    upsert_store_session,
    upsert_user_settings,
)
from backend.models import (
    DEFAULT_TRANSPORT_COST_PER_KM,
    CartExportRequest,
    CartSimulateRequest,
    CartSimulateResponse,
    GroceryListItemCreate,
    GroceryListItemResponse,
    GroceryListItemUpdate,
    HealthResponse,
    ManualPriceRequest,
    ManualStoreCreate,
    ProductCreate,
    ProductHistoryResponse,
    ProductResponse,
    ProductUpdate,
    ScrapeRunResponse,
    SearchResponse,
    SearchResultItem,
    SearchStoreError,
    StoreRulesUpdate,
    StoreSessionResponse,
    StoreSessionUpdate,
    StoreSummary,
    UserSettingsResponse,
    UserSettingsUpdate,
    WatchlistCompareResponse,
    WatchlistPinRequest,
    build_cart_export_csv,
    enrich_compare_travel,
    enrich_sessions_travel,
    geocode_address_nominatim,
    simulate_split_cart,
)
from backend.scheduler import AdapterFactory, run_watchlist_scrape, start_scheduler, stop_scheduler
from backend.scrapers.base import (
    StoreAdapterError,
    StoreSessionConfig,
    build_maps_url,
    invoke_quote_pickup_batch,
    invoke_resolve_pickup_session,
    normalize_wgs84_coords,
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
            category=payload.category,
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


@app.patch("/api/watchlist/{product_id}", response_model=ProductResponse)
def update_watchlist_product(product_id: int, payload: ProductUpdate) -> ProductResponse:
    """Partially update a tracked watchlist product."""
    fields = payload.model_fields_set
    for non_nullable in ("name", "target_query"):
        if non_nullable in fields and getattr(payload, non_nullable) is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Field '{non_nullable}' cannot be null",
            )
    with get_db() as conn:
        product = update_product(
            conn,
            product_id,
            fields_set=fields,
            name=payload.name,
            target_query=payload.target_query,
            unit_type=payload.unit_type,
            category=payload.category,
        )
    if product is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Product {product_id} not found",
        )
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


@app.get("/api/settings", response_model=UserSettingsResponse)
def get_settings() -> UserSettingsResponse:
    """Return the singleton home origin configuration."""
    with get_db() as conn:
        settings = get_user_settings(conn)
    return UserSettingsResponse.model_validate(settings)


@app.put("/api/settings", response_model=UserSettingsResponse)
async def update_settings(payload: UserSettingsUpdate) -> UserSettingsResponse:
    """Partially or fully update the singleton home origin address, CEP, coordinates, and transport cost."""
    fields = payload.model_fields_set
    for field_name in ("home_address", "cep", "home_lat", "home_lng", "transport_cost_per_km"):
        if field_name in fields and getattr(payload, field_name) is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Field '{field_name}' cannot be null",
            )

    with get_db() as conn:
        current = get_user_settings(conn)

    resolved_address = (
        payload.home_address
        if "home_address" in fields and payload.home_address is not None
        else str(current["home_address"])
    )
    raw_cep = (
        payload.cep
        if "cep" in fields and payload.cep is not None
        else str(current["cep"])
    )
    resolved_cep = re.sub(r"\D", "", raw_cep)
    if len(resolved_cep) != 8:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="CEP must contain 8 digits",
        )

    if "home_lat" in fields and "home_lng" in fields:
        resolved_lat = float(payload.home_lat)  # type: ignore[arg-type]
        resolved_lng = float(payload.home_lng)  # type: ignore[arg-type]
    elif (
        "home_address" in fields
        and payload.home_address is not None
        and "home_lat" not in fields
        and "home_lng" not in fields
    ):
        http_client = getattr(app.state, "http_client", None)
        geocoded = await geocode_address_nominatim(resolved_address, client=http_client)
        if geocoded is not None:
            resolved_lat, resolved_lng = geocoded
        else:
            resolved_lat = float(current["home_lat"])
            resolved_lng = float(current["home_lng"])
    else:
        resolved_lat = (
            float(payload.home_lat)
            if "home_lat" in fields and payload.home_lat is not None
            else float(current["home_lat"])
        )
        resolved_lng = (
            float(payload.home_lng)
            if "home_lng" in fields and payload.home_lng is not None
            else float(current["home_lng"])
        )

    coords = normalize_wgs84_coords(resolved_lat, resolved_lng)
    if coords is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Coordinates must be finite non-zero WGS84 latitude and longitude",
        )
    raw_cost = current.get("transport_cost_per_km")
    resolved_transport_cost = (
        float(payload.transport_cost_per_km)
        if "transport_cost_per_km" in fields and payload.transport_cost_per_km is not None
        else (float(raw_cost) if raw_cost is not None else DEFAULT_TRANSPORT_COST_PER_KM)
    )
    with get_db() as conn:
        updated = upsert_user_settings(
            conn,
            home_address=resolved_address,
            cep=resolved_cep,
            home_lat=coords[0],
            home_lng=coords[1],
            transport_cost_per_km=resolved_transport_cost,
        )
    return UserSettingsResponse.model_validate(updated)


@app.get("/api/stores", response_model=list[StoreSummary])
def get_stores() -> list[StoreSummary]:
    """Return all configured stores with minimum-order and delivery fee rules."""
    with get_db() as conn:
        stores = list_stores(conn)
    return [StoreSummary.model_validate(row) for row in stores]


@app.patch("/api/stores/{store_slug}/rules", response_model=StoreSummary)
def patch_store_rules(store_slug: str, payload: StoreRulesUpdate) -> StoreSummary:
    """Update minimum-order and delivery fee rules for a configured store."""
    fields = payload.model_fields_set
    for field_name in ("min_order_pickup", "min_order_delivery"):
        if field_name in fields and getattr(payload, field_name) is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Field '{field_name}' cannot be null",
            )
    with get_db() as conn:
        updated = update_store_rules(
            conn,
            store_slug.strip(),
            fields_set=fields,
            min_order_pickup=payload.min_order_pickup,
            min_order_delivery=payload.min_order_delivery,
            base_delivery_fee=payload.base_delivery_fee,
            free_delivery_above=payload.free_delivery_above,
        )
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Store {store_slug.strip()!r} not found",
        )
    return StoreSummary.model_validate(updated)


@app.get("/api/stores/sessions", response_model=list[StoreSessionResponse])
def get_store_sessions() -> list[StoreSessionResponse]:
    """Return all saved Click & Collect store sessions enriched with home travel estimates."""
    with get_db() as conn:
        sessions = list_store_sessions(conn)
        user_settings = get_user_settings(conn)
    enriched = enrich_sessions_travel(sessions, user_settings)
    return [StoreSessionResponse.model_validate(item) for item in enriched]


@app.post(
    "/api/stores/manual",
    response_model=StoreSessionResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_manual_market(payload: ManualStoreCreate) -> StoreSessionResponse:
    """Create a manual neighborhood market and its branch metadata."""
    normalized_cep = re.sub(r"\D", "", payload.cep)
    if len(normalized_cep) != 8:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="CEP must contain 8 digits",
        )
    if (payload.latitude is None) != (payload.longitude is None):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Both latitude and longitude must be provided together",
        )
    if payload.latitude is not None and payload.longitude is not None:
        if normalize_wgs84_coords(payload.latitude, payload.longitude) is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Coordinates must be finite non-zero WGS84 latitude and longitude",
            )

    with get_db() as conn:
        try:
            session = create_manual_store(
                conn,
                name=payload.name,
                slug=payload.slug,
                branch_name=payload.branch_name,
                branch_address=payload.branch_address,
                branch_neighborhood=payload.branch_neighborhood,
                cep=normalized_cep,
                latitude=payload.latitude,
                longitude=payload.longitude,
                base_url=payload.base_url,
                min_order_pickup=payload.min_order_pickup,
                min_order_delivery=payload.min_order_delivery,
                base_delivery_fee=payload.base_delivery_fee,
                free_delivery_above=payload.free_delivery_above,
            )
        except DuplicateSlugError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc
        user_settings = get_user_settings(conn)

    enriched = enrich_sessions_travel([session], user_settings)[0]
    return StoreSessionResponse.model_validate(enriched)


@app.put("/api/stores/sessions/{store_slug}", response_model=StoreSessionResponse)
def put_store_session(
    store_slug: str, payload: StoreSessionUpdate, request: Request
) -> StoreSessionResponse:
    """Create or update the Click & Collect session configuration for a store."""
    slug = store_slug.strip()
    normalized_cep = re.sub(r"\D", "", payload.cep)
    if len(normalized_cep) != 8:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="CEP must contain 8 digits",
        )
    fields = payload.model_fields_set
    with get_db() as conn:
        store = get_store_by_slug(conn, slug)
        if store is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Unknown store slug: {slug!r}",
            )
        is_manual = store.get("source_type") == "manual"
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
        elif cep_changed and not is_manual:
            pickup_point_id = None
        else:
            pickup_point_id = existing.get("pickup_point_id") if existing is not None else None

        pickup_reset = explicit_pickup and payload.pickup_point_id is None
        clear_on_change = (not is_manual) and (cep_changed or pickup_reset)

        if "pickup_branch_name" in fields:
            pickup_branch_name = payload.pickup_branch_name
        elif clear_on_change:
            pickup_branch_name = None
        else:
            pickup_branch_name = existing.get("pickup_branch_name") if existing is not None else None

        if "region_id" in fields:
            region_id = payload.region_id
        elif clear_on_change:
            region_id = None
        else:
            region_id = existing.get("region_id") if existing is not None else None

        def _resolve_field(field_name: str, default: object = None) -> object:
            if field_name in fields:
                return getattr(payload, field_name)
            if clear_on_change:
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
        elif clear_on_change:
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
        user_settings = get_user_settings(conn)
    search_cache = getattr(request.app.state, "search_cache", None)
    if isinstance(search_cache, OrderedDict):
        search_cache.clear()
    enriched = enrich_sessions_travel([session], user_settings)[0]
    return StoreSessionResponse.model_validate(enriched)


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
        user_settings = get_user_settings(conn)
    home_lat = user_settings.get("home_lat")
    home_lng = user_settings.get("home_lng")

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
        target_stores = [
            s for s in all_stores if s.get("source_type", "vtex") != "manual"
        ]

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
        if store_row.get("source_type") == "manual":
            return [], None, None
        slug = str(store_row["slug"])
        store_name = str(store_row["name"])
        base_url = str(store_row["base_url"])
        adapter = adapter_factory(slug, base_url)
        saved = saved_sessions.get(slug)
        session_to_persist: StoreSessionConfig | None = None

        try:
            if saved is None or str(saved["cep"]) != normalized_cep or not saved.get("pickup_point_id"):
                session = await invoke_resolve_pickup_session(
                    adapter,
                    normalized_cep,
                    home_lat=home_lat,
                    home_lng=home_lng,
                )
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
                    home_lat=home_lat,
                    home_lng=home_lng,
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
                category=payload.category,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return ProductResponse.model_validate(product)


@app.post(
    "/api/watchlist/manual-price",
    response_model=ProductResponse,
    status_code=status.HTTP_201_CREATED,
)
def log_manual_market_price(payload: ManualPriceRequest) -> ProductResponse:
    """Log or update a manual neighborhood market price snapshot on the watchlist."""
    if payload.in_stock and payload.price is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Price is required when in_stock is true",
        )
    if (payload.wholesale_price is not None) != (payload.wholesale_min_qty is not None):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="wholesale_price and wholesale_min_qty must be provided together",
        )
    if payload.scraped_date is not None:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", payload.scraped_date):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="scraped_date must be YYYY-MM-DD",
            )
        try:
            date.fromisoformat(payload.scraped_date)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Invalid scraped_date",
            ) from exc
    if payload.product_id is None and payload.product_name is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Either product_id or product_name is required",
        )

    with get_db() as conn:
        try:
            product = log_manual_price(
                conn,
                store_slug=payload.store_slug,
                product_id=payload.product_id,
                product_name=payload.product_name,
                category=payload.category,
                sku_id=payload.sku_id,
                title=payload.title,
                price=payload.price,
                unit_price=payload.unit_price,
                unit_type=payload.unit_type,
                measurement_unit=payload.measurement_unit,
                unit_multiplier=payload.unit_multiplier,
                wholesale_price=payload.wholesale_price,
                wholesale_min_qty=payload.wholesale_min_qty,
                in_stock=payload.in_stock,
                scraped_date=payload.scraped_date,
                replace_today=payload.replace_today,
            )
        except LookupError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc
    return ProductResponse.model_validate(product)


@app.get("/api/watchlist/compare", response_model=WatchlistCompareResponse)
def get_watchlist_comparison(
    days: int = Query(default=30, ge=1, le=365),
) -> WatchlistCompareResponse:
    """Return watchlist comparison table with 30-day low flags and cheapest-offer highlights."""
    with get_db() as conn:
        data = get_watchlist_compare(conn, days=days)
        user_settings = get_user_settings(conn)
    enriched = enrich_compare_travel(data, user_settings)
    return WatchlistCompareResponse.model_validate(enriched)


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
        user_settings = get_user_settings(conn)
    try:
        return simulate_split_cart(compare_data, payload, user_settings=user_settings)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@app.post("/api/cart/export-csv")
def export_cart_csv(payload: CartExportRequest) -> Response:
    """Export simulated cart breakdown as UTF-8 BOM CSV with proportional fee reconciliation."""
    with get_db() as conn:
        compare_data = get_watchlist_compare(conn, days=30)
        user_settings = get_user_settings(conn)
    try:
        csv_content, filename = build_cart_export_csv(
            compare_data, payload, user_settings=user_settings
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return Response(
        content=csv_content.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/grocery-list", response_model=list[GroceryListItemResponse])
def get_grocery_list() -> list[GroceryListItemResponse]:
    """Return all categorized grocery list items ordered unchecked-first then by id."""
    with get_db() as conn:
        items = list_grocery_list(conn)
    return [GroceryListItemResponse.model_validate(item) for item in items]


@app.post(
    "/api/grocery-list",
    response_model=GroceryListItemResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_grocery_list_item(payload: GroceryListItemCreate) -> GroceryListItemResponse:
    """Create a categorized grocery list item with optional watchlist product link."""
    with get_db() as conn:
        try:
            item = create_grocery_list_item(
                conn,
                name=payload.name,
                category=payload.category,
                quantity=payload.quantity,
                product_id=payload.product_id,
                checked=payload.checked,
                notes=payload.notes,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return GroceryListItemResponse.model_validate(item)


@app.patch("/api/grocery-list/{item_id}", response_model=GroceryListItemResponse)
def patch_grocery_list_item(
    item_id: int, payload: GroceryListItemUpdate
) -> GroceryListItemResponse:
    """Partially update a categorized grocery list item."""
    fields = payload.model_fields_set
    for non_nullable in ("name", "category", "quantity", "checked"):
        if non_nullable in fields and getattr(payload, non_nullable) is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Field '{non_nullable}' cannot be null",
            )
    with get_db() as conn:
        try:
            item = update_grocery_list_item(
                conn,
                item_id,
                fields_set=fields,
                name=payload.name,
                category=payload.category,
                quantity=payload.quantity,
                product_id=payload.product_id,
                checked=payload.checked,
                notes=payload.notes,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Grocery list item {item_id} not found",
        )
    return GroceryListItemResponse.model_validate(item)


@app.delete("/api/grocery-list/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_grocery_list_item(item_id: int) -> Response:
    """Delete a categorized grocery list item by id."""
    with get_db() as conn:
        deleted = delete_grocery_list_item(conn, item_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Grocery list item {item_id} not found",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


_FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
if _FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(_FRONTEND_DIR), html=True), name="frontend")
