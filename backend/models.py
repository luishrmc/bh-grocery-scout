"""Pydantic v2 request and response models for the BH Grocery Scout API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.scrapers.base import build_maps_url


class StoreSummary(BaseModel):
    """Configured grocery store metadata."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    slug: str
    name: str
    base_url: str
    adapter_type: str


class HealthResponse(BaseModel):
    """Health check response including resolved SQLite DB path and seeded stores."""

    status: str
    db_path: str
    stores: list[StoreSummary]


class PriceQuoteResponse(BaseModel):
    """Latest daily price quote for a linked store SKU."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    sku_link_id: int
    scraped_date: str
    in_stock: bool
    shipping_estimate: str | None = None
    in_store_now: bool = False
    price: float | None = None
    list_price: float | None = None
    unit_price: float | None = None
    unit_type: str | None = None
    wholesale_price: float | None = None
    wholesale_min_qty: int | None = None
    updated_at: str


class SkuLinkCreate(BaseModel):
    """Request payload to link a store SKU to a watchlist product."""

    store_slug: str = Field(..., min_length=1)
    sku_id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    seller_id: str = Field(default="1", min_length=1)
    public_url: str | None = None
    measurement_unit: str | None = None
    unit_multiplier: float = Field(default=1.0, gt=0)


class SkuLinkResponse(BaseModel):
    """Linked store SKU with its latest recorded price quote."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    store_id: int
    store_slug: str
    store_name: str
    sku_id: str
    seller_id: str
    title: str
    public_url: str | None = None
    measurement_unit: str | None = None
    unit_multiplier: float
    latest_price: PriceQuoteResponse | None = None


class ProductCreate(BaseModel):
    """Request payload to create a watchlist product and optional SKU links."""

    name: str = Field(..., min_length=1)
    target_query: str = Field(..., min_length=1)
    unit_type: str | None = None
    sku_links: list[SkuLinkCreate] = Field(default_factory=list)


class ProductResponse(BaseModel):
    """Watchlist product with linked store SKUs."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    target_query: str
    unit_type: str | None = None
    created_at: str
    sku_links: list[SkuLinkResponse] = Field(default_factory=list)


class StoreSessionUpdate(BaseModel):
    """Request payload to create or update a store's Click & Collect session."""

    cep: str = Field(..., min_length=8, max_length=16)
    pickup_point_id: str | None = None
    pickup_branch_name: str | None = None
    branch_address: str | None = None
    branch_neighborhood: str | None = None
    latitude: float | None = Field(default=None, ge=-90.0, le=90.0)
    longitude: float | None = Field(default=None, ge=-180.0, le=180.0)
    maps_url: str | None = None
    seller_id: str = Field(default="1", min_length=1)
    sales_channel: str = Field(default="1", min_length=1)
    region_id: str | None = None
    cookies: dict[str, str] = Field(default_factory=dict)
    user_agent: str | None = None


