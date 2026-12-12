"""VTEX Click & Collect (pickup-in-point) store adapter and CLI probe."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import unicodedata
from contextlib import asynccontextmanager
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
    extract_pack_units,
    is_in_store_estimate,
    normalize_unit_price,
)

_SAO_PAULO_TZ = ZoneInfo("America/Sao_Paulo")
_DEFAULT_TIMEOUT = 15.0
_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
}

DEFAULT_VTEX_STORES: dict[str, str] = {
    "carrefour": "https://carrefourbrfood.vtexcommercestable.com.br",
    "supernosso": "https://www.supernosso.com",
}

_DEFAULT_SALES_CHANNEL: dict[str, str] = {
    "carrefour": "2",
}

_CARREFOUR_FOOD_ORIGIN = "https://carrefourbrfood.vtexcommercestable.com.br"
_CARREFOUR_PUBLIC_ORIGIN = "https://mercado.carrefour.com.br"


def _to_public_url(url: str | None) -> str | None:
    if not url:
        return None
    if url.startswith(_CARREFOUR_FOOD_ORIGIN):
        return _CARREFOUR_PUBLIC_ORIGIN + url[len(_CARREFOUR_FOOD_ORIGIN) :]
    http_origin = _CARREFOUR_FOOD_ORIGIN.replace("https://", "http://", 1)
    if url.startswith(http_origin):
        return _CARREFOUR_PUBLIC_ORIGIN + url[len(http_origin) :]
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

    def _is_carrefour_food(self) -> bool:
        return self.store_slug == "carrefour" or "carrefourbrfood" in self.base_url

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
        self, cep: str, pickup_point_id: str | None = None
    ) -> StoreSessionConfig:
        """Discover the nearest pickup-in-point branch for a CEP or bind an explicit branch."""
        digits_cep = _clean_cep(cep)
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

        def _distance_key(entry: dict[str, Any]) -> float:
            dist = entry.get("distance")
            try:
                return float(dist) if dist is not None else float("inf")
            except (TypeError, ValueError):
                return float("inf")

        sorted_items = sorted(
            [item for item in raw_items if isinstance(item, dict)],
            key=_distance_key,
        )

        selected_id = pickup_point_id
        selected_name: str | None = None

        if selected_id is not None:
            for item in sorted_items:
                pp = item.get("pickupPoint") if isinstance(item.get("pickupPoint"), dict) else {}
                pp_id = pp.get("id") or item.get("id")
                if pp_id == selected_id:
                    selected_name = pp.get("friendlyName") or pp.get("name")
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
            if not selected_id:
                raise StoreAdapterError(
                    f"{self.store_slug} pickup point missing id for CEP {digits_cep}"
                )

        sales_channel = _DEFAULT_SALES_CHANNEL.get(
            self.store_slug, "2" if "carrefourbrfood" in self.base_url else "1"
        )
        region_id: str | None = None
        if self._is_carrefour_food():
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
                sellers = sku.get("sellers") or []
                if isinstance(sellers, list) and sellers:
                    default_seller = next(
                        (
                            s
                            for s in sellers
                            if isinstance(s, dict) and s.get("sellerDefault")
                        ),
                        sellers[0],
                    )
                    if isinstance(default_seller, dict) and default_seller.get("sellerId"):
                        seller_id = str(default_seller["sellerId"])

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
                    public_url=_to_public_url(raw_link),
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

        if self._is_carrefour_food():
            try:
                candidates = await self._search_intelligent(
                    clean_query,
                    clean_query,
                    session,
                    is_count,
                    region_id=session.region_id,
                )
                if candidates is not None:
                    if len(candidates) < 3 and pack_info is not None:
                        base_query, target_pack = pack_info
                        regional_base = await self._search_intelligent(
                            base_query,
                            clean_query,
                            session,
                            is_count,
                            region_id=session.region_id,
                            pack_filter=target_pack,
                        )
                        if regional_base:
                            candidates = _merge_candidates(candidates, regional_base)
                    if len(candidates) < 3 and session.region_id:
                        national_exact = await self._search_intelligent(
                            clean_query,
                            clean_query,
                            session,
                            is_count,
                            region_id=None,
                        )
                        if national_exact:
                            candidates = _merge_candidates(candidates, national_exact)
                        if len(candidates) < 3 and pack_info is not None:
                            base_query, target_pack = pack_info
                            national_base = await self._search_intelligent(
                                base_query,
                                clean_query,
                                session,
                                is_count,
                                region_id=None,
                                pack_filter=target_pack,
                            )
                            if national_base:
                                candidates = _merge_candidates(candidates, national_base)
                    candidates.sort(key=lambda cand: -_relevance_score(clean_query, cand.title))
                    return candidates[:limit]
            except StoreAdapterError:
                pass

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

    async def quote_pickup(
        self, candidate: CatalogCandidate, session: StoreSessionConfig, quantity: int = 1
    ) -> PickupQuote:
        """Simulate checkout orderForm strictly for pickup-in-point with zero delivery fallback."""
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
        slas = sim_log.get("slas") or []

        pickup_slas = [
            sla
            for sla in slas
            if isinstance(sla, dict) and sla.get("deliveryChannel") == "pickup-in-point"
        ]
        if session.pickup_point_id:
            matched_slas = [
                sla
                for sla in pickup_slas
                if sla.get("pickupPointId") == session.pickup_point_id
                or sla.get("id") == session.pickup_point_id
            ]
            if matched_slas:
                pickup_slas = matched_slas
            elif session.pickup_point_pinned:
                pickup_slas = []

        scraped_date = _today_sao_paulo()
        public_url = candidate.public_url or _to_public_url(candidate.product_url)
        availability = sim_item.get("availability")
        if availability != "available" or not pickup_slas:
            return PickupQuote(
                store_slug=self.store_slug,
                sku_id=candidate.sku_id,
                seller_id=candidate.seller_id,
                pickup_point_id=session.pickup_point_id,
                pickup_branch_name=session.pickup_branch_name or session.pickup_point_name,
                delivery_channel="pickup-in-point",
                in_stock=False,
                public_url=public_url,
                scraped_date=scraped_date,
            )

        selected_sla = min(pickup_slas, key=_sla_sort_key)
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
        if not session.pickup_point_pinned and resolved_pp_id:
            if resolved_pp_id != session.pickup_point_id:
                session.pickup_point_id = str(resolved_pp_id)
                if branch_name:
                    session.pickup_point_name = branch_name
                    session.pickup_branch_name = branch_name
            elif branch_name and not session.pickup_branch_name:
                session.pickup_branch_name = branch_name
        raw_selling = sim_item.get("sellingPrice")
        if raw_selling is None:
            raw_selling = sim_item.get("price")
        price = _cents_to_brl(raw_selling)
        if price is None:
            return PickupQuote(
                store_slug=self.store_slug,
                sku_id=candidate.sku_id,
                seller_id=candidate.seller_id,
                pickup_point_id=resolved_pp_id,
                pickup_branch_name=branch_name,
                delivery_channel="pickup-in-point",
                in_stock=False,
                public_url=public_url,
                scraped_date=scraped_date,
            )

        list_price = _cents_to_brl(sim_item.get("listPrice"))
        unit_norm = normalize_unit_price(
            price,
            candidate.title,
            measurement_unit=candidate.measurement_unit,
            unit_multiplier=candidate.unit_multiplier,
        )

        return PickupQuote(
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
            public_url=public_url,
            scraped_date=scraped_date,
        )


async def _run_cli(query: str, cep: str, store: str, limit: int) -> int:
    targets = (
        DEFAULT_VTEX_STORES
        if store == "all"
        else {store: DEFAULT_VTEX_STORES[store]}
    )
    for slug, base_url in targets.items():
        adapter = VtexAdapter(slug, base_url)
        try:
            session = await adapter.resolve_pickup_session(cep)
            branch_label = session.pickup_point_name or session.pickup_point_id
            print(f"\n[{slug}] CEP={session.cep} Branch={branch_label} ({session.pickup_point_id})")
            candidates = await adapter.search_catalog(query, session, limit=limit)
            if not candidates:
                print("  No catalog candidates found.")
                continue
            for candidate in candidates:
                quote = await adapter.quote_pickup(candidate, session)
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
                print(
                    f"  - {candidate.title} | {slug} | {price_str} | {unit_str} | "
                    f"{stock_str} | {candidate.product_url or '-'}"
                )
        except StoreAdapterError as exc:
            print(f"\n[{slug}] ERROR: {exc}")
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
