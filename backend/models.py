"""Pydantic v2 request and response models for the BH Grocery Scout API."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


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
