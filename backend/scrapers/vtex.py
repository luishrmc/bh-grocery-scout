"""VTEX Click & Collect (pickup-in-point) store adapter and CLI probe."""

from __future__ import annotations

import argparse
import asyncio
import http.cookiejar
import json
import math
import os
import re
import unicodedata
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from backend.scrapers.base import (
    _MASS_VOL_RE,
    _SINGLE_UNIT_RE,
    CatalogCandidate,
    PickupQuote,
    StoreAdapterError,
    StoreSessionConfig,
    UnitType,
    _to_base_units,
    build_maps_url,
    extract_pack_units,
    haversine_km,
    invoke_resolve_pickup_session,
    is_in_store_estimate,
    normalize_unit_price,
    normalize_wgs84_coords,
)

_SAO_PAULO_TZ = ZoneInfo("America/Sao_Paulo")
_DEFAULT_TIMEOUT = 15.0
_BATCH_SIM_CHUNK_SIZE = 15
MAX_PREFERRED_PICKUP_DISTANCE_KM = 6.0
_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
}
HTTP_POOL_LIMITS = httpx.Limits(max_connections=40, max_keepalive_connections=20)


class _StatelessCookieJar(http.cookiejar.CookieJar):
    """CookieJar that ignores Set-Cookie headers so a shared pool never leaks CEP state."""

    def extract_cookies(self, response: Any, request: Any) -> None:
        return None

@dataclass(frozen=True, slots=True)
class VtexStorePreset:
    """Table-driven VTEX store configuration."""

    base_url: str
    public_origin: str | None = None
    sales_channel: str = "1"
    use_regions: bool = False
    use_intelligent_search: bool = False
    allow_unregioned_is_fallback: bool = True
    allow_catalog_fallback: bool = True
    probe_wholesale: bool = False


VTEX_STORE_PRESETS: dict[str, VtexStorePreset] = {
    "carrefour": VtexStorePreset(
        base_url="https://carrefourbrfood.vtexcommercestable.com.br",
        public_origin="https://mercado.carrefour.com.br",
        sales_channel="2",
        use_regions=True,
        use_intelligent_search=True,
        allow_unregioned_is_fallback=True,
        allow_catalog_fallback=True,
        probe_wholesale=False,
    ),
    "supernosso": VtexStorePreset(
        base_url="https://www.supernosso.com",
        public_origin=None,
        sales_channel="1",
        use_regions=False,
        use_intelligent_search=False,
        allow_unregioned_is_fallback=False,
        allow_catalog_fallback=True,
        probe_wholesale=False,
    ),
    "atacadao": VtexStorePreset(
        base_url="https://www.atacadao.com.br",
        public_origin=None,
        sales_channel="1",
        use_regions=True,
        use_intelligent_search=True,
        allow_unregioned_is_fallback=False,
        allow_catalog_fallback=False,
        probe_wholesale=True,
    ),
    "apoio": VtexStorePreset(
        base_url="https://www.apoioentrega.com",
        public_origin=None,
        sales_channel="5",
        use_regions=False,
        use_intelligent_search=False,
        allow_unregioned_is_fallback=False,
        allow_catalog_fallback=True,
        probe_wholesale=True,
    ),
}

DEFAULT_VTEX_STORES: dict[str, str] = {
    slug: preset.base_url for slug, preset in VTEX_STORE_PRESETS.items()
}

_DEFAULT_SALES_CHANNEL: dict[str, str] = {
    slug: preset.sales_channel
    for slug, preset in VTEX_STORE_PRESETS.items()
    if preset.sales_channel != "1"
}

_CARREFOUR_FOOD_ORIGIN = "https://carrefourbrfood.vtexcommercestable.com.br"
_CARREFOUR_PUBLIC_ORIGIN = "https://mercado.carrefour.com.br"


def _to_public_url(
    url: str | None,
    base_url: str | None = None,
    public_origin: str | None = None,
) -> str | None:
    if not url:
        return None
    origin = base_url or _CARREFOUR_FOOD_ORIGIN
    target_public = (
        public_origin
        if public_origin is not None
        else (_CARREFOUR_PUBLIC_ORIGIN if origin == _CARREFOUR_FOOD_ORIGIN else None)
    )
    if not target_public:
        return url
    if url.startswith(origin):
        return target_public + url[len(origin) :]
    http_origin = origin.replace("https://", "http://", 1)
    if url.startswith(http_origin):
        return target_public + url[len(http_origin) :]
    return url


