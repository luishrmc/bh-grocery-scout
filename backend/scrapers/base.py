"""Base protocols, normalized DTOs, and unit-price normalization for store adapters."""

from __future__ import annotations

import asyncio
import inspect
import math
import re
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

UnitType = Literal["kg", "L", "un"]

_MULTIPACK_RE = re.compile(
    r"(?<!\w)(\d+)\s*[xX*]\s*(\d+(?:[.,]\d+)?)\s*(kg|g|ml|l|un|unidades?|ovos?)\b",
    re.IGNORECASE,
)
_MASS_VOL_RE = re.compile(
    r"(?<!\w)(\d+(?:[.,]\d+)?)\s*(kg|g|ml|l)\b",
    re.IGNORECASE,
)
_SINGLE_UNIT_RE = re.compile(
    r"(?<!\w)(\d+(?:[.,]\d+)?)\s*(un|unidades?|ovos?)\b",
    re.IGNORECASE,
)
_PACK_COUNT_PATTERNS = (
    re.compile(
        r"(?<!\w)(\d+)\s*(?:unidades?|unid\.?|un|pcts?|pacotes?|fardos?|caixas?|cx|latas?|garrafas?|sach[eê]s?|potes?)\b",
        re.IGNORECASE,
    ),
    re.compile(r"(?<!\w)(?:c\/|com)\s*(\d+)\b", re.IGNORECASE),
    re.compile(
        r"(?<!\w)(?:kit|pack|combo|fardo|caixa|cx)\s+(?:c\/\s*|com\s+)?(\d+)\b",
        re.IGNORECASE,
    ),
    re.compile(r"(?<!\w)(\d+)(?:[xX*]|\s+[xX*](?!\w))(?!\s*\d)", re.IGNORECASE),
)


class StoreAdapterError(Exception):
    """Raised when a store adapter encounters HTTP, transport, or payload errors."""


class StoreSessionConfig(BaseModel):
    """Cached Click & Collect branch/session parameters for a store."""

    store_slug: str
    base_url: str
    cep: str
    pickup_point_id: str | None = None
    pickup_point_name: str | None = None
    pickup_branch_name: str | None = None
    pickup_point_pinned: bool = True
    branch_address: str | None = None
    branch_neighborhood: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    home_lat: float | None = None
    home_lng: float | None = None
    maps_url: str | None = None
    seller_id: str = "1"
    sales_channel: str = "1"
    region_id: str | None = None
    user_agent: str | None = None
    cookies: dict[str, str] = Field(default_factory=dict)


PickupSession = StoreSessionConfig


def normalize_wgs84_coords(
    latitude: Any, longitude: Any
) -> tuple[float, float] | None:
    """Validate and normalize finite non-zero WGS84 (latitude, longitude) coordinates."""
    if latitude is None or longitude is None:
        return None
    if isinstance(latitude, bool) or isinstance(longitude, bool):
        return None
    try:
        lat = float(latitude)
        lng = float(longitude)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lng)):
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        return None
    if lat == 0.0 and lng == 0.0:
        return None
    return (lat, lng)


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
    return 6371.0 * c


def build_maps_url(latitude: float | None, longitude: float | None) -> str | None:
    """Build a Google Maps search URL from finite non-zero WGS84 coordinates."""
    coords = normalize_wgs84_coords(latitude, longitude)
    if coords is None:
        return None
    lat, lng = coords
    return f"https://www.google.com/maps/search/?api=1&query={lat},{lng}"


class CatalogCandidate(BaseModel):
    """Normalized catalog SKU candidate prior to Click & Collect simulation."""

    sku_id: str
    product_id: str
    title: str
    brand: str | None = None
    seller_id: str = "1"
    measurement_unit: str | None = None
    unit_multiplier: float = 1.0
    image_url: str | None = None
    product_url: str | None = None
    public_url: str | None = None
    wholesale_min_qty: int | None = None


class UnitNorm(BaseModel):
    """Normalized unit price (R$/kg, R$/L, or R$/un)."""

    unit_price: float
    unit_type: UnitType


