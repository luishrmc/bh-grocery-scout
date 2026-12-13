"""Pydantic v2 request and response models for the BH Grocery Scout API."""

from __future__ import annotations

import csv
import io
import itertools
import math
import urllib.parse
from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.scrapers.base import build_maps_url, normalize_wgs84_coords

DEFAULT_HOME_ADDRESS = "R. Barão de Nepomuceno, 38, Belo Horizonte - MG"
DEFAULT_HOME_CEP = "31270110"
DEFAULT_HOME_LAT = -19.8634
DEFAULT_HOME_LNG = -43.9667
DEFAULT_TRANSPORT_COST_PER_KM = 1.20
DEFAULT_USER_SETTINGS: dict[str, Any] = {
    "id": 1,
    "home_address": DEFAULT_HOME_ADDRESS,
    "cep": DEFAULT_HOME_CEP,
    "home_lat": DEFAULT_HOME_LAT,
    "home_lng": DEFAULT_HOME_LNG,
    "transport_cost_per_km": DEFAULT_TRANSPORT_COST_PER_KM,
}
FulfillmentMode = Literal["pickup", "delivery"]
EARTH_RADIUS_KM = 6371.0
URBAN_ROAD_FACTOR = 1.25
BH_AVG_SPEED_KMH = 28.0
STALE_MANUAL_PRICE_DAYS = 14
NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"


