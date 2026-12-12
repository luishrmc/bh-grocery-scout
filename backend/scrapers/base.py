"""Base protocols, normalized DTOs, and unit-price normalization for store adapters."""

from __future__ import annotations

import re
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

UnitType = Literal["kg", "L", "un"]

_MULTIPACK_RE = re.compile(
    r"(?<!\w)(\d+)\s*[xX*]\s*(\d+(?:[.,]\d+)?)\s*(kg|g|ml|l|un|unidades?|ovos?)\b",
    re.IGNORECASE,
)
_SINGLE_UNIT_RE = re.compile(
    r"(?<!\w)(\d+(?:[.,]\d+)?)\s*(kg|g|ml|l|un|unidades?|ovos?)\b",
    re.IGNORECASE,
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
    seller_id: str = "1"
    sales_channel: str = "1"
    region_id: str | None = None
    user_agent: str | None = None
    cookies: dict[str, str] = Field(default_factory=dict)


PickupSession = StoreSessionConfig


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
    price: float | None = None
    list_price: float | None = None
    unit_price: float | None = None
    unit_type: UnitType | None = None
    wholesale_price: float | None = None
    wholesale_min_qty: int | None = None
    public_url: str | None = None
    scraped_date: str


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


def normalize_unit_price(
    price: float | None,
    title: str,
    measurement_unit: str | None = None,
    unit_multiplier: float = 1.0,
) -> UnitNorm | None:
    """Normalize package price into R$/kg, R$/L, or R$/un from title or VTEX unit metadata."""
    if price is None or price <= 0:
        return None

    try:
        multipack_match = _MULTIPACK_RE.search(title)
        if multipack_match:
            count = float(multipack_match.group(1))
            per_unit = float(multipack_match.group(2).replace(",", "."))
            parsed = _to_base_units(count * per_unit, multipack_match.group(3))
            if parsed is not None and parsed[0] > 0:
                return UnitNorm(unit_price=round(price / parsed[0], 2), unit_type=parsed[1])

        single_match = _SINGLE_UNIT_RE.search(title)
        if single_match:
            qty = float(single_match.group(1).replace(",", "."))
            parsed = _to_base_units(qty, single_match.group(2))
            if parsed is not None and parsed[0] > 0:
                return UnitNorm(unit_price=round(price / parsed[0], 2), unit_type=parsed[1])

        if measurement_unit and unit_multiplier > 0:
            parsed = _to_base_units(unit_multiplier, measurement_unit)
            if parsed is not None and parsed[0] > 0:
                return UnitNorm(unit_price=round(price / parsed[0], 2), unit_type=parsed[1])
    except (ValueError, ZeroDivisionError):
        return None

    return None


@runtime_checkable
class StoreAdapter(Protocol):
    """Async protocol implemented by all Click & Collect store adapters."""

    async def resolve_pickup_session(
        self, cep: str, pickup_point_id: str | None = None
    ) -> StoreSessionConfig: ...

    async def search_catalog(
        self, query: str, session: StoreSessionConfig, limit: int = 10
    ) -> list[CatalogCandidate]: ...

    async def quote_pickup(
        self, candidate: CatalogCandidate, session: StoreSessionConfig, quantity: int = 1
    ) -> PickupQuote: ...