class PickupQuote(BaseModel):
    """Verified Click & Collect (pickup-in-point) quote for a single SKU."""

    store_slug: str
    sku_id: str
    seller_id: str
    pickup_point_id: str | None = None
    pickup_branch_name: str | None = None
    delivery_channel: Literal["pickup-in-point"] = "pickup-in-point"
    in_stock: bool
    shipping_estimate: str | None = None
    in_store_now: bool = False
    price: float | None = None
    list_price: float | None = None
    unit_price: float | None = None
    unit_type: UnitType | None = None
    wholesale_price: float | None = None
    wholesale_min_qty: int | None = None
    public_url: str | None = None
    scraped_date: str


def is_in_store_estimate(shipping_estimate: str | None) -> bool:
    """Return True when VTEX shippingEstimate indicates immediate shelf pickup (0bd, *h, or *m)."""
    est = (shipping_estimate or "").strip().lower()
    if not est:
        return False
    return est == "0bd" or bool(re.fullmatch(r"\d+(?:\.\d+)?[hm]", est))


def _to_base_units(quantity: float, raw_unit: str) -> tuple[float, UnitType] | None:
    unit = raw_unit.strip().lower()
    if quantity <= 0:
        return None
    if unit == "kg":
        return quantity, "kg"
    if unit == "g":
        return quantity / 1000.0, "kg"
    if unit == "l":
        return quantity, "L"
    if unit == "ml":
        return quantity / 1000.0, "L"
    if unit in {"un", "unidade", "unidades", "ovo", "ovos"}:
        return quantity, "un"
    return None


def _extract_detached_pack_count(text: str) -> int | None:
    """Return the first explicit pack multiplier (>= 1) from remaining title text."""
    for pattern in _PACK_COUNT_PATTERNS:
        match = pattern.search(text)
        if match:
            try:
                count = int(match.group(1))
                if count >= 1:
                    return count
            except ValueError:
                continue
    return None


def extract_pack_units(
    title: str,
    measurement_unit: str | None = None,
    unit_multiplier: float = 1.0,
) -> tuple[float, UnitType] | None:
    """Extract total normalized (quantity, unit_type) from title or VTEX unit metadata."""
    try:
        multipack_match = _MULTIPACK_RE.search(title)
        if multipack_match:
            count = float(multipack_match.group(1))
            per_unit = float(multipack_match.group(2).replace(",", "."))
            if count > 0:
                parsed = _to_base_units(count * per_unit, multipack_match.group(3))
                if parsed is not None and parsed[0] > 0:
                    return parsed

        mass_vol_match = _MASS_VOL_RE.search(title)
        if mass_vol_match:
            qty = float(mass_vol_match.group(1).replace(",", "."))
            parsed = _to_base_units(qty, mass_vol_match.group(2))
            if parsed is not None and parsed[0] > 0:
                remaining = f"{title[:mass_vol_match.start()]} {title[mass_vol_match.end():]}"
                pack_count = _extract_detached_pack_count(remaining)
                total_qty = parsed[0] * pack_count if pack_count is not None else parsed[0]
                return total_qty, parsed[1]

        single_match = _SINGLE_UNIT_RE.search(title)
        if single_match:
            qty = float(single_match.group(1).replace(",", "."))
            parsed = _to_base_units(qty, single_match.group(2))
            if parsed is not None and parsed[0] > 0:
                return parsed

        if measurement_unit and unit_multiplier > 0:
            parsed = _to_base_units(unit_multiplier, measurement_unit)
            if parsed is not None and parsed[0] > 0:
                if parsed[1] in {"kg", "L"}:
                    pack_count = _extract_detached_pack_count(title)
                    if pack_count is not None:
                        return parsed[0] * pack_count, parsed[1]
                return parsed

        fallback_count = _extract_detached_pack_count(title)
        if fallback_count is not None:
            return float(fallback_count), "un"
    except (ValueError, ZeroDivisionError):
        return None

    return None