async def geocode_address_nominatim(
    address: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> tuple[float, float] | None:
    """Geocode a Brazilian street address via OpenStreetMap Nominatim; return (lat, lng) or None."""
    cleaned = address.strip()
    if not cleaned:
        return None
    params = {
        "q": cleaned,
        "format": "json",
        "limit": "1",
        "countrycodes": "br",
    }
    headers = {"User-Agent": "bh-grocery-scout/1.0 (local-first-app)"}
    owns_client = client is None
    http = client if client is not None else httpx.AsyncClient(timeout=5.0)
    try:
        resp = await http.get(
            NOMINATIM_SEARCH_URL,
            params=params,
            headers=headers,
            timeout=5.0,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        if not isinstance(data, list) or not data:
            return None
        first = data[0]
        if not isinstance(first, dict):
            return None
        lat = float(first["lat"])
        lng = float(first["lon"])
        return normalize_wgs84_coords(lat, lng)
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        return None
    finally:
        if owns_client:
            await http.aclose()


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Return spherical great-circle Haversine distance in kilometers."""
    phi1, lambda1 = math.radians(lat1), math.radians(lng1)
    phi2, lambda2 = math.radians(lat2), math.radians(lng2)
    dphi = phi2 - phi1
    dlambda = lambda2 - lambda1
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * (math.sin(dlambda / 2.0) ** 2)
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_KM * c


def road_distance_km(
    lat1: float | None,
    lng1: float | None,
    lat2: float | None,
    lng2: float | None,
) -> float | None:
    """Return BH urban road-adjusted distance (1.25x Haversine) or None if coords missing."""
    origin = normalize_wgs84_coords(lat1, lng1)
    dest = normalize_wgs84_coords(lat2, lng2)
    if origin is None or dest is None:
        return None
    dist = haversine_km(origin[0], origin[1], dest[0], dest[1]) * URBAN_ROAD_FACTOR
    return round(dist, 2)


def estimate_drive_minutes(distance_km: float | None) -> int | None:
    """Estimate urban drive time in minutes at 28.0 km/h average city speed."""
    if distance_km is None:
        return None
    if distance_km <= 0.0:
        return 0
    return max(1, round((distance_km / BH_AVG_SPEED_KMH) * 60.0))


def build_directions_url(
    origin_lat: float | None,
    origin_lng: float | None,
    dest_lat: float | None,
    dest_lng: float | None,
    *,
    origin_address: str | None = None,
) -> str | None:
    """Build a Google Maps driving directions URL from origin address (or coords) to store."""
    dest = normalize_wgs84_coords(dest_lat, dest_lng)
    if dest is None:
        return None
    cleaned_address = origin_address.strip() if isinstance(origin_address, str) else ""
    if cleaned_address:
        origin_param = urllib.parse.quote(cleaned_address, safe="")
    else:
        origin = normalize_wgs84_coords(origin_lat, origin_lng)
        if origin is None:
            return None
        origin_param = f"{origin[0]},{origin[1]}"
    return (
        "https://www.google.com/maps/dir/?api=1"
        f"&origin={origin_param}"
        f"&destination={dest[0]},{dest[1]}"
        "&travelmode=driving"
    )


def compute_store_travel(
    latitude: float | None,
    longitude: float | None,
    user_settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute one-way road distance, drive time, and Google Maps directions URL."""
    settings = user_settings or DEFAULT_USER_SETTINGS
    o_lat = settings.get("home_lat", DEFAULT_HOME_LAT)
    o_lng = settings.get("home_lng", DEFAULT_HOME_LNG)
    dist = road_distance_km(o_lat, o_lng, latitude, longitude)
    return {
        "distance_km": dist,
        "drive_minutes": estimate_drive_minutes(dist),
        "directions_url": build_directions_url(
            o_lat,
            o_lng,
            latitude,
            longitude,
            origin_address=settings.get("home_address"),
        ),
    }


def _leg_road_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    return haversine_km(a[0], a[1], b[0], b[1]) * URBAN_ROAD_FACTOR


def compute_optimal_loop_km(
    home_lat: float,
    home_lng: float,
    stops: list[tuple[float, float]],
) -> float:
    """Compute shortest closed-loop road-adjusted distance Home -> stops -> Home."""
    if not stops:
        return 0.0
    origin = (home_lat, home_lng)
    if len(stops) <= 7:
        best_total: float | None = None
        for perm in itertools.permutations(stops):
            total = _leg_road_km(origin, perm[0])
            for idx in range(len(perm) - 1):
                total += _leg_road_km(perm[idx], perm[idx + 1])
            total += _leg_road_km(perm[-1], origin)
            if best_total is None or total < best_total:
                best_total = total
        assert best_total is not None
        return round(best_total, 2)

    remaining = list(stops)
    current = origin
    total = 0.0
    while remaining:
        next_idx = min(
            range(len(remaining)),
            key=lambda i: _leg_road_km(current, remaining[i]),
        )
        next_stop = remaining.pop(next_idx)
        total += _leg_road_km(current, next_stop)
        current = next_stop
    total += _leg_road_km(current, origin)
    return round(total, 2)

AISLE_CATEGORIES: tuple[str, ...] = (
    "Mercearia & Grãos",
    "Açougue & Peixaria",
    "Frios & Laticínios",
    "Hortifrúti",
    "Padaria & Matinais",
    "Bebidas",
    "Limpeza",
    "Higiene & Perfumaria",
)

AisleCategory = Literal[
    "Mercearia & Grãos",
    "Açougue & Peixaria",
    "Frios & Laticínios",
    "Hortifrúti",
    "Padaria & Matinais",
    "Bebidas",
    "Limpeza",
    "Higiene & Perfumaria",
]


def _normalize_optional_category(value: Any) -> Any:
    """Strip optional string values and coerce empty strings to None."""
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return value


def _strip_required_text(value: Any) -> Any:
    """Strip whitespace on text values so blank strings fail min_length validation."""
    if isinstance(value, str):
        return value.strip()
    return value


class StoreSummary(BaseModel):
    """Configured grocery store metadata."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    slug: str
    name: str
    base_url: str
    adapter_type: str
    source_type: Literal["vtex", "manual"] = "vtex"
    min_order_pickup: float = 0.0
    min_order_delivery: float = 0.0
    base_delivery_fee: float | None = None
    free_delivery_above: float | None = None


class StoreRulesUpdate(BaseModel):
    """Partial update payload for store minimum-order and delivery fee rules."""

    min_order_pickup: float | None = Field(default=None, ge=0.0, le=100000.0)
    min_order_delivery: float | None = Field(default=None, ge=0.0, le=100000.0)
    base_delivery_fee: float | None = Field(default=None, ge=0.0, le=10000.0)
    free_delivery_above: float | None = Field(default=None, ge=0.0, le=100000.0)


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
    source_type: Literal["vtex", "manual"] = "vtex"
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
    category: AisleCategory | None = None
    sku_links: list[SkuLinkCreate] = Field(default_factory=list)

    @field_validator("name", "target_query", mode="before")
    @classmethod
    def _strip_text_fields(cls, value: Any) -> Any:
        return _strip_required_text(value)

    @field_validator("category", mode="before")
    @classmethod
    def _validate_category(cls, value: Any) -> Any:
        return _normalize_optional_category(value)


class ProductUpdate(BaseModel):
    """Partial update payload for a tracked watchlist product."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    target_query: str | None = Field(default=None, min_length=1, max_length=200)
    unit_type: str | None = None
    category: AisleCategory | None = None

    @field_validator("name", "target_query", mode="before")
    @classmethod
    def _strip_text_fields(cls, value: Any) -> Any:
        return _strip_required_text(value)

    @field_validator("category", mode="before")
    @classmethod
    def _validate_category(cls, value: Any) -> Any:
        return _normalize_optional_category(value)


class ProductResponse(BaseModel):
    """Watchlist product with linked store SKUs."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    target_query: str
    unit_type: str | None = None
    category: str | None = None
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


class UserSettingsUpdate(BaseModel):
    """Partial or full update payload for singleton home origin settings (id = 1)."""

    home_address: str | None = Field(default=None, min_length=1, max_length=300)
    cep: str | None = Field(default=None, min_length=8, max_length=16)
    home_lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    home_lng: float | None = Field(default=None, ge=-180.0, le=180.0)
    transport_cost_per_km: float | None = Field(default=None, ge=0.0, le=100.0)

    @field_validator("home_address", "cep", mode="before")
    @classmethod
    def _strip_text(cls, value: Any) -> Any:
        return _strip_required_text(value)


class UserSettingsResponse(BaseModel):
    """Persisted singleton home origin configuration."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    home_address: str
    cep: str
    home_lat: float
    home_lng: float
    transport_cost_per_km: float = DEFAULT_TRANSPORT_COST_PER_KM
    updated_at: str


class ManualStoreCreate(BaseModel):
    """Create a manual neighborhood market (source_type='manual') and branch metadata."""

    name: str = Field(..., min_length=1, max_length=120)
    slug: str | None = Field(default=None, min_length=2, max_length=64)
    branch_name: str | None = Field(default=None, max_length=120)
    branch_address: str | None = Field(default=None, max_length=240)
    branch_neighborhood: str | None = Field(default=None, max_length=120)
    cep: str = Field(default=DEFAULT_HOME_CEP, min_length=8, max_length=16)
    latitude: float | None = Field(default=None, ge=-90.0, le=90.0)
    longitude: float | None = Field(default=None, ge=-180.0, le=180.0)
    base_url: str | None = Field(default=None, max_length=300)
    min_order_pickup: float = Field(default=0.0, ge=0.0, le=100000.0)
    min_order_delivery: float = Field(default=0.0, ge=0.0, le=100000.0)
    base_delivery_fee: float | None = Field(default=None, ge=0.0, le=10000.0)
    free_delivery_above: float | None = Field(default=None, ge=0.0, le=100000.0)

    @field_validator("name", "cep", mode="before")
    @classmethod
    def _strip_required(cls, value: Any) -> Any:
        return _strip_required_text(value)

    @field_validator(
        "slug",
        "branch_name",
        "branch_address",
        "branch_neighborhood",
        "base_url",
        mode="before",
    )
    @classmethod
    def _strip_optional(cls, value: Any) -> Any:
        return _normalize_optional_category(value)


class ManualPriceRequest(BaseModel):
    """Log or update a manual market price snapshot for a new or existing watchlist product."""

    store_slug: str = Field(..., min_length=1)
    product_id: int | None = None
    product_name: str | None = Field(default=None, min_length=1, max_length=200)
    category: AisleCategory | None = None
    sku_id: str | None = Field(default=None, min_length=1, max_length=80)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    price: float | None = Field(default=None, gt=0)
    unit_price: float | None = Field(default=None, gt=0)
    unit_type: Literal["kg", "L", "un"] | None = None
    measurement_unit: str | None = None
    unit_multiplier: float = Field(default=1.0, gt=0)
    wholesale_price: float | None = Field(default=None, gt=0)
    wholesale_min_qty: int | None = Field(default=None, ge=2, le=999)
    in_stock: bool = True
    scraped_date: str | None = None
    replace_today: bool = False

    @field_validator("store_slug", mode="before")
    @classmethod
    def _strip_store_slug(cls, value: Any) -> Any:
        return _strip_required_text(value)

    @field_validator(
        "product_name",
        "sku_id",
        "title",
        "measurement_unit",
        "category",
        "scraped_date",
        mode="before",
    )
    @classmethod
    def _strip_optional_fields(cls, value: Any) -> Any:
        return _normalize_optional_category(value)


class StoreSessionResponse(BaseModel):
    """Persisted Click & Collect session configuration for a store."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    store_id: int
    store_slug: str
    store_name: str
    base_url: str
    source_type: Literal["vtex", "manual"] = "vtex"
    min_order_pickup: float = 0.0
    min_order_delivery: float = 0.0
    base_delivery_fee: float | None = None
    free_delivery_above: float | None = None
    cep: str
    pickup_point_id: str | None = None
    pickup_branch_name: str | None = None
    branch_address: str | None = None
    branch_neighborhood: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    maps_url: str | None = None
    distance_km: float | None = None
    drive_minutes: int | None = None
    directions_url: str | None = None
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
    category: AisleCategory | None = None
    sku: PinSkuPayload

    @field_validator("category", mode="before")
    @classmethod
    def _validate_category(cls, value: Any) -> Any:
        return _normalize_optional_category(value)


class CompareStoreOffer(BaseModel):
    """Single store SKU offer with 30-day low and cheapest-offer analytics."""

    sku_link_id: int
    store_slug: str
    store_name: str
    source_type: Literal["vtex", "manual"] = "vtex"
    sku_id: str
    title: str
    public_url: str | None = None
    pickup_branch_name: str | None = None
    branch_address: str | None = None
    branch_neighborhood: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    maps_url: str | None = None
    distance_km: float | None = None
    drive_minutes: int | None = None
    directions_url: str | None = None
    latest_scraped_date: str | None = None
    price_age_days: int | None = None
    in_stock: bool = False
    shipping_estimate: str | None = None
    in_store_now: bool = False
    price: float | None = None
    list_price: float | None = None
    unit_price: float | None = None
    unit_type: str | None = None
    wholesale_price: float | None = None
    wholesale_min_qty: int | None = None
    measurement_unit: str | None = None
    unit_multiplier: float = 1.0
    min_30d_price: float | None = None
    min_30d_unit_price: float | None = None
    is_30d_low: bool = False
    delta_from_30d_low_pct: float | None = None
    is_cheapest_offer: bool = False
    is_best_unit_value: bool = False


class CompareProductRow(BaseModel):
    """Watchlist product comparison row across configured stores."""

    product_id: int
    name: str
    target_query: str
    unit_type: str | None = None
    category: str | None = None
    created_at: str
    best_store_slug: str | None = None
    best_sku_link_id: int | None = None
    best_price: float | None = None
    best_unit_price: float | None = None
    best_unit_type: str | None = None
    has_pack_size_variance: bool = False
    best_unit_value_store_slug: str | None = None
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
    source_type: Literal["vtex", "manual"] = "vtex"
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
    category: str | None = None
    days: int
    dates: list[str]
    series: list[HistorySeries]


class GroceryListItemCreate(BaseModel):
    """Request payload to add an item to the categorized grocery list."""

    name: str = Field(..., min_length=1, max_length=200)
    category: AisleCategory | None = None
    quantity: int = Field(default=1, ge=1, le=99)
    product_id: int | None = None
    checked: bool = False
    notes: str | None = Field(default=None, max_length=300)

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: Any) -> Any:
        return _strip_required_text(value)

    @field_validator("category", "notes", mode="before")
    @classmethod
    def _normalize_optional_fields(cls, value: Any) -> Any:
        return _normalize_optional_category(value)


class GroceryListItemUpdate(BaseModel):
    """Partial update payload for an existing grocery list item."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    category: AisleCategory | None = None
    quantity: int | None = Field(default=None, ge=1, le=99)
    product_id: int | None = None
    checked: bool | None = None
    notes: str | None = Field(default=None, max_length=300)

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: Any) -> Any:
        return _strip_required_text(value)

    @field_validator("category", "notes", mode="before")
    @classmethod
    def _normalize_optional_fields(cls, value: Any) -> Any:
        return _normalize_optional_category(value)


class GroceryListItemResponse(BaseModel):
    """Persisted categorized grocery list entry with optional watchlist link."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    category: str
    quantity: int
    product_id: int | None = None
    product_name: str | None = None
    product_target_query: str | None = None
    checked: bool
    notes: str | None = None
    created_at: str
    updated_at: str


class CartItemInput(BaseModel):
    """Single item quantity request for Click & Collect cart simulation."""

    product_id: int
    quantity: int = Field(default=1, ge=1, le=99)


class CartSimulateRequest(BaseModel):
    """Request payload for single-store vs. split-cart simulation."""

    items: list[CartItemInput] = Field(..., min_length=1)
    in_store_only: bool = False
    use_wholesale: bool = True
    fulfillment_mode: FulfillmentMode = "pickup"
    include_transport_cost: bool = True


class CartExportRequest(CartSimulateRequest):
    """Request payload for UTF-8 BOM CSV expense export of a simulated cart."""

    strategy: Literal["optimal_split", "best_single_store"] = "optimal_split"


class CartLineAssignment(BaseModel):
    """Assigned store SKU line item in a simulated basket."""

    product_id: int
    product_name: str
    category: str | None = None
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
    unit_type: str | None = None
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
    source_type: Literal["vtex", "manual"] = "vtex"
    pickup_branch_name: str | None = None
    branch_address: str | None = None
    branch_neighborhood: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    maps_url: str | None = None
    distance_km: float | None = None
    drive_minutes: int | None = None
    directions_url: str | None = None
    round_trip_km: float | None = None
    round_trip_minutes: int | None = None
    total_price: float
    items_subtotal: float = 0.0
    transport_fee: float = 0.0
    delivery_fee: float = 0.0
    fee_total: float = 0.0
    landed_total: float = 0.0
    min_order_required: float = 0.0
    below_min_order: bool = False
    min_order_shortfall: float = 0.0
    available_count: int
    missing_count: int
    complete_coverage: bool
    items: list[CartLineAssignment] = Field(default_factory=list)
    missing_items: list[CartMissingItem] = Field(default_factory=list)


class CartSplitStoreGroup(BaseModel):
    """Per-store pickup breakdown in the optimal split-cart plan."""

    store_slug: str
    store_name: str
    source_type: Literal["vtex", "manual"] = "vtex"
    pickup_branch_name: str | None = None
    branch_address: str | None = None
    branch_neighborhood: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    maps_url: str | None = None
    distance_km: float | None = None
    drive_minutes: int | None = None
    directions_url: str | None = None
    store_subtotal: float
    transport_fee: float = 0.0
    delivery_fee: float = 0.0
    fee_total: float = 0.0
    landed_total: float = 0.0
    min_order_required: float = 0.0
    below_min_order: bool = False
    min_order_shortfall: float = 0.0
    items: list[CartLineAssignment] = Field(default_factory=list)


class CartOptimalSplit(BaseModel):
    """Optimal multi-store Click & Collect split-cart plan."""

    total_price: float
    items_subtotal: float = 0.0
    transport_fee: float = 0.0
    delivery_fee: float = 0.0
    fee_total: float = 0.0
    landed_total: float = 0.0
    extra_detour_cost: float | None = None
    below_min_order: bool = False
    min_order_shortfall: float = 0.0
    store_count: int
    covered_count: int
    unavailable_count: int
    total_route_km: float | None = None
    total_drive_minutes: int | None = None
    extra_detour_km: float | None = None
    extra_detour_minutes: int | None = None
    store_groups: list[CartSplitStoreGroup] = Field(default_factory=list)
    unavailable_items: list[CartMissingItem] = Field(default_factory=list)


class CartSimulateResponse(BaseModel):
    """Comparison of single-store options vs. optimal Click & Collect split-cart."""

    in_store_only: bool
    use_wholesale: bool
    fulfillment_mode: FulfillmentMode = "pickup"
    include_transport_cost: bool = True
    transport_cost_per_km: float = DEFAULT_TRANSPORT_COST_PER_KM
    requested_item_count: int
    best_single_store: CartSingleStoreOption | None = None
    single_store_options: list[CartSingleStoreOption] = Field(default_factory=list)
    optimal_split: CartOptimalSplit
    savings_vs_best_single: float
    savings_pct: float
    recommend_split: bool
    full_cart_only_via_split: bool
    extra_detour_km: float | None = None
    extra_detour_minutes: int | None = None
    extra_detour_cost: float | None = None


def enrich_sessions_travel(
    sessions: list[dict[str, Any]],
    user_settings: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Attach BH travel distance, drive minutes, and directions_url to store sessions."""
    origin = user_settings or DEFAULT_USER_SETTINGS
    enriched: list[dict[str, Any]] = []
    for sess in sessions:
        item = dict(sess)
        item.setdefault("source_type", "vtex")
        item.update(
            compute_store_travel(
                item.get("latitude"),
                item.get("longitude"),
                user_settings=origin,
            )
        )
        enriched.append(item)
    return enriched


def enrich_compare_travel(
    compare_data: dict[str, Any],
    user_settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Attach BH travel metrics to every offer in a watchlist comparison payload."""
    origin = user_settings or DEFAULT_USER_SETTINGS
    enriched_products: list[dict[str, Any]] = []
    for prod in compare_data.get("products", []):
        prod_copy = dict(prod)
        enriched_offers: list[dict[str, Any]] = []
        for offer in prod.get("offers", []):
            offer_copy = dict(offer)
            offer_copy.setdefault("source_type", "vtex")
            offer_copy.update(
                compute_store_travel(
                    offer_copy.get("latitude"),
                    offer_copy.get("longitude"),
                    user_settings=origin,
                )
            )
            enriched_offers.append(offer_copy)
        prod_copy["offers"] = enriched_offers
        enriched_products.append(prod_copy)
    result = dict(compare_data)
    result["products"] = enriched_products
    return result


def allocate_centavos(total_brl: float, weights_brl: list[float]) -> list[float]:
    """Allocate a BRL total across weights in integer centavos with exact reconciliation on the final item."""
    if not weights_brl:
        return []
    total_cents = int(round(max(0.0, total_brl) * 100))
    if total_cents == 0:
        return [0.0] * len(weights_brl)
    weight_cents = [max(0, int(round(w * 100))) for w in weights_brl]
    weight_sum = sum(weight_cents)
    allocated: list[int] = []
    running = 0
    last_idx = len(weights_brl) - 1
    for idx, w_cents in enumerate(weight_cents):
        if idx == last_idx:
            share = total_cents - running
        elif weight_sum > 0:
            share = (total_cents * w_cents) // weight_sum
        else:
            share = 0
        allocated.append(share)
        running += share
    return [round(c / 100.0, 2) for c in allocated]


def _evaluate_min_order(
    subtotal: float,
    store_row: dict[str, Any],
    mode: FulfillmentMode,
) -> tuple[float, bool, float]:
    col = "min_order_pickup" if mode == "pickup" else "min_order_delivery"
    min_req = round(float(store_row.get(col) or 0.0), 2)
    below = bool(min_req > 0.0 and subtotal < min_req)
    shortfall = round(max(0.0, min_req - subtotal), 2) if below else 0.0
    return min_req, below, shortfall


def _compute_delivery_fee(subtotal: float, store_row: dict[str, Any]) -> float:
    if subtotal <= 0.0:
        return 0.0
    free_above = store_row.get("free_delivery_above")
    base_fee = store_row.get("base_delivery_fee")
    if free_above is not None and subtotal >= float(free_above):
        return 0.0
    if base_fee is not None:
        return round(float(base_fee), 2)
    return 0.0


def _build_cart_assignment(
    *,
    product_id: int,
    product_name: str,
    category: str | None = None,
    unit_type: str | None = None,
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
        category=category,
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
        unit_type=unit_type or offer.get("unit_type"),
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
    user_settings: dict[str, Any] | None = None,
) -> CartSimulateResponse:
    """Pure solver comparing single-store Click & Collect baskets vs. optimal multi-store split."""
    origin = user_settings or compare_data.get("user_settings") or DEFAULT_USER_SETTINGS
    raw_rate = origin.get("transport_cost_per_km")
    rate_per_km = float(raw_rate) if raw_rate is not None else DEFAULT_TRANSPORT_COST_PER_KM
    origin_coords = normalize_wgs84_coords(origin.get("home_lat"), origin.get("home_lng"))
    products_by_id = {int(p["product_id"]): p for p in compare_data.get("products", [])}
    stores = compare_data.get("stores", [])
    stores_by_slug = {str(s["slug"]): s for s in stores}
    offer_source_types: dict[str, str] = {}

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
        store_source_type = str(store.get("source_type") or "vtex")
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
                if o.get("source_type"):
                    offer_source_types.setdefault(slug, str(o["source_type"]))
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
                    category=prod.get("category"),
                    unit_type=o.get("unit_type") or prod.get("unit_type"),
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

        items_subtotal = round(sum(line.line_subtotal for line in assigned_items), 2)
        travel = compute_store_travel(latitude, longitude, user_settings=origin)
        one_way_km = travel["distance_km"]
        round_trip_km = round(2.0 * one_way_km, 2) if one_way_km is not None else None
        round_trip_minutes = estimate_drive_minutes(round_trip_km)

        min_req, below_min, shortfall = _evaluate_min_order(
            items_subtotal, store, request.fulfillment_mode
        )
        if request.fulfillment_mode == "pickup":
            delivery_fee = 0.0
            transport_fee = (
                round(round_trip_km * rate_per_km, 2)
                if (len(assigned_items) > 0 and request.include_transport_cost and round_trip_km is not None)
                else 0.0
            )
        else:
            transport_fee = 0.0
            delivery_fee = _compute_delivery_fee(items_subtotal, store)
        fee_total = round(transport_fee + delivery_fee, 2)
        landed_total = round(items_subtotal + fee_total, 2)

        resolved_source_type: Literal["vtex", "manual"] = (
            "manual"
            if (store_source_type == "manual" or offer_source_types.get(slug) == "manual")
            else "vtex"
        )
        single_options.append(
            CartSingleStoreOption(
                store_slug=slug,
                store_name=store_name,
                source_type=resolved_source_type,
                pickup_branch_name=branch_name,
                branch_address=branch_address,
                branch_neighborhood=branch_neighborhood,
                latitude=latitude,
                longitude=longitude,
                maps_url=maps_url or build_maps_url(latitude, longitude),
                distance_km=travel["distance_km"],
                drive_minutes=travel["drive_minutes"],
                directions_url=travel["directions_url"],
                round_trip_km=round_trip_km,
                round_trip_minutes=round_trip_minutes,
                total_price=items_subtotal,
                items_subtotal=items_subtotal,
                transport_fee=transport_fee,
                delivery_fee=delivery_fee,
                fee_total=fee_total,
                landed_total=landed_total,
                min_order_required=min_req,
                below_min_order=below_min,
                min_order_shortfall=shortfall,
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
            key=lambda opt: (-opt.available_count, opt.landed_total, opt.total_price, opt.store_slug),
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
        for o in all_offers:
            if o.get("source_type"):
                offer_source_types.setdefault(str(o["store_slug"]), str(o["source_type"]))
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
                category=prod.get("category"),
                unit_type=o.get("unit_type") or prod.get("unit_type"),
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
        group_travel = compute_store_travel(first.latitude, first.longitude, user_settings=origin)
        store_row = stores_by_slug.get(slug, {})
        raw_src = store_row.get("source_type") or offer_source_types.get(slug)
        group_source_type: Literal["vtex", "manual"] = (
            "manual" if raw_src == "manual" else "vtex"
        )
        group_subtotal = round(sum(i.line_subtotal for i in group_items), 2)
        g_min_req, g_below_min, g_shortfall = _evaluate_min_order(
            group_subtotal, store_row, request.fulfillment_mode
        )
        store_groups.append(
            CartSplitStoreGroup(
                store_slug=slug,
                store_name=first.store_name,
                source_type=group_source_type,
                pickup_branch_name=first.pickup_branch_name,
                branch_address=first.branch_address,
                branch_neighborhood=first.branch_neighborhood,
                latitude=first.latitude,
                longitude=first.longitude,
                maps_url=first.maps_url,
                distance_km=group_travel["distance_km"],
                drive_minutes=group_travel["drive_minutes"],
                directions_url=group_travel["directions_url"],
                store_subtotal=group_subtotal,
                min_order_required=g_min_req,
                below_min_order=g_below_min,
                min_order_shortfall=g_shortfall,
                items=group_items,
            )
        )

    total_route_km: float | None = None
    total_drive_minutes: int | None = None
    extra_detour_km: float | None = None
    extra_detour_minutes: int | None = None

    if len(store_groups) == 0:
        total_route_km = 0.0
        total_drive_minutes = 0
        extra_detour_km = 0.0
        extra_detour_minutes = 0
    elif origin_coords is not None:
        stop_coords: list[tuple[float, float]] = []
        all_valid = True
        for grp in store_groups:
            coords = normalize_wgs84_coords(grp.latitude, grp.longitude)
            if coords is None:
                all_valid = False
                break
            stop_coords.append(coords)
        if all_valid:
            total_route_km = compute_optimal_loop_km(
                origin_coords[0], origin_coords[1], stop_coords
            )
            total_drive_minutes = estimate_drive_minutes(total_route_km)
            if (
                best_single is not None
                and len(store_groups) == 1
                and store_groups[0].store_slug == best_single.store_slug
            ):
                extra_detour_km = 0.0
                extra_detour_minutes = 0
            elif (
                best_single is not None
                and best_single.round_trip_km is not None
                and best_single.round_trip_minutes is not None
                and total_drive_minutes is not None
            ):
                extra_detour_km = round(
                    max(0.0, total_route_km - best_single.round_trip_km), 2
                )
                extra_detour_minutes = max(
                    0, total_drive_minutes - best_single.round_trip_minutes
                )

    split_items_subtotal = round(sum(g.store_subtotal for g in store_groups), 2)
    extra_detour_cost: float | None
    if request.fulfillment_mode == "pickup":
        split_delivery_fee = 0.0
        split_transport_fee = (
            round(total_route_km * rate_per_km, 2)
            if (len(store_groups) > 0 and request.include_transport_cost and total_route_km is not None)
            else 0.0
        )
        allocated_group_fees = allocate_centavos(
            split_transport_fee, [g.store_subtotal for g in store_groups]
        )
        for grp, g_fee in zip(store_groups, allocated_group_fees):
            grp.transport_fee = g_fee
            grp.delivery_fee = 0.0
            grp.fee_total = g_fee
            grp.landed_total = round(grp.store_subtotal + grp.fee_total, 2)
        if extra_detour_km is None:
            extra_detour_cost = None
        elif not request.include_transport_cost:
            extra_detour_cost = 0.0
        else:
            extra_detour_cost = round(extra_detour_km * rate_per_km, 2)
    else:
        for grp in store_groups:
            grp.transport_fee = 0.0
            grp.delivery_fee = _compute_delivery_fee(
                grp.store_subtotal, stores_by_slug.get(grp.store_slug, {})
            )
            grp.fee_total = grp.delivery_fee
            grp.landed_total = round(grp.store_subtotal + grp.fee_total, 2)
        split_transport_fee = 0.0
        split_delivery_fee = round(sum(g.delivery_fee for g in store_groups), 2)
        extra_detour_cost = 0.0

    split_fee_total = round(split_transport_fee + split_delivery_fee, 2)
    split_landed_total = round(split_items_subtotal + split_fee_total, 2)
    split_below_min = any(g.below_min_order for g in store_groups)
    split_shortfall = round(sum(g.min_order_shortfall for g in store_groups), 2)

    optimal_split = CartOptimalSplit(
        total_price=split_items_subtotal,
        items_subtotal=split_items_subtotal,
        transport_fee=split_transport_fee,
        delivery_fee=split_delivery_fee,
        fee_total=split_fee_total,
        landed_total=split_landed_total,
        extra_detour_cost=extra_detour_cost,
        below_min_order=split_below_min,
        min_order_shortfall=split_shortfall,
        store_count=len(store_groups),
        covered_count=len(split_assignments_by_pid),
        unavailable_count=len(unavailable_items),
        total_route_km=total_route_km,
        total_drive_minutes=total_drive_minutes,
        extra_detour_km=extra_detour_km,
        extra_detour_minutes=extra_detour_minutes,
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
            savings = round(
                max(0.0, best_single.landed_total - (split_subset_total + optimal_split.fee_total)),
                2,
            )
        else:
            savings = round(max(0.0, best_single.landed_total - optimal_split.landed_total), 2)
            recommend_split = optimal_split.store_count > 1 and savings > 0.0

        if best_single.landed_total > 0 and savings > 0:
            savings_pct = round((savings / best_single.landed_total) * 100.0, 2)

    return CartSimulateResponse(
        in_store_only=request.in_store_only,
        use_wholesale=request.use_wholesale,
        fulfillment_mode=request.fulfillment_mode,
        include_transport_cost=request.include_transport_cost,
        transport_cost_per_km=rate_per_km,
        requested_item_count=len(ordered_pids),
        best_single_store=best_single,
        single_store_options=single_options,
        optimal_split=optimal_split,
        savings_vs_best_single=savings,
        savings_pct=savings_pct,
        recommend_split=recommend_split,
        full_cart_only_via_split=full_cart_only_via_split,
        extra_detour_km=extra_detour_km,
        extra_detour_minutes=extra_detour_minutes,
        extra_detour_cost=extra_detour_cost,
    )


def build_cart_export_csv(
    compare_data: dict[str, Any],
    request: CartExportRequest,
    user_settings: dict[str, Any] | None = None,
    as_of_date: str | None = None,
) -> tuple[str, str]:
    """Build UTF-8 BOM expense CSV content and attachment filename for a simulated cart."""
    sim = simulate_split_cart(compare_data, request, user_settings=user_settings)
    local_today_iso = datetime.now(ZoneInfo("America/Sao_Paulo")).date().isoformat()
    export_date = as_of_date or str(compare_data.get("as_of_date") or local_today_iso)
    filename = f"bh-grocery-scout-{export_date}.csv"

    if (
        request.strategy == "best_single_store"
        and sim.best_single_store is not None
        and sim.best_single_store.items
    ):
        selected_groups: list[tuple[str, float, list[CartLineAssignment]]] = [
            (
                sim.best_single_store.store_name,
                sim.best_single_store.fee_total,
                sim.best_single_store.items,
            )
        ]
        total_savings = 0.0
    else:
        selected_groups = [
            (grp.store_name, grp.fee_total, grp.items)
            for grp in sim.optimal_split.store_groups
            if grp.items
        ]
        total_savings = sim.savings_vs_best_single

    all_rows: list[tuple[str, CartLineAssignment, float]] = []
    for store_name, store_fee_brl, items in selected_groups:
        allocated_fees = allocate_centavos(
            store_fee_brl, [line.line_subtotal for line in items]
        )
        for line, alloc_fee in zip(items, allocated_fees):
            all_rows.append((store_name, line, alloc_fee))

    allocated_savings = allocate_centavos(
        total_savings,
        [line.line_subtotal for (_, line, _) in all_rows],
    )

    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "date",
            "store",
            "fulfillment_mode",
            "category",
            "product_name",
            "sku_title",
            "qty",
            "unit_type",
            "unit_price_brl",
            "item_subtotal_brl",
            "allocated_fee_brl",
            "line_total_brl",
            "estimated_savings_brl",
        ]
    )
    for (store_name, line, alloc_fee), alloc_saving in zip(all_rows, allocated_savings):
        writer.writerow(
            [
                export_date,
                store_name,
                sim.fulfillment_mode,
                line.category or "Uncategorized",
                line.product_name,
                line.title,
                str(line.quantity),
                line.unit_type or "",
                f"{line.unit_price_paid:.2f}",
                f"{line.line_subtotal:.2f}",
                f"{alloc_fee:.2f}",
                f"{round(line.line_subtotal + alloc_fee, 2):.2f}",
                f"{alloc_saving:.2f}",
            ]
        )
    return buf.getvalue(), filename