def _parse_cookie_header(raw_cookie: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for part in raw_cookie.split(";"):
        chunk = part.strip()
        if not chunk or "=" not in chunk:
            continue
        name, value = chunk.split("=", 1)
        name = name.strip()
        if name:
            cookies[name] = value.strip()
    return cookies


def load_session_overrides(
    store_slug: str,
    session_cache_path: Path | None = None,
) -> tuple[dict[str, str], str | None]:
    """Load optional cookie and User-Agent overrides from JSON cache and env vars."""
    cookies: dict[str, str] = {}
    user_agent: str | None = None

    cache_path = session_cache_path
    if cache_path is None:
        env_cache = os.environ.get("SCOUT_SESSION_CACHE")
        if env_cache:
            cache_path = Path(env_cache)
        else:
            cache_path = (
                Path.home() / ".local" / "share" / "bh-grocery-scout" / "sessions" / f"{store_slug}.json"
            )

    if cache_path.is_file():
        try:
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = None
        if isinstance(payload, dict):
            raw_cookies = payload.get("cookies")
            if isinstance(raw_cookies, dict):
                cookies.update(
                    {str(k): str(v) for k, v in raw_cookies.items() if k and v is not None}
                )
            raw_cookie_header = payload.get("cookie_header")
            if isinstance(raw_cookie_header, str) and raw_cookie_header.strip():
                cookies.update(_parse_cookie_header(raw_cookie_header))
            raw_ua = payload.get("user_agent")
            if isinstance(raw_ua, str) and raw_ua.strip():
                user_agent = raw_ua.strip()

    slug_key = re.sub(r"[^A-Za-z0-9]", "_", store_slug).upper()
    env_cookie = os.environ.get(f"SCOUT_{slug_key}_COOKIE") or os.environ.get("COOKIE_HEADER")
    if env_cookie and env_cookie.strip():
        cookies.update(_parse_cookie_header(env_cookie))

    env_ua = os.environ.get(f"SCOUT_{slug_key}_USER_AGENT") or os.environ.get("USER_AGENT")
    if env_ua and env_ua.strip():
        user_agent = env_ua.strip()

    return cookies, user_agent


def _clean_cep(cep: str) -> str:
    digits = re.sub(r"\D", "", cep)
    if len(digits) != 8:
        raise StoreAdapterError(f"Invalid Brazilian CEP: {cep!r}")
    return digits


def _today_sao_paulo() -> str:
    return datetime.now(_SAO_PAULO_TZ).date().isoformat()


def _cents_to_brl(value: Any) -> float | None:
    if value is None:
        return None
    try:
        cents = float(value)
    except (TypeError, ValueError):
        return None
    if cents <= 0:
        return None
    return round(cents / 100.0, 2)


_PET_QUERY_TERMS = frozenset({"pet", "racao", "cao", "caes", "cachorro", "gato", "gatos"})
_UNIT_SPACE_RE = re.compile(r"(\d)\s+(kg|g|ml|l|un)\b")


def _normalize_text(text: str) -> str:
    ascii_text = (
        unicodedata.normalize("NFKD", text)
        .encode("ascii", "ignore")
        .decode("ascii")
        .lower()
    )
    ascii_text = ascii_text.replace(",", ".")
    return _UNIT_SPACE_RE.sub(r"\1\2", ascii_text)


def _is_category_mismatch(query: str, title: str, categories: list[Any]) -> bool:
    norm_query_tokens = set(_normalize_text(query).split())
    if norm_query_tokens & _PET_QUERY_TERMS:
        return False
    norm_cats = " ".join(_normalize_text(str(c)) for c in categories if c)
    if "/pet shop/" in norm_cats or "/pet/" in norm_cats:
        return True
    norm_title = _normalize_text(title)
    return norm_title.startswith("racao ") or "racao para caes" in norm_title or "racao para gatos" in norm_title


def _relevance_score(query: str, title: str) -> int:
    query_tokens = [tok for tok in _normalize_text(query).split() if tok]
    if not query_tokens:
        return 0
    norm_title = _normalize_text(title)
    return sum(1 for tok in query_tokens if tok in norm_title)


def _extract_query_pack(query: str) -> tuple[str, tuple[float, UnitType]] | None:
    """Split a query like 'arroz 5kg' into ('arroz', (5.0, 'kg')) when a unit token exists."""
    clean_query = query.strip()
    match = _MASS_VOL_RE.search(clean_query) or _SINGLE_UNIT_RE.search(clean_query)
    if not match:
        return None
    try:
        qty = float(match.group(1).replace(",", "."))
    except ValueError:
        return None
    parsed = _to_base_units(qty, match.group(2))
    if parsed is None:
        return None
    base_query = re.sub(
        r"\s+", " ", f"{clean_query[:match.start()]} {clean_query[match.end():]}"
    ).strip()
    if not base_query or base_query == clean_query:
        return None
    return base_query, parsed


def _candidate_pack_units(candidate: CatalogCandidate) -> tuple[float, UnitType] | None:
    """Extract normalized (quantity, unit_type) from candidate title or VTEX unit metadata."""
    return extract_pack_units(
        candidate.title,
        measurement_unit=candidate.measurement_unit,
        unit_multiplier=candidate.unit_multiplier,
    )


def _matches_pack_size(candidate: CatalogCandidate, target_pack: tuple[float, UnitType]) -> bool:
    cand_pack = _candidate_pack_units(candidate)
    if cand_pack is None:
        return False
    target_qty, target_unit = target_pack
    return cand_pack[1] == target_unit and math.isclose(
        cand_pack[0], target_qty, rel_tol=1e-3, abs_tol=1e-3
    )


def _merge_candidates(
    existing: list[CatalogCandidate], incoming: list[CatalogCandidate]
) -> list[CatalogCandidate]:
    seen_skus = {c.sku_id for c in existing}
    merged = list(existing)
    for cand in incoming:
        if cand.sku_id not in seen_skus:
            seen_skus.add(cand.sku_id)
            merged.append(cand)
    return merged


def _sla_price(sla: dict[str, Any]) -> float:
    raw = sla.get("price")
    try:
        return float(raw) if raw is not None else float("inf")
    except (TypeError, ValueError):
        return float("inf")


def _sla_sort_key(sla: dict[str, Any]) -> tuple[float, int]:
    return (_sla_price(sla), 0 if is_in_store_estimate(sla.get("shippingEstimate")) else 1)


def _parse_min_qty(value: Any) -> int | None:
    if isinstance(value, list):
        for item in value:
            parsed = _parse_min_qty(item)
            if parsed is not None:
                return parsed
        return None
    if value is None or isinstance(value, bool):
        return None
    try:
        qty = int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None
    return qty if qty >= 2 else None


def _has_payment_method_condition(conditions: Any) -> bool:
    if not isinstance(conditions, dict):
        return False
    params = conditions.get("parameters")
    if not isinstance(params, list):
        return False
    for param in params:
        if not isinstance(param, dict):
            continue
        name = str(param.get("name") or "").strip().lower()
        if name == "paymentmethodid" or "paymentmethod" in name:
            return True
    return False


def _extract_catalog_wholesale_min_qty(
    product: dict[str, Any],
    default_seller: dict[str, Any] | None,
) -> int | None:
    direct = _parse_min_qty(product.get("Quantidade para atacado"))
    if direct is not None:
        return direct

    properties = product.get("properties")
    if isinstance(properties, list):
        for prop in properties:
            if not isinstance(prop, dict):
                continue
            if str(prop.get("name") or "").strip().lower() == "quantidade para atacado":
                parsed = _parse_min_qty(prop.get("values") or prop.get("value"))
                if parsed is not None:
                    return parsed

    if isinstance(default_seller, dict):
        offer = default_seller.get("commertialOffer")
        if isinstance(offer, dict):
            teaser_min: list[int] = []
            for key in ("PromotionTeasers", "Teasers", "teasers"):
                teasers = offer.get(key)
                if not isinstance(teasers, list):
                    continue
                for teaser in teasers:
                    if not isinstance(teaser, dict):
                        continue
                    conditions = teaser.get("conditions")
                    if _has_payment_method_condition(conditions):
                        continue
                    if isinstance(conditions, dict):
                        qty = _parse_min_qty(conditions.get("minimumQuantity"))
                        if qty is not None:
                            teaser_min.append(qty)
            if teaser_min:
                return min(teaser_min)

    return None


def _parse_effect_price(raw_val: Any) -> float | None:
    if raw_val is None or isinstance(raw_val, bool):
        return None
    try:
        num = float(str(raw_val).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None
    if num <= 0:
        return None
    if isinstance(raw_val, int) or (str(raw_val).strip().isdigit() and num >= 100):
        return round(num / 100.0, 2)
    return round(num, 2)


def _extract_wholesale_from_simulation(
    data: dict[str, Any],
    sim_item: dict[str, Any],
    base_price: float,
    quantity: int = 1,
    *,
    include_cart_wholesale: bool = True,
) -> tuple[float | None, int | None]:
    candidates: list[tuple[float, int]] = []

    table_sources: list[Any] = [
        sim_item.get("priceTables"),
    ]
    if include_cart_wholesale:
        table_sources.append(data.get("priceTables"))
    if isinstance(sim_item.get("priceTable"), list):
        table_sources.append(sim_item.get("priceTable"))

    for source in table_sources:
        if not isinstance(source, list):
            continue
        for row in source:
            if not isinstance(row, dict):
                continue
            min_qty = _parse_min_qty(
                row.get("minQuantity") or row.get("minimumQuantity") or row.get("min_qty")
            )
            if min_qty is None:
                continue
            tier_price = _cents_to_brl(row.get("value") if row.get("value") is not None else row.get("price"))
            if tier_price is not None and 0 < tier_price < base_price:
                candidates.append((tier_price, min_qty))

    rates = data.get("ratesAndBenefitsData") if include_cart_wholesale else None
    if isinstance(rates, dict):
        for key in ("teaser", "rateAndBenefitsIdentifiers"):
            teasers = rates.get(key)
            if not isinstance(teasers, list):
                continue
            for teaser in teasers:
                if not isinstance(teaser, dict):
                    continue
                conditions = teaser.get("conditions")
                if _has_payment_method_condition(conditions):
                    continue
                min_qty = (
                    _parse_min_qty(conditions.get("minimumQuantity"))
                    if isinstance(conditions, dict)
                    else None
                )
                if min_qty is None:
                    continue
                effects = teaser.get("effects")
                params = effects.get("parameters") if isinstance(effects, dict) else None
                if not isinstance(params, list):
                    continue
                for param in params:
                    if not isinstance(param, dict):
                        continue
                    name = str(param.get("name") or "").strip().lower()
                    raw_val = param.get("value")
                    tier_price: float | None = None
                    if name == "percentualdiscount":
                        try:
                            pct = float(str(raw_val).strip().replace(",", "."))
                        except (TypeError, ValueError):
                            pct = 0.0
                        if 0 < pct < 100:
                            tier_price = round(base_price * (1.0 - pct / 100.0), 2)
                    elif name == "nominaldiscount":
                        disc = _parse_effect_price(raw_val)
                        if disc is not None:
                            tier_price = round(base_price - disc, 2)
                    elif name in ("promotionalprice", "fixedprice"):
                        tier_price = _parse_effect_price(raw_val)
                    if tier_price is not None and 0 < tier_price < base_price:
                        candidates.append((tier_price, min_qty))

    if quantity >= 2:
        price_tags = sim_item.get("priceTags")
        if isinstance(price_tags, list):
            for tag in price_tags:
                if not isinstance(tag, dict):
                    continue
                try:
                    tag_val = float(tag.get("value") or tag.get("rawValue") or 0)
                except (TypeError, ValueError):
                    tag_val = 0.0
                if tag_val < 0:
                    selling = _cents_to_brl(sim_item.get("sellingPrice"))
                    if selling is not None and 0 < selling < base_price:
                        candidates.append((selling, quantity))

    if not candidates:
        return (None, None)
    best_price, best_qty = min(candidates, key=lambda item: (item[0], item[1]))
    return (best_price, best_qty)


def _has_unscoped_cart_wholesale(data: dict[str, Any]) -> bool:
    """Return True if simulation response has cart-level wholesale tables/teasers."""
    cart_tables = data.get("priceTables")
    if isinstance(cart_tables, list) and any(
        isinstance(row, dict)
        and _parse_min_qty(
            row.get("minQuantity") or row.get("minimumQuantity") or row.get("min_qty")
        )
        is not None
        for row in cart_tables
    ):
        return True
    rates = data.get("ratesAndBenefitsData")
    if isinstance(rates, dict):
        for key in ("teaser", "rateAndBenefitsIdentifiers"):
            teasers = rates.get(key)
            if not isinstance(teasers, list):
                continue
            for teaser in teasers:
                if not isinstance(teaser, dict):
                    continue
                conditions = teaser.get("conditions")
                if _has_payment_method_condition(conditions):
                    continue
                if isinstance(conditions, dict) and _parse_min_qty(
                    conditions.get("minimumQuantity")
                ) is not None:
                    return True
    return False


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _format_vtex_address(addr: dict[str, Any] | None) -> str | None:
    """Format a VTEX address dict into a concise single-line Brazilian street address."""
    if not isinstance(addr, dict):
        return None
    street = _clean_str(addr.get("street"))
    number = _clean_str(addr.get("number"))
    complement = _clean_str(addr.get("complement"))
    neighborhood = _clean_str(addr.get("neighborhood"))
    city = _clean_str(addr.get("city"))
    state = _clean_str(addr.get("state"))
    postal_code = _clean_str(addr.get("postalCode"))

    if street and number:
        street_line: str | None = f"{street}, {number}"
    else:
        street_line = street or number
    if street_line and complement:
        street_line = f"{street_line} - {complement}"

    if city and state:
        city_state: str | None = f"{city}/{state}"
    else:
        city_state = city or state

    segments = [seg for seg in (street_line, neighborhood, city_state, postal_code) if seg]
    return ", ".join(segments) if segments else None


def _extract_geo_coordinates(addr: dict[str, Any] | None) -> tuple[float | None, float | None]:
    """Parse VTEX GeoJSON [longitude, latitude] (or dict/string fallback) into (lat, lng)."""
    if not isinstance(addr, dict):
        return (None, None)
    geo = addr.get("geoCoordinates")
    raw_lat: Any = None
    raw_lng: Any = None
    if isinstance(geo, (list, tuple)) and len(geo) >= 2:
        raw_lng, raw_lat = geo[0], geo[1]
    elif isinstance(geo, dict):
        raw_lat = geo.get("latitude") if geo.get("latitude") is not None else geo.get("lat")
        raw_lng = (
            geo.get("longitude")
            if geo.get("longitude") is not None
            else geo.get("lng")
            if geo.get("lng") is not None
            else geo.get("lon")
        )
    elif isinstance(geo, str) and geo.strip():
        parts = [p.strip() for p in re.split(r"[,;]", geo) if p.strip()]
        if len(parts) >= 2:
            raw_lng, raw_lat = parts[0], parts[1]

    coords = normalize_wgs84_coords(raw_lat, raw_lng)
    return coords if coords is not None else (None, None)


def _extract_pickup_location(
    container: dict[str, Any] | None,
) -> tuple[str | None, str | None, float | None, float | None, str | None]:
    """Extract (branch_address, branch_neighborhood, lat, lng, maps_url) from a VTEX container."""
    if not isinstance(container, dict):
        return (None, None, None, None, None)
    addr = container.get("address")
    if not isinstance(addr, dict):
        return (None, None, None, None, None)
    branch_address = _format_vtex_address(addr)
    branch_neighborhood = _clean_str(addr.get("neighborhood"))
    latitude, longitude = _extract_geo_coordinates(addr)
    maps_url = build_maps_url(latitude, longitude)
    return (branch_address, branch_neighborhood, latitude, longitude, maps_url)


class VtexAdapter:
    """Async StoreAdapter for VTEX Click & Collect (pickup-in-point) stores."""

    def __init__(
        self,
        store_slug: str,
        base_url: str,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.store_slug = store_slug
        self.base_url = base_url.rstrip("/")
        self._client = client

    @asynccontextmanager
    async def _get_client(self) -> AsyncIterator[httpx.AsyncClient]:
        if self._client is not None:
            yield self._client
            return
        async with httpx.AsyncClient(
            timeout=_DEFAULT_TIMEOUT,
            headers=_DEFAULT_HEADERS,
            follow_redirects=True,
        ) as client:
            yield client

    def _resolve_preset(self) -> VtexStorePreset:
        preset = VTEX_STORE_PRESETS.get(self.store_slug)
        if preset is not None:
            return preset
        if "carrefourbrfood" in self.base_url:
            return VTEX_STORE_PRESETS["carrefour"]
        return VtexStorePreset(base_url=self.base_url)

    def _to_public_url(self, url: str | None) -> str | None:
        preset = self._resolve_preset()
        return _to_public_url(url, base_url=self.base_url, public_origin=preset.public_origin)

    def _build_headers(
        self,
        user_agent: str | None,
        cookies: dict[str, str] | None,
    ) -> dict[str, str] | None:
        cookie_header = (
            "; ".join(f"{k}={v}" for k, v in cookies.items()) if cookies else None
        )
        if self._client is None:
            headers = dict(_DEFAULT_HEADERS)
            if user_agent:
                headers["User-Agent"] = user_agent
            if cookie_header:
                headers["Cookie"] = cookie_header
            return headers
        headers = {}
        if user_agent:
            headers["User-Agent"] = user_agent
        if cookie_header:
            headers["Cookie"] = cookie_header
        return headers or None

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        cookies: dict[str, str] | None = None,
        user_agent: str | None = None,
    ) -> Any:
        url = f"{self.base_url}{path}"
        try:
            async with self._get_client() as client:
                response = await client.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers=self._build_headers(user_agent, cookies),
                )
        except httpx.HTTPError as exc:
            raise StoreAdapterError(f"{self.store_slug} transport error for {url}: {exc}") from exc

        if response.status_code < 200 or response.status_code >= 300:
            raise StoreAdapterError(
                f"{self.store_slug} HTTP {response.status_code} for {url}"
            )

        try:
            return response.json()
        except ValueError as exc:
            raise StoreAdapterError(
                f"{self.store_slug} invalid JSON from {url}: {exc}"
            ) from exc

    async def resolve_pickup_session(
        self,
        cep: str,
        pickup_point_id: str | None = None,
        *,
        home_lat: float | None = None,
        home_lng: float | None = None,
    ) -> StoreSessionConfig:
        """Discover the nearest pickup-in-point branch for a CEP or bind an explicit branch."""
        digits_cep = _clean_cep(cep)
        home_coords = normalize_wgs84_coords(home_lat, home_lng)
        override_cookies, override_ua = load_session_overrides(self.store_slug)
        data = await self._request_json(
            "GET",
            "/api/checkout/pub/pickup-points",
            params={"postalCode": digits_cep, "countryCode": "BRA"},
            cookies=override_cookies,
            user_agent=override_ua,
        )
        if not isinstance(data, dict):
            raise StoreAdapterError(
                f"{self.store_slug} unexpected pickup-points payload type: {type(data).__name__}"
            )

        raw_items = data.get("items") or []
        if not isinstance(raw_items, list):
            raise StoreAdapterError(f"{self.store_slug} invalid pickup-points items list")

        def _vtex_distance_key(entry: dict[str, Any]) -> float:
            dist = entry.get("distance")
            try:
                return float(dist) if dist is not None else float("inf")
            except (TypeError, ValueError):
                return float("inf")

        def _proximity_sort_key(entry: dict[str, Any]) -> tuple[int, float, float]:
            vtex_dist = _vtex_distance_key(entry)
            if home_coords is None:
                return (0, vtex_dist, vtex_dist)
            pp = entry.get("pickupPoint") if isinstance(entry.get("pickupPoint"), dict) else {}
            container = pp if isinstance(pp.get("address"), dict) else entry
            _, _, cand_lat, cand_lng, _ = _extract_pickup_location(container)
            if cand_lat is None or cand_lng is None:
                return (2, float("inf"), vtex_dist)
            dist_km = haversine_km(home_coords[0], home_coords[1], cand_lat, cand_lng)
            tier = 0 if dist_km <= MAX_PREFERRED_PICKUP_DISTANCE_KM else 1
            return (tier, dist_km, vtex_dist)

        sorted_items = sorted(
            [item for item in raw_items if isinstance(item, dict)],
            key=_proximity_sort_key if pickup_point_id is None else _vtex_distance_key,
        )

        selected_id = pickup_point_id
        selected_name: str | None = None
        selected_container: dict[str, Any] | None = None

        if selected_id is not None:
            for item in sorted_items:
                pp = item.get("pickupPoint") if isinstance(item.get("pickupPoint"), dict) else {}
                pp_id = pp.get("id") or item.get("id")
                if pp_id == selected_id:
                    selected_name = pp.get("friendlyName") or pp.get("name")
                    selected_container = pp if isinstance(pp.get("address"), dict) else item
                    break
        else:
            if not sorted_items:
                raise StoreAdapterError(
                    f"{self.store_slug} found no pickup-in-point branches for CEP {digits_cep}"
                )
            nearest = sorted_items[0]
            pp = (
                nearest.get("pickupPoint")
                if isinstance(nearest.get("pickupPoint"), dict)
                else {}
            )
            selected_id = pp.get("id") or nearest.get("id")
            selected_name = pp.get("friendlyName") or pp.get("name")
            selected_container = pp if isinstance(pp.get("address"), dict) else nearest
            if not selected_id:
                raise StoreAdapterError(
                    f"{self.store_slug} pickup point missing id for CEP {digits_cep}"
                )

        branch_address, branch_neighborhood, latitude, longitude, maps_url = (
            _extract_pickup_location(selected_container)
        )

        preset = self._resolve_preset()
        sales_channel = preset.sales_channel
        region_id: str | None = None
        if preset.use_regions:
            try:
                regions = await self._request_json(
                    "GET",
                    "/api/checkout/pub/regions",
                    params={"country": "BRA", "postalCode": digits_cep},
                    cookies=override_cookies,
                    user_agent=override_ua,
                )
                if isinstance(regions, list) and regions and isinstance(regions[0], dict):
                    raw_region_id = regions[0].get("id")
                    if raw_region_id:
                        region_id = str(raw_region_id)
            except StoreAdapterError:
                region_id = None

        return StoreSessionConfig(
            store_slug=self.store_slug,
            base_url=self.base_url,
            cep=digits_cep,
            pickup_point_id=str(selected_id),
            pickup_point_name=selected_name,
            pickup_branch_name=selected_name,
            pickup_point_pinned=pickup_point_id is not None,
            branch_address=branch_address,
            branch_neighborhood=branch_neighborhood,
            latitude=latitude,
            longitude=longitude,
            home_lat=home_coords[0] if home_coords is not None else None,
            home_lng=home_coords[1] if home_coords is not None else None,
            maps_url=maps_url,
            sales_channel=sales_channel,
            region_id=region_id,
            user_agent=override_ua,
            cookies=override_cookies,
        )

    def _parse_catalog_products(
        self,
        query: str,
        products: list[Any],
        session: StoreSessionConfig,
        limit: int,
    ) -> list[CatalogCandidate]:
        scored_candidates: list[tuple[int, int, CatalogCandidate]] = []
        for product in products:
            if not isinstance(product, dict):
                continue
            product_id = str(product.get("productId") or "")
            brand = product.get("brand")
            categories = product.get("categories") or []
            if not isinstance(categories, list):
                categories = []
            raw_link = product.get("link")
            if not raw_link and product.get("linkText"):
                raw_link = f"{self.base_url}/{product['linkText']}/p"
            elif isinstance(raw_link, str) and raw_link.startswith("/"):
                raw_link = f"{self.base_url}{raw_link}"

            for sku in product.get("items") or []:
                if not isinstance(sku, dict):
                    continue
                sku_id = str(sku.get("itemId") or "")
                if not sku_id:
                    continue
                title = (
                    sku.get("nameComplete")
                    or sku.get("name")
                    or product.get("productName")
                    or ""
                )
                if _is_category_mismatch(query, str(title), categories):
                    continue
                seller_id = session.seller_id
                default_seller: dict[str, Any] | None = None
                sellers = sku.get("sellers") or []
                if isinstance(sellers, list) and sellers:
                    candidate_seller = next(
                        (
                            s
                            for s in sellers
                            if isinstance(s, dict) and s.get("sellerDefault")
                        ),
                        sellers[0],
                    )
                    if isinstance(candidate_seller, dict):
                        default_seller = candidate_seller
                        if candidate_seller.get("sellerId"):
                            seller_id = str(candidate_seller["sellerId"])

                images = sku.get("images") or []
                image_url = (
                    images[0].get("imageUrl")
                    if isinstance(images, list) and images and isinstance(images[0], dict)
                    else None
                )
                try:
                    unit_multiplier = float(sku.get("unitMultiplier") or 1.0)
                except (TypeError, ValueError):
                    unit_multiplier = 1.0

                candidate = CatalogCandidate(
                    sku_id=sku_id,
                    product_id=product_id,
                    title=str(title),
                    brand=str(brand) if brand is not None else None,
                    seller_id=seller_id,
                    measurement_unit=sku.get("measurementUnit"),
                    unit_multiplier=unit_multiplier,
                    image_url=image_url,
                    product_url=raw_link,
                    public_url=self._to_public_url(raw_link),
                    wholesale_min_qty=_extract_catalog_wholesale_min_qty(product, default_seller),
                )
                scored_candidates.append(
                    (-_relevance_score(query, candidate.title), len(scored_candidates), candidate)
                )
        scored_candidates.sort(key=lambda item: (item[0], item[1]))
        return [item[2] for item in scored_candidates[:limit]]

    async def _search_intelligent(
        self,
        search_query: str,
        rank_query: str,
        session: StoreSessionConfig,
        count: int,
        *,
        region_id: str | None = None,
        pack_filter: tuple[float, UnitType] | None = None,
    ) -> list[CatalogCandidate] | None:
        is_params: dict[str, Any] = {"query": search_query, "count": count}
        if region_id:
            is_params["regionId"] = region_id
        is_data = await self._request_json(
            "GET",
            f"/api/io/_v/api/intelligent-search/product_search/trade-policy/{session.sales_channel}",
            params=is_params,
            cookies=session.cookies,
            user_agent=session.user_agent,
        )
        if not isinstance(is_data, dict) or not isinstance(is_data.get("products"), list):
            return None
        parsed = self._parse_catalog_products(
            rank_query, is_data["products"], session, count
        )
        if pack_filter is not None:
            return [cand for cand in parsed if _matches_pack_size(cand, pack_filter)]
        return parsed

    async def search_catalog(
        self, query: str, session: StoreSessionConfig, limit: int = 10
    ) -> list[CatalogCandidate]:
        """Search VTEX catalog SKUs without treating catalog prices as Click & Collect quotes."""
        if limit <= 0:
            return []
        fetch_limit = max(limit * 2, 10)
        is_count = max(fetch_limit, 30)
        clean_query = query.strip()
        pack_info = _extract_query_pack(clean_query)

        preset = self._resolve_preset()
        if preset.use_intelligent_search:
            try:
                candidates = await self._search_intelligent(
                    clean_query,
                    clean_query,
                    session,
                    is_count,
                    region_id=session.region_id,
                )
                if candidates is not None:
                    if len(candidates) < 3:
                        fallback_coros: list[Any] = []
                        if pack_info is not None:
                            base_query, target_pack = pack_info
                            fallback_coros.append(
                                self._search_intelligent(
                                    base_query,
                                    clean_query,
                                    session,
                                    is_count,
                                    region_id=session.region_id,
                                    pack_filter=target_pack,
                                )
                            )
                        if preset.allow_unregioned_is_fallback and session.region_id:
                            fallback_coros.append(
                                self._search_intelligent(
                                    clean_query,
                                    clean_query,
                                    session,
                                    is_count,
                                    region_id=None,
                                )
                            )
                            if pack_info is not None:
                                base_query, target_pack = pack_info
                                fallback_coros.append(
                                    self._search_intelligent(
                                        base_query,
                                        clean_query,
                                        session,
                                        is_count,
                                        region_id=None,
                                        pack_filter=target_pack,
                                    )
                                )
                        if fallback_coros:
                            fallback_results = await asyncio.gather(
                                *fallback_coros, return_exceptions=True
                            )
                            for res in fallback_results:
                                if isinstance(res, StoreAdapterError):
                                    continue
                                if isinstance(res, Exception):
                                    raise res
                                if res:
                                    candidates = _merge_candidates(candidates, res)
                    candidates.sort(key=lambda cand: -_relevance_score(clean_query, cand.title))
                    return candidates[:limit]
            except StoreAdapterError:
                if not preset.allow_catalog_fallback:
                    raise
                pass
            if not preset.allow_catalog_fallback:
                return []

        encoded_query = quote(clean_query, safe="")
        path = (
            f"/api/catalog_system/pub/products/search/"
            f"?ft={encoded_query}&sc={session.sales_channel}&_from=0&_to={fetch_limit - 1}"
        )
        data = await self._request_json(
            "GET",
            path,
            cookies=session.cookies,
            user_agent=session.user_agent,
        )
        if not isinstance(data, list):
            raise StoreAdapterError(
                f"{self.store_slug} unexpected catalog search payload: {type(data).__name__}"
            )
        return self._parse_catalog_products(query, data, session, limit)

    async def _simulate_pickup_order_form(
        self,
        candidate: CatalogCandidate,
        session: StoreSessionConfig,
        quantity: int,
        *,
        home_lat: float | None = None,
        home_lng: float | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
        """Execute VTEX orderForms/simulation and filter SLAs for pickup-in-point."""
        digits_cep = _clean_cep(session.cep)
        payload = {
            "items": [
                {
                    "id": candidate.sku_id,
                    "quantity": quantity,
                    "seller": candidate.seller_id or session.seller_id,
                }
            ],
            "postalCode": digits_cep,
            "country": "BRA",
        }
        data = await self._request_json(
            "POST",
            "/api/checkout/pub/orderForms/simulation",
            params={"sc": session.sales_channel},
            json_body=payload,
            cookies=session.cookies,
            user_agent=session.user_agent,
        )
        if not isinstance(data, dict):
            raise StoreAdapterError(
                f"{self.store_slug} unexpected simulation payload: {type(data).__name__}"
            )
        items = data.get("items") or []
        logistics_info = data.get("logisticsInfo") or []
        sim_item = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else {}
        sim_log = (
            logistics_info[0]
            if isinstance(logistics_info, list)
            and logistics_info
            and isinstance(logistics_info[0], dict)
            else {}
        )
        pickup_slas = self._filter_pickup_slas(
            sim_log, session, home_lat=home_lat, home_lng=home_lng
        )
        return data, sim_item, pickup_slas

    def _filter_pickup_slas(
        self,
        sim_log: dict[str, Any],
        session: StoreSessionConfig,
        *,
        home_lat: float | None = None,
        home_lng: float | None = None,
    ) -> list[dict[str, Any]]:
        """Filter simulation logisticsInfo SLAs strictly to pickup-in-point."""
        slas = sim_log.get("slas") or []
        pickup_slas = [
            sla
            for sla in slas
            if isinstance(sla, dict) and sla.get("deliveryChannel") == "pickup-in-point"
        ]
        if not pickup_slas:
            return []

        eff_lat = home_lat if home_lat is not None else session.home_lat
        eff_lng = home_lng if home_lng is not None else session.home_lng
        home_coords = normalize_wgs84_coords(eff_lat, eff_lng)

        def _sla_distance_km(sla: dict[str, Any]) -> float | None:
            if home_coords is None:
                return None
            info = sla.get("pickupStoreInfo")
            if not isinstance(info, dict):
                return None
            _, _, sla_lat, sla_lng, _ = _extract_pickup_location(info)
            if sla_lat is None or sla_lng is None:
                return None
            return haversine_km(home_coords[0], home_coords[1], sla_lat, sla_lng)

        if session.pickup_point_pinned:
            if session.pickup_point_id:
                filtered = [
                    sla
                    for sla in pickup_slas
                    if sla.get("pickupPointId") == session.pickup_point_id
                    or sla.get("id") == session.pickup_point_id
                ]
                return sorted(filtered, key=_sla_sort_key)
            return sorted(pickup_slas, key=_sla_sort_key)

        matched_slas = (
            [
                sla
                for sla in pickup_slas
                if sla.get("pickupPointId") == session.pickup_point_id
                or sla.get("id") == session.pickup_point_id
            ]
            if session.pickup_point_id
            else []
        )
        if home_coords is None:
            return sorted(matched_slas or pickup_slas, key=_sla_sort_key)

        def _proximity_sort_key(sla: dict[str, Any]) -> tuple[int, float, float, int]:
            dist_km = _sla_distance_km(sla)
            tier = (
                0
                if (dist_km is not None and dist_km <= MAX_PREFERRED_PICKUP_DISTANCE_KM)
                else 1
            )
            return (
                tier,
                dist_km if dist_km is not None else float("inf"),
                *_sla_sort_key(sla),
            )

        has_preferred_sla = any(
            (d := _sla_distance_km(sla)) is not None and d <= MAX_PREFERRED_PICKUP_DISTANCE_KM
            for sla in pickup_slas
        )
        if matched_slas:
            matched_preferred = any(
                (d := _sla_distance_km(sla)) is not None and d <= MAX_PREFERRED_PICKUP_DISTANCE_KM
                for sla in matched_slas
            )
            if matched_preferred or not has_preferred_sla:
                return sorted(matched_slas, key=_proximity_sort_key)

        return sorted(pickup_slas, key=_proximity_sort_key)

    async def _simulate_single_pickup_price(
        self,
        candidate: CatalogCandidate,
        session: StoreSessionConfig,
        quantity: int,
    ) -> float | None:
        _, sim_item, pickup_slas = await self._simulate_pickup_order_form(
            candidate, session, quantity
        )
        if sim_item.get("availability") != "available" or not pickup_slas:
            return None
        raw_selling = sim_item.get("sellingPrice")
        if raw_selling is None:
            raw_selling = sim_item.get("price")
        return _cents_to_brl(raw_selling)

    async def _probe_wholesale_tier(
        self,
        candidate: CatalogCandidate,
        session: StoreSessionConfig,
        sim_item: dict[str, Any],
        base_price: float,
    ) -> tuple[float | None, int | None]:
        preset = self._resolve_preset()
        try:
            if candidate.wholesale_min_qty is not None and candidate.wholesale_min_qty >= 2:
                tier_price = await self._simulate_single_pickup_price(
                    candidate, session, candidate.wholesale_min_qty
                )
                if tier_price is not None and 0 < tier_price < base_price:
                    return (tier_price, candidate.wholesale_min_qty)
                return (None, None)

            if not preset.probe_wholesale:
                return (None, None)

            price_def = sim_item.get("priceDefinition")
            if isinstance(price_def, dict) and "reason" in price_def and price_def.get("reason") is None:
                return (None, None)

            breakpoints = (3, 6, 12)
            bp_prices = await asyncio.gather(
                *(
                    self._simulate_single_pickup_price(candidate, session, qty)
                    for qty in breakpoints
                )
            )
            discounted_bps = [
                (qty, p)
                for qty, p in zip(breakpoints, bp_prices)
                if p is not None and 0 < p < base_price
            ]
            if not discounted_bps:
                return (None, None)

            hi, hi_price = discounted_bps[0]
            lo = {3: 1, 6: 3, 12: 6}[hi]
            mid_quantities = list(range(lo + 1, hi))
            if mid_quantities:
                mid_prices = await asyncio.gather(
                    *(
                        self._simulate_single_pickup_price(candidate, session, qty)
                        for qty in mid_quantities
                    )
                )
                for qty, p in zip(mid_quantities, mid_prices):
                    if p is not None and 0 < p < base_price:
                        return (p, qty)
            return (hi_price, hi)
        except StoreAdapterError:
            return (None, None)

    def _build_quote_from_sim_entry(
        self,
        candidate: CatalogCandidate,
        session: StoreSessionConfig,
        data: dict[str, Any],
        sim_item: dict[str, Any],
        pickup_slas: list[dict[str, Any]],
        *,
        quantity: int = 1,
        scraped_date: str | None = None,
        include_cart_wholesale: bool = True,
    ) -> tuple[PickupQuote, float | None]:
        """Build a PickupQuote from a single simulation item and its filtered pickup SLAs."""
        resolved_date = scraped_date or _today_sao_paulo()
        public_url = candidate.public_url or self._to_public_url(candidate.product_url)
        availability = sim_item.get("availability")
        if availability != "available" or not pickup_slas:
            return (
                PickupQuote(
                    store_slug=self.store_slug,
                    sku_id=candidate.sku_id,
                    seller_id=candidate.seller_id,
                    pickup_point_id=session.pickup_point_id,
                    pickup_branch_name=session.pickup_branch_name or session.pickup_point_name,
                    delivery_channel="pickup-in-point",
                    in_stock=False,
                    public_url=public_url,
                    scraped_date=resolved_date,
                ),
                None,
            )

        selected_sla = pickup_slas[0]
        raw_est = selected_sla.get("shippingEstimate")
        shipping_estimate = (
            str(raw_est).strip() if raw_est is not None and str(raw_est).strip() else None
        )
        in_store_now = is_in_store_estimate(shipping_estimate)
        resolved_pp_id = (
            selected_sla.get("pickupPointId")
            or session.pickup_point_id
            or selected_sla.get("id")
        )
        pickup_store_info = selected_sla.get("pickupStoreInfo")
        sla_friendly = (
            pickup_store_info.get("friendlyName")
            if isinstance(pickup_store_info, dict)
            else None
        )
        branch_name_raw = (
            sla_friendly
            or selected_sla.get("friendlyName")
            or selected_sla.get("name")
            or session.pickup_branch_name
            or session.pickup_point_name
        )
        branch_name = str(branch_name_raw).strip() if branch_name_raw else None
        sla_address, sla_neighborhood, sla_lat, sla_lng, sla_maps_url = (
            _extract_pickup_location(
                pickup_store_info if isinstance(pickup_store_info, dict) else None
            )
        )
        if (
            not session.pickup_point_pinned
            and resolved_pp_id
            and str(resolved_pp_id) != session.pickup_point_id
        ):
            session.pickup_point_id = str(resolved_pp_id)
            if branch_name:
                session.pickup_point_name = branch_name
                session.pickup_branch_name = branch_name
            session.branch_address = sla_address
            session.branch_neighborhood = sla_neighborhood
            session.latitude = sla_lat
            session.longitude = sla_lng
            session.maps_url = sla_maps_url
        elif resolved_pp_id and str(resolved_pp_id) == session.pickup_point_id:
            if branch_name and not session.pickup_branch_name:
                session.pickup_branch_name = branch_name
            if session.branch_address is None and sla_address is not None:
                session.branch_address = sla_address
            if session.branch_neighborhood is None and sla_neighborhood is not None:
                session.branch_neighborhood = sla_neighborhood
            if session.latitude is None and sla_lat is not None:
                session.latitude = sla_lat
            if session.longitude is None and sla_lng is not None:
                session.longitude = sla_lng
            if session.maps_url is None:
                session.maps_url = sla_maps_url or build_maps_url(
                    session.latitude, session.longitude
                )
        raw_selling = sim_item.get("sellingPrice")
        if raw_selling is None:
            raw_selling = sim_item.get("price")
        price = _cents_to_brl(raw_selling)
        if price is None:
            return (
                PickupQuote(
                    store_slug=self.store_slug,
                    sku_id=candidate.sku_id,
                    seller_id=candidate.seller_id,
                    pickup_point_id=resolved_pp_id,
                    pickup_branch_name=branch_name,
                    delivery_channel="pickup-in-point",
                    in_stock=False,
                    public_url=public_url,
                    scraped_date=resolved_date,
                ),
                None,
            )

        list_price = _cents_to_brl(sim_item.get("listPrice"))
        unit_norm = normalize_unit_price(
            price,
            candidate.title,
            measurement_unit=candidate.measurement_unit,
            unit_multiplier=candidate.unit_multiplier,
        )
        wholesale_price, wholesale_min_qty = _extract_wholesale_from_simulation(
            data,
            sim_item,
            price,
            quantity=quantity,
            include_cart_wholesale=include_cart_wholesale,
        )
        if wholesale_price is not None and (
            wholesale_price >= price or wholesale_min_qty is None or wholesale_min_qty < 2
        ):
            wholesale_price = None
            wholesale_min_qty = None

        return (
            PickupQuote(
                store_slug=self.store_slug,
                sku_id=candidate.sku_id,
                seller_id=candidate.seller_id,
                pickup_point_id=resolved_pp_id,
                pickup_branch_name=branch_name,
                delivery_channel="pickup-in-point",
                in_stock=True,
                shipping_estimate=shipping_estimate,
                in_store_now=in_store_now,
                price=price,
                list_price=list_price,
                unit_price=unit_norm.unit_price if unit_norm else None,
                unit_type=unit_norm.unit_type if unit_norm else None,
                wholesale_price=wholesale_price,
                wholesale_min_qty=wholesale_min_qty,
                public_url=public_url,
                scraped_date=resolved_date,
            ),
            price,
        )

    async def quote_pickup(
        self,
        candidate: CatalogCandidate,
        session: StoreSessionConfig,
        quantity: int = 1,
        *,
        home_lat: float | None = None,
        home_lng: float | None = None,
    ) -> PickupQuote:
        """Simulate checkout orderForm strictly for pickup-in-point with zero delivery fallback."""
        data, sim_item, pickup_slas = await self._simulate_pickup_order_form(
            candidate, session, quantity, home_lat=home_lat, home_lng=home_lng
        )
        quote_obj, price = self._build_quote_from_sim_entry(
            candidate,
            session,
            data,
            sim_item,
            pickup_slas,
            quantity=quantity,
            include_cart_wholesale=True,
        )
        if quote_obj.in_stock and price is not None and quote_obj.wholesale_price is None and quantity == 1:
            wholesale_price, wholesale_min_qty = await self._probe_wholesale_tier(
                candidate, session, sim_item, price
            )
            if wholesale_price is not None and (
                wholesale_price >= price or wholesale_min_qty is None or wholesale_min_qty < 2
            ):
                wholesale_price = None
                wholesale_min_qty = None
            if wholesale_price is not None:
                quote_obj = quote_obj.model_copy(
                    update={
                        "wholesale_price": wholesale_price,
                        "wholesale_min_qty": wholesale_min_qty,
                    }
                )
        return quote_obj

    async def quote_pickup_batch(
        self,
        candidates: list[CatalogCandidate],
        session: StoreSessionConfig,
        quantity: int = 1,
        *,
        home_lat: float | None = None,
        home_lng: float | None = None,
    ) -> list[PickupQuote]:
        """Batch-simulate up to 15 SKUs per orderForms/simulation request with safe single-SKU fallback."""
        if not candidates:
            return []

        digits_cep = _clean_cep(session.cep)
        chunks = [
            candidates[i : i + _BATCH_SIM_CHUNK_SIZE]
            for i in range(0, len(candidates), _BATCH_SIM_CHUNK_SIZE)
        ]
        chunk_sem = asyncio.Semaphore(4)
        single_sem = asyncio.Semaphore(5)

        async def _quote_single_bounded(cand: CatalogCandidate) -> PickupQuote:
            async with single_sem:
                return await self.quote_pickup(
                    cand, session, quantity=quantity, home_lat=home_lat, home_lng=home_lng
                )

        async def _simulate_chunk(chunk: list[CatalogCandidate]) -> list[PickupQuote]:
            payload = {
                "items": [
                    {
                        "id": cand.sku_id,
                        "quantity": quantity,
                        "seller": cand.seller_id or session.seller_id,
                    }
                    for cand in chunk
                ],
                "postalCode": digits_cep,
                "country": "BRA",
            }
            async with chunk_sem:
                try:
                    data = await self._request_json(
                        "POST",
                        "/api/checkout/pub/orderForms/simulation",
                        params={"sc": session.sales_channel},
                        json_body=payload,
                        cookies=session.cookies,
                        user_agent=session.user_agent,
                    )
                except StoreAdapterError:
                    if len(chunk) == 1:
                        raise
                    return list(await asyncio.gather(*(_quote_single_bounded(c) for c in chunk)))

            if not isinstance(data, dict):
                if len(chunk) == 1:
                    raise StoreAdapterError(
                        f"{self.store_slug} unexpected simulation payload: {type(data).__name__}"
                    )
                return list(await asyncio.gather(*(_quote_single_bounded(c) for c in chunk)))

            items = data.get("items")
            logistics_info = data.get("logisticsInfo")
            if not isinstance(items, list) or not isinstance(logistics_info, list):
                if len(chunk) == 1:
                    items = items if isinstance(items, list) else []
                    logistics_info = logistics_info if isinstance(logistics_info, list) else []
                else:
                    return list(await asyncio.gather(*(_quote_single_bounded(c) for c in chunk)))

            logistics_by_index: dict[int, dict[str, Any]] = {}
            for pos, entry in enumerate(logistics_info):
                if not isinstance(entry, dict):
                    continue
                raw_idx = entry.get("itemIndex")
                idx_key = (
                    raw_idx
                    if isinstance(raw_idx, int) and not isinstance(raw_idx, bool)
                    else pos
                )
                logistics_by_index[idx_key] = entry

            items_by_req_idx: dict[int, tuple[int, dict[str, Any]]] = {}
            has_req_index = any(
                isinstance(it, dict)
                and isinstance(it.get("requestIndex"), int)
                and not isinstance(it.get("requestIndex"), bool)
                for it in items
            )
            if has_req_index:
                for resp_idx, sim_item in enumerate(items):
                    if not isinstance(sim_item, dict):
                        continue
                    req_idx = sim_item.get("requestIndex")
                    if (
                        isinstance(req_idx, int)
                        and not isinstance(req_idx, bool)
                        and 0 <= req_idx < len(chunk)
                        and str(sim_item.get("id") or "") == str(chunk[req_idx].sku_id)
                        and resp_idx in logistics_by_index
                    ):
                        items_by_req_idx[req_idx] = (resp_idx, sim_item)
            elif len(items) == len(chunk):
                positional_ok = all(
                    isinstance(items[i], dict)
                    and str(items[i].get("id") or "") == str(chunk[i].sku_id)
                    and i in logistics_by_index
                    for i in range(len(chunk))
                )
                if positional_ok:
                    for i in range(len(chunk)):
                        items_by_req_idx[i] = (i, items[i])

            if not items_by_req_idx and len({c.sku_id for c in chunk}) == len(chunk):
                sku_to_req = {str(c.sku_id): i for i, c in enumerate(chunk)}
                for resp_idx, sim_item in enumerate(items):
                    if not isinstance(sim_item, dict):
                        continue
                    sku_key = str(sim_item.get("id") or "")
                    req_idx = sku_to_req.get(sku_key)
                    if req_idx is not None and resp_idx in logistics_by_index:
                        items_by_req_idx[req_idx] = (resp_idx, sim_item)

            unscoped_cart_wholesale = len(chunk) > 1 and _has_unscoped_cart_wholesale(data)
            scraped_date = _today_sao_paulo()
            results: list[PickupQuote | None] = [None] * len(chunk)
            fallback_indices: list[int] = []
            probe_tasks: list[tuple[int, CatalogCandidate, dict[str, Any], float]] = []

            for req_idx, cand in enumerate(chunk):
                matched = items_by_req_idx.get(req_idx)
                if matched is None:
                    fallback_indices.append(req_idx)
                    continue
                resp_idx, sim_item = matched
                sim_log = logistics_by_index.get(resp_idx)
                if sim_log is None:
                    fallback_indices.append(req_idx)
                    continue
                pickup_slas = self._filter_pickup_slas(
                    sim_log, session, home_lat=home_lat, home_lng=home_lng
                )
                quote_obj, price = self._build_quote_from_sim_entry(
                    cand,
                    session,
                    data,
                    sim_item,
                    pickup_slas,
                    quantity=quantity,
                    scraped_date=scraped_date,
                    include_cart_wholesale=(len(chunk) == 1 or not unscoped_cart_wholesale),
                )
                if (
                    unscoped_cart_wholesale
                    and quote_obj.in_stock
                    and quote_obj.wholesale_price is None
                ):
                    fallback_indices.append(req_idx)
                    continue
                results[req_idx] = quote_obj
                if (
                    quote_obj.in_stock
                    and price is not None
                    and quote_obj.wholesale_price is None
                    and quantity == 1
                ):
                    probe_tasks.append((req_idx, cand, sim_item, price))

            if fallback_indices:
                fb_quotes = await asyncio.gather(
                    *(_quote_single_bounded(chunk[idx]) for idx in fallback_indices)
                )
                for idx, fb_quote in zip(fallback_indices, fb_quotes):
                    results[idx] = fb_quote

            if probe_tasks:
                async def _probe_one(
                    req_idx: int,
                    cand: CatalogCandidate,
                    sim_item: dict[str, Any],
                    base_price: float,
                ) -> tuple[int, float | None, int | None]:
                    async with single_sem:
                        wp, wq = await self._probe_wholesale_tier(
                            cand, session, sim_item, base_price
                        )
                        return req_idx, wp, wq

                probed = await asyncio.gather(
                    *(_probe_one(idx, cand, sim_item, base_p) for idx, cand, sim_item, base_p in probe_tasks)
                )
                for req_idx, wp, wq in probed:
                    existing = results[req_idx]
                    if (
                        existing is not None
                        and existing.price is not None
                        and wp is not None
                        and wp < existing.price
                        and wq is not None
                        and wq >= 2
                    ):
                        results[req_idx] = existing.model_copy(
                            update={"wholesale_price": wp, "wholesale_min_qty": wq}
                        )

            return [q for q in results if q is not None]

        chunk_results = await asyncio.gather(*(_simulate_chunk(c) for c in chunks))
        merged: list[PickupQuote] = []
        for chunk_quotes in chunk_results:
            merged.extend(chunk_quotes)
        return merged


async def _run_cli(query: str, cep: str, store: str, limit: int) -> int:
    targets = (
        DEFAULT_VTEX_STORES
        if store == "all"
        else {store: DEFAULT_VTEX_STORES[store]}
    )
    limits = httpx.Limits(max_connections=40, max_keepalive_connections=20)
    async with httpx.AsyncClient(
        timeout=_DEFAULT_TIMEOUT,
        headers=_DEFAULT_HEADERS,
        follow_redirects=True,
        limits=limits,
    ) as client:

        async def _probe_store(slug: str, base_url: str) -> list[str]:
            lines: list[str] = []
            adapter = VtexAdapter(slug, base_url, client=client)
            try:
                session = await invoke_resolve_pickup_session(
                    adapter,
                    cep,
                    home_lat=-19.8634,
                    home_lng=-43.9667,
                )
                branch_label = session.pickup_point_name or session.pickup_point_id
                lines.append(
                    f"\n[{slug}] CEP={session.cep} Branch={branch_label} ({session.pickup_point_id})"
                )
                candidates = await adapter.search_catalog(query, session, limit=limit)
                if not candidates:
                    lines.append("  No catalog candidates found.")
                    return lines
                quotes = await adapter.quote_pickup_batch(candidates, session)
                for candidate, quote in zip(candidates, quotes):
                    price_str = f"R$ {quote.price:.2f}" if quote.price is not None else "N/A"
                    unit_str = (
                        f"R$ {quote.unit_price:.2f}/{quote.unit_type}"
                        if quote.unit_price is not None and quote.unit_type
                        else "N/A"
                    )
                    if quote.in_stock:
                        est_label = quote.shipping_estimate or ("0bd" if quote.in_store_now else "?")
                        stock_str = (
                            f"IN STORE ({est_label})" if quote.in_store_now else f"PICKUP ({est_label})"
                        )
                    else:
                        stock_str = "OUT OF STOCK"
                    wholesale_str = (
                        f" | Atacado R$ {quote.wholesale_price:.2f} ({quote.wholesale_min_qty}+)"
                        if quote.wholesale_price is not None and quote.wholesale_min_qty
                        else ""
                    )
                    lines.append(
                        f"  - {candidate.title} | {slug} | {price_str} | {unit_str} | "
                        f"{stock_str}{wholesale_str} | {candidate.product_url or '-'}"
                    )
            except StoreAdapterError as exc:
                lines.append(f"\n[{slug}] ERROR: {exc}")
            return lines

        all_outputs = await asyncio.gather(
            *(_probe_store(slug, base_url) for slug, base_url in targets.items())
        )
        for store_lines in all_outputs:
            for line in store_lines:
                print(line)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Lightweight CLI entrypoint for probing VTEX Click & Collect quotes."""
    parser = argparse.ArgumentParser(
        prog="python -m backend.scrapers.vtex",
        description="Probe VTEX Click & Collect (pickup-in-point) prices for a CEP.",
    )
    parser.add_argument("query", help="Product search query, e.g. 'arroz 5kg'")
    parser.add_argument("--cep", required=True, help="Brazilian CEP, e.g. 31270110")
    parser.add_argument(
        "--store",
        choices=["all", *DEFAULT_VTEX_STORES.keys()],
        default="all",
        help="Store slug to probe (default: all)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="Max catalog candidates per store (default: 20)",
    )
    args = parser.parse_args(argv)
    return asyncio.run(_run_cli(args.query, args.cep, args.store, args.limit))


if __name__ == "__main__":
    raise SystemExit(main())