class StoreSessionResponse(BaseModel):
    """Persisted Click & Collect session configuration for a store."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    store_id: int
    store_slug: str
    store_name: str
    base_url: str
    cep: str
    pickup_point_id: str | None = None
    pickup_branch_name: str | None = None
    branch_address: str | None = None
    branch_neighborhood: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    maps_url: str | None = None
    seller_id: str
    sales_channel: str
    region_id: str | None = None
    cookies: dict[str, str] = Field(default_factory=dict)
    user_agent: str | None = None
    updated_at: str


class ScrapeRunResponse(BaseModel):
    """Summary of a watchlist scrape execution."""

    status: str
    scraped: int
    in_stock: int
    errors: int
    skipped_locked: bool = False


class SearchResultItem(BaseModel):
    """Live Click & Collect search result item."""

    store_slug: str
    store_name: str
    sku_id: str
    product_id: str
    title: str
    brand: str | None = None
    seller_id: str = "1"
    pickup_point_id: str | None = None
    pickup_branch_name: str | None = None
    delivery_channel: Literal["pickup-in-point"] = "pickup-in-point"
    in_stock: bool
    shipping_estimate: str | None = None
    in_store_now: bool = False
    price: float | None = None
    list_price: float | None = None
    unit_price: float | None = None
    unit_type: str | None = None
    wholesale_price: float | None = None
    wholesale_min_qty: int | None = None
    image_url: str | None = None
    public_url: str | None = None
    measurement_unit: str | None = None
    unit_multiplier: float = 1.0
    scraped_date: str


class SearchStoreError(BaseModel):
    """Per-store error recorded during concurrent live search."""

    store_slug: str
    error: str


class SearchResponse(BaseModel):
    """Aggregated concurrent live search response across configured stores."""

    query: str
    cep: str
    in_store_only: bool
    total: int
    results: list[SearchResultItem]
    store_errors: list[SearchStoreError] = Field(default_factory=list)


class PinSkuPayload(BaseModel):
    """Store SKU payload (with optional immediate quote snapshot) for pinning."""

    store_slug: str = Field(..., min_length=1)
    sku_id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    seller_id: str = Field(default="1", min_length=1)
    public_url: str | None = None
    measurement_unit: str | None = None
    unit_multiplier: float = Field(default=1.0, gt=0)
    in_stock: bool | None = None
    price: float | None = None
    list_price: float | None = None
    unit_price: float | None = None
    unit_type: str | None = None
    wholesale_price: float | None = None
    wholesale_min_qty: int | None = None
    shipping_estimate: str | None = None
    in_store_now: bool = False
    scraped_date: str | None = None


class WatchlistPinRequest(BaseModel):
    """Request payload to pin a search result SKU to a new or existing watchlist product."""

    product_id: int | None = None
    name: str | None = Field(default=None, min_length=1)
    target_query: str | None = Field(default=None, min_length=1)
    unit_type: str | None = None
    sku: PinSkuPayload


class CompareStoreOffer(BaseModel):
    """Single store SKU offer with 30-day low and cheapest-offer analytics."""

    sku_link_id: int
    store_slug: str
    store_name: str
    sku_id: str
    title: str
    public_url: str | None = None
    pickup_branch_name: str | None = None
    branch_address: str | None = None
    branch_neighborhood: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    maps_url: str | None = None
    latest_scraped_date: str | None = None
    in_stock: bool = False
    shipping_estimate: str | None = None
    in_store_now: bool = False
    price: float | None = None
    list_price: float | None = None
    unit_price: float | None = None
    unit_type: str | None = None
    wholesale_price: float | None = None
    wholesale_min_qty: int | None = None
    min_30d_price: float | None = None
    min_30d_unit_price: float | None = None
    is_30d_low: bool = False
    delta_from_30d_low_pct: float | None = None
    is_cheapest_offer: bool = False


class CompareProductRow(BaseModel):
    """Watchlist product comparison row across configured stores."""

    product_id: int
    name: str
    target_query: str
    unit_type: str | None = None
    created_at: str
    best_store_slug: str | None = None
    best_sku_link_id: int | None = None
    best_price: float | None = None
    best_unit_price: float | None = None
    best_unit_type: str | None = None
    product_min_30d_price: float | None = None
    product_is_30d_low: bool = False
    offers: list[CompareStoreOffer] = Field(default_factory=list)


class WatchlistCompareResponse(BaseModel):
    """Watchlist comparison table response with 30-day window metadata."""

    as_of_date: str
    window_days: int
    stores: list[StoreSummary]
    products: list[CompareProductRow]


class HistoryPoint(BaseModel):
    """Single daily price point for a store SKU trend series."""

    scraped_date: str
    in_stock: bool
    price: float | None = None
    list_price: float | None = None
    unit_price: float | None = None
    unit_type: str | None = None
    wholesale_price: float | None = None
    wholesale_min_qty: int | None = None
    shipping_estimate: str | None = None
    in_store_now: bool = False


class HistorySeries(BaseModel):
    """Price history series for a single linked store SKU."""

    sku_link_id: int
    store_slug: str
    store_name: str
    sku_id: str
    title: str
    min_price: float | None = None
    min_unit_price: float | None = None
    points: list[HistoryPoint] = Field(default_factory=list)


class ProductHistoryResponse(BaseModel):
    """Multi-store price trend history for a watchlist product."""

    product_id: int
    name: str
    target_query: str
    unit_type: str | None = None
    days: int
    dates: list[str]
    series: list[HistorySeries]


class CartItemInput(BaseModel):
    """Single item quantity request for Click & Collect cart simulation."""

    product_id: int
    quantity: int = Field(default=1, ge=1, le=99)


class CartSimulateRequest(BaseModel):
    """Request payload for single-store vs. split-cart simulation."""

    items: list[CartItemInput] = Field(..., min_length=1)
    in_store_only: bool = False
    use_wholesale: bool = True


class CartLineAssignment(BaseModel):
    """Assigned store SKU line item in a simulated basket."""

    product_id: int
    product_name: str
    sku_link_id: int
    store_slug: str
    store_name: str
    pickup_branch_name: str | None = None
    branch_address: str | None = None
    branch_neighborhood: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    maps_url: str | None = None
    sku_id: str
    title: str
    quantity: int
    unit_price_paid: float
    line_subtotal: float
    wholesale_applied: bool = False
    wholesale_price: float | None = None
    wholesale_min_qty: int | None = None
    shipping_estimate: str | None = None
    in_store_now: bool = False


class CartMissingItem(BaseModel):
    """Requested item unavailable for a given store or across all stores."""

    product_id: int
    product_name: str
    quantity: int
    reason: Literal["not_linked", "out_of_stock", "not_in_store_now"]


class CartSingleStoreOption(BaseModel):
    """Basket evaluation if purchased at a single store."""

    store_slug: str
    store_name: str
    pickup_branch_name: str | None = None
    branch_address: str | None = None
    branch_neighborhood: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    maps_url: str | None = None
    total_price: float
    available_count: int
    missing_count: int
    complete_coverage: bool
    items: list[CartLineAssignment] = Field(default_factory=list)
    missing_items: list[CartMissingItem] = Field(default_factory=list)


class CartSplitStoreGroup(BaseModel):
    """Per-store pickup breakdown in the optimal split-cart plan."""

    store_slug: str
    store_name: str
    pickup_branch_name: str | None = None
    branch_address: str | None = None
    branch_neighborhood: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    maps_url: str | None = None
    store_subtotal: float
    items: list[CartLineAssignment] = Field(default_factory=list)


class CartOptimalSplit(BaseModel):
    """Optimal multi-store Click & Collect split-cart plan."""

    total_price: float
    store_count: int
    covered_count: int
    unavailable_count: int
    store_groups: list[CartSplitStoreGroup] = Field(default_factory=list)
    unavailable_items: list[CartMissingItem] = Field(default_factory=list)


class CartSimulateResponse(BaseModel):
    """Comparison of single-store options vs. optimal Click & Collect split-cart."""

    in_store_only: bool
    use_wholesale: bool
    requested_item_count: int
    best_single_store: CartSingleStoreOption | None = None
    single_store_options: list[CartSingleStoreOption] = Field(default_factory=list)
    optimal_split: CartOptimalSplit
    savings_vs_best_single: float
    savings_pct: float
    recommend_split: bool
    full_cart_only_via_split: bool


def _build_cart_assignment(
    *,
    product_id: int,
    product_name: str,
    offer: dict[str, Any],
    quantity: int,
    use_wholesale: bool,
) -> CartLineAssignment:
    base_price = float(offer["price"])
    wholesale_price = offer.get("wholesale_price")
    wholesale_min_qty = offer.get("wholesale_min_qty")
    apply_wholesale = (
        use_wholesale
        and wholesale_price is not None
        and wholesale_min_qty is not None
        and quantity >= int(wholesale_min_qty)
        and float(wholesale_price) < base_price
    )
    unit_paid = float(wholesale_price) if apply_wholesale else base_price
    return CartLineAssignment(
        product_id=product_id,
        product_name=product_name,
        sku_link_id=int(offer["sku_link_id"]),
        store_slug=str(offer["store_slug"]),
        store_name=str(offer["store_name"]),
        pickup_branch_name=offer.get("pickup_branch_name"),
        branch_address=offer.get("branch_address"),
        branch_neighborhood=offer.get("branch_neighborhood"),
        latitude=offer.get("latitude"),
        longitude=offer.get("longitude"),
        maps_url=offer.get("maps_url")
        or build_maps_url(offer.get("latitude"), offer.get("longitude")),
        sku_id=str(offer["sku_id"]),
        title=str(offer["title"]),
        quantity=quantity,
        unit_price_paid=round(unit_paid, 2),
        line_subtotal=round(unit_paid * quantity, 2),
        wholesale_applied=apply_wholesale,
        wholesale_price=float(wholesale_price) if wholesale_price is not None else None,
        wholesale_min_qty=int(wholesale_min_qty) if wholesale_min_qty is not None else None,
        shipping_estimate=offer.get("shipping_estimate"),
        in_store_now=bool(offer.get("in_store_now")),
    )


def simulate_split_cart(
    compare_data: dict[str, Any],
    request: CartSimulateRequest,
) -> CartSimulateResponse:
    """Pure solver comparing single-store Click & Collect baskets vs. optimal multi-store split."""
    products_by_id = {int(p["product_id"]): p for p in compare_data.get("products", [])}
    stores = compare_data.get("stores", [])

    coalesced_qty: dict[int, int] = {}
    ordered_pids: list[int] = []
    for item in request.items:
        if item.product_id not in products_by_id:
            raise ValueError(f"Product {item.product_id} not found")
        if item.product_id not in coalesced_qty:
            coalesced_qty[item.product_id] = 0
            ordered_pids.append(item.product_id)
        coalesced_qty[item.product_id] += item.quantity

    single_options: list[CartSingleStoreOption] = []
    for store in stores:
        slug = str(store["slug"])
        store_name = str(store["name"])
        branch_name: str | None = None
        branch_address: str | None = None
        branch_neighborhood: str | None = None
        latitude: float | None = None
        longitude: float | None = None
        maps_url: str | None = None
        assigned_items: list[CartLineAssignment] = []
        missing_items: list[CartMissingItem] = []

        for pid in ordered_pids:
            prod = products_by_id[pid]
            qty = coalesced_qty[pid]
            store_offers = [o for o in prod.get("offers", []) if o["store_slug"] == slug]
            if not store_offers:
                missing_items.append(
                    CartMissingItem(
                        product_id=pid,
                        product_name=str(prod["name"]),
                        quantity=qty,
                        reason="not_linked",
                    )
                )
                continue

            for o in store_offers:
                if branch_name is None and o.get("pickup_branch_name"):
                    branch_name = o.get("pickup_branch_name")
                if branch_address is None and o.get("branch_address"):
                    branch_address = o.get("branch_address")
                if branch_neighborhood is None and o.get("branch_neighborhood"):
                    branch_neighborhood = o.get("branch_neighborhood")
                if latitude is None and o.get("latitude") is not None:
                    latitude = o.get("latitude")
                if longitude is None and o.get("longitude") is not None:
                    longitude = o.get("longitude")
                if maps_url is None and o.get("maps_url"):
                    maps_url = o.get("maps_url")

            in_stock_offers = [
                o for o in store_offers if o.get("in_stock") and o.get("price") is not None
            ]
            if not in_stock_offers:
                missing_items.append(
                    CartMissingItem(
                        product_id=pid,
                        product_name=str(prod["name"]),
                        quantity=qty,
                        reason="out_of_stock",
                    )
                )
                continue

            eligible = [
                o
                for o in in_stock_offers
                if not request.in_store_only or bool(o.get("in_store_now"))
            ]
            if not eligible:
                missing_items.append(
                    CartMissingItem(
                        product_id=pid,
                        product_name=str(prod["name"]),
                        quantity=qty,
                        reason="not_in_store_now",
                    )
                )
                continue

            candidates = [
                _build_cart_assignment(
                    product_id=pid,
                    product_name=str(prod["name"]),
                    offer=o,
                    quantity=qty,
                    use_wholesale=request.use_wholesale,
                )
                for o in eligible
            ]
            best_line = min(
                candidates,
                key=lambda c: (c.line_subtotal, 0 if c.in_store_now else 1, c.sku_link_id),
            )
            assigned_items.append(best_line)

        total_price = round(sum(line.line_subtotal for line in assigned_items), 2)
        single_options.append(
            CartSingleStoreOption(
                store_slug=slug,
                store_name=store_name,
                pickup_branch_name=branch_name,
                branch_address=branch_address,
                branch_neighborhood=branch_neighborhood,
                latitude=latitude,
                longitude=longitude,
                maps_url=maps_url or build_maps_url(latitude, longitude),
                total_price=total_price,
                available_count=len(assigned_items),
                missing_count=len(missing_items),
                complete_coverage=(len(missing_items) == 0),
                items=assigned_items,
                missing_items=missing_items,
            )
        )

    best_single = (
        min(
            single_options,
            key=lambda opt: (-opt.available_count, opt.total_price, opt.store_slug),
        )
        if single_options
        else None
    )

    split_assignments_by_pid: dict[int, CartLineAssignment] = {}
    unavailable_items: list[CartMissingItem] = []

    for pid in ordered_pids:
        prod = products_by_id[pid]
        qty = coalesced_qty[pid]
        all_offers = prod.get("offers", [])
        if not all_offers:
            unavailable_items.append(
                CartMissingItem(
                    product_id=pid,
                    product_name=str(prod["name"]),
                    quantity=qty,
                    reason="not_linked",
                )
            )
            continue

        in_stock_offers = [
            o for o in all_offers if o.get("in_stock") and o.get("price") is not None
        ]
        if not in_stock_offers:
            unavailable_items.append(
                CartMissingItem(
                    product_id=pid,
                    product_name=str(prod["name"]),
                    quantity=qty,
                    reason="out_of_stock",
                )
            )
            continue

        eligible = [
            o
            for o in in_stock_offers
            if not request.in_store_only or bool(o.get("in_store_now"))
        ]
        if not eligible:
            unavailable_items.append(
                CartMissingItem(
                    product_id=pid,
                    product_name=str(prod["name"]),
                    quantity=qty,
                    reason="not_in_store_now",
                )
            )
            continue

        candidates = [
            _build_cart_assignment(
                product_id=pid,
                product_name=str(prod["name"]),
                offer=o,
                quantity=qty,
                use_wholesale=request.use_wholesale,
            )
            for o in eligible
        ]
        best_line = min(
            candidates,
            key=lambda c: (c.line_subtotal, 0 if c.in_store_now else 1, c.store_slug),
        )
        split_assignments_by_pid[pid] = best_line

    grouped: dict[str, list[CartLineAssignment]] = {}
    for pid in ordered_pids:
        line = split_assignments_by_pid.get(pid)
        if line is not None:
            grouped.setdefault(line.store_slug, []).append(line)

    store_groups: list[CartSplitStoreGroup] = []
    for slug, group_items in grouped.items():
        first = group_items[0]
        store_groups.append(
            CartSplitStoreGroup(
                store_slug=slug,
                store_name=first.store_name,
                pickup_branch_name=first.pickup_branch_name,
                branch_address=first.branch_address,
                branch_neighborhood=first.branch_neighborhood,
                latitude=first.latitude,
                longitude=first.longitude,
                maps_url=first.maps_url,
                store_subtotal=round(sum(i.line_subtotal for i in group_items), 2),
                items=group_items,
            )
        )

    split_total = round(sum(g.store_subtotal for g in store_groups), 2)
    optimal_split = CartOptimalSplit(
        total_price=split_total,
        store_count=len(store_groups),
        covered_count=len(split_assignments_by_pid),
        unavailable_count=len(unavailable_items),
        store_groups=store_groups,
        unavailable_items=unavailable_items,
    )

    savings = 0.0
    savings_pct = 0.0
    full_cart_only_via_split = False
    recommend_split = False

    if best_single is not None:
        if optimal_split.covered_count > best_single.available_count:
            full_cart_only_via_split = True
            recommend_split = True
            covered_pids = {item.product_id for item in best_single.items}
            split_subset_total = round(
                sum(
                    split_assignments_by_pid[pid].line_subtotal
                    for pid in covered_pids
                    if pid in split_assignments_by_pid
                ),
                2,
            )
            savings = round(max(0.0, best_single.total_price - split_subset_total), 2)
        else:
            savings = round(max(0.0, best_single.total_price - optimal_split.total_price), 2)
            recommend_split = optimal_split.store_count > 1 and savings > 0.0

        if best_single.total_price > 0 and savings > 0:
            savings_pct = round((savings / best_single.total_price) * 100.0, 2)

    return CartSimulateResponse(
        in_store_only=request.in_store_only,
        use_wholesale=request.use_wholesale,
        requested_item_count=len(ordered_pids),
        best_single_store=best_single,
        single_store_options=single_options,
        optimal_split=optimal_split,
        savings_vs_best_single=savings,
        savings_pct=savings_pct,
        recommend_split=recommend_split,
        full_cart_only_via_split=full_cart_only_via_split,
    )