def normalize_unit_price(
    price: float | None,
    title: str,
    measurement_unit: str | None = None,
    unit_multiplier: float = 1.0,
) -> UnitNorm | None:
    """Normalize package price into R$/kg, R$/L, or R$/un from title or VTEX unit metadata."""
    if price is None or price <= 0:
        return None

    parsed = extract_pack_units(
        title,
        measurement_unit=measurement_unit,
        unit_multiplier=unit_multiplier,
    )
    if parsed is None or parsed[0] <= 0:
        return None

    return UnitNorm(unit_price=round(price / parsed[0], 2), unit_type=parsed[1])


@runtime_checkable
class StoreAdapter(Protocol):
    """Async protocol implemented by all Click & Collect store adapters."""

    async def resolve_pickup_session(
        self,
        cep: str,
        pickup_point_id: str | None = None,
        *,
        home_lat: float | None = None,
        home_lng: float | None = None,
    ) -> StoreSessionConfig: ...

    async def search_catalog(
        self, query: str, session: StoreSessionConfig, limit: int = 10
    ) -> list[CatalogCandidate]: ...

    async def quote_pickup(
        self,
        candidate: CatalogCandidate,
        session: StoreSessionConfig,
        quantity: int = 1,
        *,
        home_lat: float | None = None,
        home_lng: float | None = None,
    ) -> PickupQuote: ...

    async def quote_pickup_batch(
        self,
        candidates: list[CatalogCandidate],
        session: StoreSessionConfig,
        quantity: int = 1,
        *,
        home_lat: float | None = None,
        home_lng: float | None = None,
    ) -> list[PickupQuote]:
        """Default fallback quoting candidates concurrently via quote_pickup."""
        if not candidates:
            return []
        sem = asyncio.Semaphore(5)

        async def _quote_one(cand: CatalogCandidate) -> PickupQuote:
            async with sem:
                kwargs: dict[str, Any] = {}
                if quantity != 1:
                    kwargs["quantity"] = quantity
                if home_lat is not None or home_lng is not None:
                    kwargs["home_lat"] = home_lat
                    kwargs["home_lng"] = home_lng
                return await self.quote_pickup(cand, session, **kwargs)

        return list(await asyncio.gather(*(_quote_one(cand) for cand in candidates)))


def _accepts_kwarg(fn: Any, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return name in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


async def invoke_resolve_pickup_session(
    adapter: StoreAdapter,
    cep: str,
    pickup_point_id: str | None = None,
    *,
    home_lat: float | None = None,
    home_lng: float | None = None,
) -> StoreSessionConfig:
    """Call adapter.resolve_pickup_session, forwarding home_lat/home_lng when supported."""
    fn = adapter.resolve_pickup_session
    kwargs: dict[str, Any] = {}
    if pickup_point_id is not None and _accepts_kwarg(fn, "pickup_point_id"):
        kwargs["pickup_point_id"] = pickup_point_id
    if (home_lat is not None or home_lng is not None) and (
        _accepts_kwarg(fn, "home_lat") and _accepts_kwarg(fn, "home_lng")
    ):
        kwargs["home_lat"] = home_lat
        kwargs["home_lng"] = home_lng
    return await fn(cep, **kwargs)


async def invoke_quote_pickup_batch(
    adapter: StoreAdapter,
    candidates: list[CatalogCandidate],
    session: StoreSessionConfig,
    quantity: int = 1,
    *,
    home_lat: float | None = None,
    home_lng: float | None = None,
) -> list[PickupQuote]:
    """Call adapter.quote_pickup_batch if defined, else fall back to StoreAdapter.quote_pickup_batch."""
    if not candidates:
        return []
    batch_fn = getattr(adapter, "quote_pickup_batch", None)
    if callable(batch_fn):
        kwargs: dict[str, Any] = {}
        if quantity != 1:
            kwargs["quantity"] = quantity
        if (home_lat is not None or home_lng is not None) and (
            _accepts_kwarg(batch_fn, "home_lat") and _accepts_kwarg(batch_fn, "home_lng")
        ):
            kwargs["home_lat"] = home_lat
            kwargs["home_lng"] = home_lng
        return await batch_fn(candidates, session, **kwargs)
    return await StoreAdapter.quote_pickup_batch(
        adapter,
        candidates,
        session,
        quantity=quantity,
        home_lat=home_lat,
        home_lng=home_lng,
    )
