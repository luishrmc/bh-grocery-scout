"""Offline mocked and live probe tests for VTEX Click & Collect adapter."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from backend.scrapers.base import (
    CatalogCandidate,
    PickupQuote,
    PickupSession,
    StoreAdapter,
    StoreAdapterError,
    StoreSessionConfig,
    UnitNorm,
    is_in_store_estimate,
    normalize_unit_price,
)
from backend.scrapers.vtex import VtexAdapter


def test_normalize_unit_price_standard_weights_and_volumes() -> None:
    kg_norm = normalize_unit_price(25.0, "Arroz Tipo 1 Camil 5kg")
    assert kg_norm == UnitNorm(unit_price=5.0, unit_type="kg")

    g_norm = normalize_unit_price(6.50, "Cafe Torrado 500g")
    assert g_norm == UnitNorm(unit_price=13.0, unit_type="kg")

    l_comma_norm = normalize_unit_price(9.0, "Refrigerante Guarana 1,5L")
    assert l_comma_norm == UnitNorm(unit_price=6.0, unit_type="L")

    l_dot_norm = normalize_unit_price(9.0, "Refrigerante Guarana 1.5L")
    assert l_dot_norm == UnitNorm(unit_price=6.0, unit_type="L")


def test_normalize_unit_price_multipacks_and_units() -> None:
    pack_ml = normalize_unit_price(21.0, "Cerveja Pilsen Pack 6x350ml")
    assert pack_ml == UnitNorm(unit_price=10.0, unit_type="L")

    pack_l = normalize_unit_price(60.0, "Leite Integral Caixa 12x1L")
    assert pack_l == UnitNorm(unit_price=5.0, unit_type="L")

    eggs = normalize_unit_price(24.0, "Ovos Brancos Grandes 30 ovos")
    assert eggs == UnitNorm(unit_price=0.8, unit_type="un")


def test_normalize_unit_price_fallback_and_unparseable() -> None:
    fallback = normalize_unit_price(
        10.0,
        "Queijo Minas Frescal",
        measurement_unit="g",
        unit_multiplier=500.0,
    )
    assert fallback == UnitNorm(unit_price=20.0, unit_type="kg")

    assert normalize_unit_price(10.0, "Produto Sem Quantidade Definida") is None
    assert normalize_unit_price(None, "Arroz 5kg") is None
    assert normalize_unit_price(0.0, "Arroz 5kg") is None


def test_dto_aliases_and_error() -> None:
    assert PickupSession is StoreSessionConfig
    session = StoreSessionConfig(
        store_slug="carrefour",
        base_url="https://mercado.carrefour.com.br",
        cep="31270110",
    )
    assert session.seller_id == "1"
    candidate = CatalogCandidate(
        sku_id="123",
        product_id="456",
        title="Arroz 5kg",
        seller_id="1",
    )
    assert candidate.unit_multiplier == 1.0
    quote = PickupQuote(
        store_slug="carrefour",
        sku_id="123",
        seller_id="1",
        pickup_point_id="100",
        delivery_channel="pickup-in-point",
        in_stock=False,
        scraped_date="2026-12-12",
    )
    assert quote.price is None
    with pytest.raises(StoreAdapterError):
        raise StoreAdapterError("boom")


def test_vtex_adapter_resolve_and_search_catalog() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/checkout/pub/pickup-points":
            assert request.url.params["postalCode"] == "31270110"
            assert request.url.params["countryCode"] == "BRA"
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "distance": 4.2,
                            "pickupPoint": {
                                "id": "branch-far",
                                "friendlyName": "Carrefour Centro",
                            },
                        },
                        {
                            "distance": 1.1,
                            "pickupPoint": {
                                "id": "branch-pampulha",
                                "friendlyName": "Carrefour Pampulha",
                            },
                        },
                    ]
                },
            )
        if request.url.path == "/api/catalog_system/pub/products/search/":
            assert request.url.params["ft"] == "arroz 5kg"
            return httpx.Response(
                200,
                json=[
                    {
                        "productId": "prod-1",
                        "productName": "Arroz Tipo 1 Camil 5kg",
                        "brand": "Camil",
                        "link": "https://mercado.carrefour.com.br/arroz-camil-5kg/p",
                        "items": [
                            {
                                "itemId": "sku-1",
                                "nameComplete": "Arroz Tipo 1 Camil 5kg",
                                "measurementUnit": "kg",
                                "unitMultiplier": 5.0,
                                "images": [{"imageUrl": "https://img.example/arroz.jpg"}],
                                "sellers": [
                                    {
                                        "sellerId": "carrefourbr1",
                                        "sellerDefault": True,
                                        "commertialOffer": {"Price": 99.99},
                                    }
                                ],
                            }
                        ],
                    }
                ],
            )
        return httpx.Response(404)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter("carrefour", "https://mercado.carrefour.com.br", client=client)
            assert isinstance(adapter, StoreAdapter)
            session = await adapter.resolve_pickup_session("31270-110")
            assert session.cep == "31270110"
            assert session.pickup_point_id == "branch-pampulha"
            assert session.pickup_point_name == "Carrefour Pampulha"

            candidates = await adapter.search_catalog("arroz 5kg", session, limit=5)
            assert len(candidates) == 1
            assert candidates[0].sku_id == "sku-1"
            assert candidates[0].seller_id == "carrefourbr1"
            assert candidates[0].title == "Arroz Tipo 1 Camil 5kg"

    asyncio.run(run())


def test_vtex_quote_pickup_isolates_delivery_and_filters_branch() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/checkout/pub/orderForms/simulation"
        payload = json.loads(request.content.decode())
        assert payload["postalCode"] == "31270110"
        assert payload["country"] == "BRA"
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "id": "sku-1",
                        "availability": "available",
                        "sellingPrice": 850,
                        "listPrice": 1000,
                    }
                ],
                "logisticsInfo": [
                    {
                        "itemIndex": 0,
                        "slas": [
                            {
                                "id": "Normal",
                                "deliveryChannel": "delivery",
                                "price": 1000,
                            },
                            {
                                "id": "Retira-Outro",
                                "deliveryChannel": "pickup-in-point",
                                "pickupPointId": "branch-other",
                                "price": 0,
                            },
                            {
                                "id": "Retira-Pampulha",
                                "deliveryChannel": "pickup-in-point",
                                "pickupPointId": "branch-pampulha",
                                "price": 0,
                            },
                        ],
                    }
                ],
            },
        )

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter("carrefour", "https://mercado.carrefour.com.br", client=client)
            session = StoreSessionConfig(
                store_slug="carrefour",
                base_url="https://mercado.carrefour.com.br",
                cep="31270110",
                pickup_point_id="branch-pampulha",
                seller_id="1",
            )
            candidate = CatalogCandidate(
                sku_id="sku-1",
                product_id="prod-1",
                title="Arroz Camil 5kg",
                seller_id="1",
            )
            quote = await adapter.quote_pickup(candidate, session)
            assert quote.in_stock is True
            assert quote.delivery_channel == "pickup-in-point"
            assert quote.pickup_point_id == "branch-pampulha"
            assert quote.price == 8.50
            assert quote.list_price == 10.00
            assert quote.unit_price == 1.70
            assert quote.unit_type == "kg"
            assert len(quote.scraped_date) == 10

    asyncio.run(run())


@pytest.mark.parametrize(
    "sim_payload",
    [
        {
            "items": [{"id": "sku-1", "availability": "available", "sellingPrice": 1000}],
            "logisticsInfo": [
                {
                    "itemIndex": 0,
                    "slas": [{"id": "Normal", "deliveryChannel": "delivery", "price": 500}],
                }
            ],
        },
        {
            "items": [{"id": "sku-1", "availability": "withoutStock", "sellingPrice": 850}],
            "logisticsInfo": [
                {
                    "itemIndex": 0,
                    "slas": [
                        {
                            "id": "Retira-Pampulha",
                            "deliveryChannel": "pickup-in-point",
                            "pickupPointId": "branch-pampulha",
                            "price": 0,
                        }
                    ],
                }
            ],
        },
    ],
)
def test_vtex_quote_pickup_zero_delivery_fallback(sim_payload: dict) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=sim_payload)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter("supernosso", "https://www.supernosso.com", client=client)
            session = StoreSessionConfig(
                store_slug="supernosso",
                base_url="https://www.supernosso.com",
                cep="31270110",
                pickup_point_id="branch-pampulha",
            )
            candidate = CatalogCandidate(
                sku_id="sku-1",
                product_id="prod-1",
                title="Arroz Camil 5kg",
                seller_id="1",
            )
            quote = await adapter.quote_pickup(candidate, session)
            assert quote.in_stock is False
            assert quote.price is None
            assert quote.list_price is None
            assert quote.unit_price is None
            assert quote.unit_type is None

    asyncio.run(run())


@pytest.mark.parametrize(
    "response_factory",
    [
        lambda _req: httpx.Response(429, text="rate limited"),
        lambda _req: httpx.Response(503, text="service unavailable"),
        lambda _req: httpx.Response(200, text="not-valid-json{{{"),
    ],
)
def test_vtex_adapter_raises_store_adapter_error_on_http_or_json_failure(response_factory) -> None:
    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(response_factory)) as client:
            adapter = VtexAdapter("carrefour", "https://mercado.carrefour.com.br", client=client)
            session = StoreSessionConfig(
                store_slug="carrefour",
                base_url="https://mercado.carrefour.com.br",
                cep="31270110",
                pickup_point_id="branch-pampulha",
            )
            candidate = CatalogCandidate(
                sku_id="sku-1",
                product_id="prod-1",
                title="Arroz Camil 5kg",
                seller_id="1",
            )
            with pytest.raises(StoreAdapterError):
                await adapter.quote_pickup(candidate, session)

    asyncio.run(run())


def test_vtex_search_catalog_encodes_spaces_as_percent20() -> None:
    """Supernosso VTEX Portal Search rejects '+' in ft= with HTTP 400; require %20."""
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(206, json=[])

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter("supernosso", "https://www.supernosso.com", client=client)
            session = StoreSessionConfig(
                store_slug="supernosso",
                base_url="https://www.supernosso.com",
                cep="31270110",
                pickup_point_id="supernossoiodelrey_423",
            )
            await adapter.search_catalog("arroz 5kg", session, limit=5)

    asyncio.run(run())
    assert len(seen_urls) == 1
    assert "ft=arroz%205kg" in seen_urls[0]
    assert "ft=arroz+5kg" not in seen_urls[0]


def test_vtex_unpinned_session_resolves_simulation_pickup_branch_mismatch() -> None:
    """KI-001: When /pickup-points and simulation disagree, unpinned sessions cache active SLA."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/checkout/pub/pickup-points":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "distance": 3.0,
                            "pickupPoint": {
                                "id": "supernossoiodelrey_423",
                                "friendlyName": "Supernosso Del Rey",
                            },
                        }
                    ]
                },
            )
        if request.url.path == "/api/checkout/pub/orderForms/simulation":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "18343",
                            "availability": "available",
                            "sellingPrice": 2299,
                            "listPrice": 2599,
                        }
                    ],
                    "logisticsInfo": [
                        {
                            "itemIndex": 0,
                            "slas": [
                                {
                                    "id": "Entrega Super Rápida",
                                    "deliveryChannel": "delivery",
                                    "price": 1990,
                                },
                                {
                                    "id": "Retirar na Loja 71 (71)",
                                    "name": "Retirar na Loja 71 (71)",
                                    "deliveryChannel": "pickup-in-point",
                                    "pickupPointId": "supernossoiobelvedere_71",
                                    "price": 200,
                                },
                                {
                                    "id": "Retirar na Loja (56)",
                                    "name": "Retirar na Loja (56)",
                                    "deliveryChannel": "pickup-in-point",
                                    "pickupPointId": "supernossoioxua_56",
                                    "price": 0,
                                },
                            ],
                        }
                    ],
                },
            )
        return httpx.Response(404)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter("supernosso", "https://www.supernosso.com", client=client)
            session = await adapter.resolve_pickup_session("31270110")
            assert session.pickup_point_id == "supernossoiodelrey_423"

            candidate = CatalogCandidate(
                sku_id="18343",
                product_id="100",
                title="Arroz Branco Camil Tipo 1 5kg",
                seller_id="1",
            )
            quote = await adapter.quote_pickup(candidate, session)
            assert quote.in_stock is True
            assert quote.pickup_point_id == "supernossoioxua_56"
            assert quote.price == 22.99
            assert quote.unit_price == 4.60
            assert quote.unit_type == "kg"
            assert session.pickup_point_id == "supernossoioxua_56"
            assert session.pickup_point_name == "Retirar na Loja (56)"

    asyncio.run(run())


def test_vtex_pinned_session_enforces_strict_pickup_branch() -> None:
    """Explicitly pinned pickup_point_id must not fall back to another pickup branch."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/checkout/pub/pickup-points":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "distance": 3.0,
                            "pickupPoint": {
                                "id": "supernossoiodelrey_423",
                                "friendlyName": "Supernosso Del Rey",
                            },
                        }
                    ]
                },
            )
        if request.url.path == "/api/checkout/pub/orderForms/simulation":
            return httpx.Response(
                200,
                json={
                    "items": [{"id": "18343", "availability": "available", "sellingPrice": 2299}],
                    "logisticsInfo": [
                        {
                            "itemIndex": 0,
                            "slas": [
                                {
                                    "id": "Retirar na Loja (56)",
                                    "deliveryChannel": "pickup-in-point",
                                    "pickupPointId": "supernossoioxua_56",
                                    "price": 0,
                                }
                            ],
                        }
                    ],
                },
            )
        return httpx.Response(404)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter("supernosso", "https://www.supernosso.com", client=client)
            session = await adapter.resolve_pickup_session(
                "31270110", pickup_point_id="supernossoiodelrey_423"
            )
            candidate = CatalogCandidate(
                sku_id="18343",
                product_id="100",
                title="Arroz Branco Camil Tipo 1 5kg",
                seller_id="1",
            )
            quote = await adapter.quote_pickup(candidate, session)
            assert quote.in_stock is False
            assert quote.pickup_point_id == "supernossoiodelrey_423"

    asyncio.run(run())


def test_vtex_search_catalog_filters_pet_food_and_ranks_query_tokens() -> None:
    """KI-001: Exclude Pet Shop category mismatch and rank 'arroz 5kg' matches above 1kg."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            206,
            json=[
                {
                    "productId": "pet-1",
                    "productName": "Ração para Cães Dog Chow Carne, Frango e Arroz 2,5kg",
                    "categories": ["/Pet Shop/Cães/Ração Para Cães/"],
                    "items": [{"itemId": "47731", "sellers": [{"sellerId": "1"}]}],
                },
                {
                    "productId": "rice-1kg",
                    "productName": "Arroz Branco Camil 1kg",
                    "categories": ["/Mercearia/Arroz/"],
                    "items": [{"itemId": "11111", "sellers": [{"sellerId": "1"}]}],
                },
                {
                    "productId": "rice-5kg",
                    "productName": "Arroz Tio João Parboilizado Pacote 5 kg",
                    "categories": ["/Mercearia/Arroz/"],
                    "items": [{"itemId": "18096", "sellers": [{"sellerId": "1"}]}],
                },
            ],
        )

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter("supernosso", "https://www.supernosso.com", client=client)
            session = StoreSessionConfig(
                store_slug="supernosso",
                base_url="https://www.supernosso.com",
                cep="31270110",
            )
            candidates = await adapter.search_catalog("arroz 5kg", session, limit=5)
            titles = [c.title for c in candidates]
            assert all("Ração" not in t for t in titles)
            assert titles[0] == "Arroz Tio João Parboilizado Pacote 5 kg"
            assert titles[1] == "Arroz Branco Camil 1kg"

    asyncio.run(run())


def test_vtex_cookie_and_user_agent_overrides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pytest.TempPathFactory
) -> None:
    """Hypothesis 3: Env vars and JSON session cache inject cookies and User-Agent headers."""
    cache_file = tmp_path / "carrefour.json"
    cache_file.write_text(
        json.dumps({"cookies": {"vtex_segment": "seg-cache"}, "user_agent": "CacheUA/1.0"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("SCOUT_SESSION_CACHE", str(cache_file))
    monkeypatch.setenv("SCOUT_CARREFOUR_COOKIE", "cf_clearance=abc123; __cf_bm=xyz")
    monkeypatch.setenv("USER_AGENT", "ScoutCustomUA/2.0")

    seen_headers: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(
            (
                request.url.path,
                request.headers.get("cookie", ""),
                request.headers.get("user-agent", ""),
            )
        )
        if request.url.path == "/api/checkout/pub/pickup-points":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "distance": 1.0,
                            "pickupPoint": {"id": "pp-1", "friendlyName": "Store 1"},
                        }
                    ]
                },
            )
        if request.url.path == "/api/checkout/pub/regions":
            return httpx.Response(200, json=[{"id": "v2.REG1"}])
        if request.url.path == "/api/checkout/pub/orderForms/simulation":
            return httpx.Response(
                200,
                json={
                    "items": [{"id": "sku-1", "availability": "available", "sellingPrice": 1998}],
                    "logisticsInfo": [
                        {
                            "itemIndex": 0,
                            "slas": [
                                {
                                    "id": "Click & Retire",
                                    "deliveryChannel": "pickup-in-point",
                                    "pickupPointId": "pp-1",
                                    "price": 0,
                                }
                            ],
                        }
                    ],
                },
            )
        return httpx.Response(404)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter(
                "carrefour", "https://carrefourbrfood.vtexcommercestable.com.br", client=client
            )
            session = await adapter.resolve_pickup_session("31270110")
            assert session.cookies["vtex_segment"] == "seg-cache"
            assert session.cookies["cf_clearance"] == "abc123"
            assert session.cookies["__cf_bm"] == "xyz"
            assert session.user_agent == "ScoutCustomUA/2.0"

            candidate = CatalogCandidate(
                sku_id="sku-1", product_id="p-1", title="Arroz Patosul 5kg", seller_id="1"
            )
            quote = await adapter.quote_pickup(candidate, session)
            assert quote.in_stock is True
            assert quote.price == 19.98

    asyncio.run(run())
    assert len(seen_headers) >= 3
    for _path, cookie_hdr, ua_hdr in seen_headers:
        assert "cf_clearance=abc123" in cookie_hdr
        assert "vtex_segment=seg-cache" in cookie_hdr
        assert ua_hdr == "ScoutCustomUA/2.0"


def test_vtex_carrefour_intelligent_search_and_sales_channel() -> None:
    """Carrefour Food uses sales_channel=2, regionId, count=30, and intelligent-search/trade-policy/2."""
    seen_is_params: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/checkout/pub/pickup-points":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "distance": 2.7,
                            "pickupPoint": {
                                "id": "carrefourbr161_carrefourbrfood161-161_2",
                                "friendlyName": "HIPERMERCADO PAMPULHA",
                            },
                        }
                    ]
                },
            )
        if request.url.path == "/api/checkout/pub/regions":
            assert request.url.params["postalCode"] == "31270110"
            return httpx.Response(200, json=[{"id": "v2.BHREGION"}])
        if (
            request.url.path
            == "/api/io/_v/api/intelligent-search/product_search/trade-policy/2"
        ):
            params = dict(request.url.params)
            seen_is_params.append(params)
            if params.get("query") == "arroz 5kg" and params.get("regionId") == "v2.BHREGION":
                return httpx.Response(
                    200,
                    json={
                        "products": [
                            {
                                "productId": "327255303",
                                "productName": "ARROZ TP 1 PATOSUL 5KG",
                                "link": "/arroz-tp-1-patosul-5kg-4029445/p",
                                "categories": ["/Mercearia/Arroz/"],
                                "items": [
                                    {
                                        "itemId": "328832260",
                                        "nameComplete": "ARROZ TP 1 PATOSUL 5KG",
                                        "measurementUnit": "un",
                                        "unitMultiplier": 1,
                                        "sellers": [{"sellerId": "1"}],
                                    }
                                ],
                            }
                        ]
                    },
                )
            return httpx.Response(200, json={"products": []})
        if request.url.path == "/api/checkout/pub/orderForms/simulation":
            assert request.url.params["sc"] == "2"
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "328832260",
                            "availability": "available",
                            "sellingPrice": 1998,
                            "listPrice": 1998,
                        }
                    ],
                    "logisticsInfo": [
                        {
                            "itemIndex": 0,
                            "slas": [
                                {
                                    "id": "Click & Retire (carrefourbrfood161-161_2)",
                                    "name": "Click & Retire (carrefourbrfood161-161_2)",
                                    "deliveryChannel": "pickup-in-point",
                                    "pickupPointId": "carrefourbrfood161_carrefourbrfood161-161_2",
                                    "price": 0,
                                }
                            ],
                        }
                    ],
                },
            )
        return httpx.Response(404)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter(
                "carrefour", "https://carrefourbrfood.vtexcommercestable.com.br", client=client
            )
            session = await adapter.resolve_pickup_session("31270110")
            assert session.sales_channel == "2"
            assert session.region_id == "v2.BHREGION"

            candidates = await adapter.search_catalog("arroz 5kg", session, limit=5)
            assert seen_is_params[0]["query"] == "arroz 5kg"
            assert seen_is_params[0]["regionId"] == "v2.BHREGION"
            assert int(seen_is_params[0]["count"]) >= 30
            assert len(candidates) == 1
            assert candidates[0].sku_id == "328832260"
            assert (
                candidates[0].product_url
                == "https://carrefourbrfood.vtexcommercestable.com.br/arroz-tp-1-patosul-5kg-4029445/p"
            )

            quote = await adapter.quote_pickup(candidates[0], session)
            assert quote.in_stock is True
            assert quote.price == 19.98
            assert quote.unit_price == 4.0
            assert quote.unit_type == "kg"
            assert quote.pickup_point_id == "carrefourbrfood161_carrefourbrfood161-161_2"

    asyncio.run(run())


def test_vtex_public_url_and_pickup_branch_name() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/checkout/pub/pickup-points":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "distance": 1.2,
                            "pickupPoint": {
                                "id": "carrefourbr161_carrefourbrfood161-161_2",
                                "friendlyName": "HIPERMERCADO PAMPULHA",
                            },
                        }
                    ]
                },
            )
        if request.url.path == "/api/checkout/pub/regions":
            return httpx.Response(200, json=[{"id": "v2.BHREGION"}])
        if (
            request.url.path
            == "/api/io/_v/api/intelligent-search/product_search/trade-policy/2"
        ):
            return httpx.Response(
                200,
                json={
                    "products": [
                        {
                            "productId": "327255303",
                            "productName": "ARROZ TP 1 PATOSUL 5KG",
                            "link": "/arroz-tp-1-patosul-5kg-4029445/p",
                            "categories": ["/Mercearia/Arroz/"],
                            "items": [
                                {
                                    "itemId": "328832260",
                                    "nameComplete": "ARROZ TP 1 PATOSUL 5KG",
                                    "measurementUnit": "un",
                                    "unitMultiplier": 1,
                                    "sellers": [{"sellerId": "1"}],
                                }
                            ],
                        }
                    ]
                },
            )
        if request.url.path == "/api/checkout/pub/orderForms/simulation":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "328832260",
                            "availability": "available",
                            "sellingPrice": 1998,
                            "listPrice": 1998,
                        }
                    ],
                    "logisticsInfo": [
                        {
                            "itemIndex": 0,
                            "slas": [
                                {
                                    "id": "Click & Retire (carrefourbrfood161-161_2)",
                                    "name": "Click & Retire (carrefourbrfood161-161_2)",
                                    "deliveryChannel": "pickup-in-point",
                                    "pickupPointId": "carrefourbrfood161_carrefourbrfood161-161_2",
                                    "pickupStoreInfo": {"friendlyName": "HIPERMERCADO PAMPULHA"},
                                    "price": 0,
                                }
                            ],
                        }
                    ],
                },
            )
        return httpx.Response(404)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter(
                "carrefour", "https://carrefourbrfood.vtexcommercestable.com.br", client=client
            )
            session = await adapter.resolve_pickup_session("31270110")
            assert session.pickup_branch_name == "HIPERMERCADO PAMPULHA"

            candidates = await adapter.search_catalog("arroz 5kg", session, limit=5)
            assert len(candidates) == 1
            assert (
                candidates[0].product_url
                == "https://carrefourbrfood.vtexcommercestable.com.br/arroz-tp-1-patosul-5kg-4029445/p"
            )
            assert (
                candidates[0].public_url
                == "https://mercado.carrefour.com.br/arroz-tp-1-patosul-5kg-4029445/p"
            )

            quote = await adapter.quote_pickup(candidates[0], session)
            assert quote.in_stock is True
            assert quote.pickup_branch_name == "HIPERMERCADO PAMPULHA"
            assert (
                quote.public_url
                == "https://mercado.carrefour.com.br/arroz-tp-1-patosul-5kg-4029445/p"
            )

    asyncio.run(run())


def test_vtex_carrefour_recall_fallback_filters_pack_sizes_and_augments_brands() -> None:
    """When regional exact search returns <3 items, augment with base-token & un-regioned 5kg matches."""
    seen_calls: list[dict[str, str]] = []

    def _make_product(
        pid: str,
        sku_id: str,
        name: str,
        *,
        unit: str = "un",
        multiplier: float = 1.0,
        brand: str = "Marca",
    ) -> dict:
        return {
            "productId": pid,
            "productName": name,
            "brand": brand,
            "link": f"/prod-{pid}/p",
            "categories": ["/Mercearia/Arroz/"],
            "items": [
                {
                    "itemId": sku_id,
                    "nameComplete": name,
                    "measurementUnit": unit,
                    "unitMultiplier": multiplier,
                    "sellers": [{"sellerId": "1"}],
                }
            ],
        }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/checkout/pub/pickup-points":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "distance": 2.7,
                            "pickupPoint": {
                                "id": "carrefourbr161_carrefourbrfood161-161_2",
                                "friendlyName": "HIPERMERCADO PAMPULHA",
                            },
                        }
                    ]
                },
            )
        if request.url.path == "/api/checkout/pub/regions":
            return httpx.Response(200, json=[{"id": "v2.BHREGION"}])
        if (
            request.url.path
            == "/api/io/_v/api/intelligent-search/product_search/trade-policy/2"
        ):
            params = dict(request.url.params)
            seen_calls.append(params)
            assert int(params["count"]) >= 30
            q = params.get("query")
            reg = params.get("regionId")
            if q == "arroz 5kg" and reg == "v2.BHREGION":
                return httpx.Response(
                    200,
                    json={
                        "products": [
                            _make_product("p1", "sku-patosul", "ARROZ TP 1 PATOSUL 5KG", brand="Patosul")
                        ]
                    },
                )
            if q == "arroz" and reg == "v2.BHREGION":
                return httpx.Response(
                    200,
                    json={
                        "products": [
                            _make_product(
                                "p-bar",
                                "sku-bar",
                                "Barrinha de Flocos de Arroz Integral 100g",
                            ),
                            _make_product(
                                "p-spec",
                                "sku-camil-spec",
                                "Arroz Branco Camil Tipo 1",
                                unit="kg",
                                multiplier=5.0,
                                brand="Camil",
                            ),
                        ]
                    },
                )
            if q == "arroz 5kg" and reg is None:
                return httpx.Response(
                    200,
                    json={
                        "products": [
                            _make_product("p1", "sku-patosul", "ARROZ TP 1 PATOSUL 5KG", brand="Patosul"),
                        ]
                    },
                )
            if q == "arroz" and reg is None:
                return httpx.Response(
                    200,
                    json={
                        "products": [
                            _make_product(
                                "p2",
                                "sku-tiojoao",
                                "Arroz Branco Longo-fino Tipo 1 Tio João 5 KG",
                                brand="Tio João",
                            ),
                            _make_product(
                                "p3",
                                "sku-pratofino",
                                "Arroz Branco Prato Fino Tipo 1 5000g",
                                brand="Prato Fino",
                            ),
                            _make_product(
                                "p4",
                                "sku-1kg",
                                "Arroz Branco Camil Tipo 1 1kg",
                                brand="Camil",
                            ),
                            _make_product(
                                "p5",
                                "sku-panela",
                                "Panela de Arroz Elétrica 5 Xícaras",
                            ),
                        ]
                    },
                )
        return httpx.Response(404)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter(
                "carrefour", "https://carrefourbrfood.vtexcommercestable.com.br", client=client
            )
            session = await adapter.resolve_pickup_session("31270110")
            candidates = await adapter.search_catalog("arroz 5kg", session, limit=10)
            skus = [c.sku_id for c in candidates]
            assert skus == [
                "sku-patosul",
                "sku-tiojoao",
                "sku-camil-spec",
                "sku-pratofino",
            ]
            assert len(seen_calls) == 4
            assert seen_calls[0]["regionId"] == "v2.BHREGION"
            assert seen_calls[1]["query"] == "arroz"
            assert seen_calls[1]["regionId"] == "v2.BHREGION"
            assert "regionId" not in seen_calls[2]
            assert seen_calls[3]["query"] == "arroz"
            assert "regionId" not in seen_calls[3]

    asyncio.run(run())


def test_is_in_store_estimate_and_quote_pickup_shelf_presence() -> None:
    """Immediate estimates (0bd, *h) mark in_store_now=True and win equal-fee SLA ties."""
    assert is_in_store_estimate("0bd") is True
    assert is_in_store_estimate("2h") is True
    assert is_in_store_estimate("0.5h") is True
    assert is_in_store_estimate(" 2H ") is True
    assert is_in_store_estimate("119m") is True
    assert is_in_store_estimate("60m") is True
    assert is_in_store_estimate("1bd") is False
    assert is_in_store_estimate("3bd") is False
    assert is_in_store_estimate(None) is False
    assert is_in_store_estimate("") is False

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/checkout/pub/orderForms/simulation":
            body = json.loads(request.content)
            sku_id = body["items"][0]["id"]
            if sku_id == "sku-tie":
                return httpx.Response(
                    200,
                    json={
                        "items": [{"id": "sku-tie", "availability": "available", "sellingPrice": 2500}],
                        "logisticsInfo": [
                            {
                                "itemIndex": 0,
                                "slas": [
                                    {
                                        "id": "transfer-sla",
                                        "deliveryChannel": "pickup-in-point",
                                        "pickupPointId": "pp-1",
                                        "price": 0,
                                        "shippingEstimate": "2bd",
                                    },
                                    {
                                        "id": "shelf-sla",
                                        "deliveryChannel": "pickup-in-point",
                                        "pickupPointId": "pp-1",
                                        "price": 0,
                                        "shippingEstimate": "2h",
                                    },
                                ],
                            }
                        ],
                    },
                )
            if sku_id == "sku-0bd":
                return httpx.Response(
                    200,
                    json={
                        "items": [{"id": "sku-0bd", "availability": "available", "sellingPrice": 1990}],
                        "logisticsInfo": [
                            {
                                "itemIndex": 0,
                                "slas": [
                                    {
                                        "id": "shelf-0bd",
                                        "deliveryChannel": "pickup-in-point",
                                        "pickupPointId": "pp-1",
                                        "price": 0,
                                        "shippingEstimate": "0bd",
                                    }
                                ],
                            }
                        ],
                    },
                )
            if sku_id == "sku-3bd":
                return httpx.Response(
                    200,
                    json={
                        "items": [{"id": "sku-3bd", "availability": "available", "sellingPrice": 1990}],
                        "logisticsInfo": [
                            {
                                "itemIndex": 0,
                                "slas": [
                                    {
                                        "id": "transfer-3bd",
                                        "deliveryChannel": "pickup-in-point",
                                        "pickupPointId": "pp-1",
                                        "price": 0,
                                        "shippingEstimate": "3bd",
                                    }
                                ],
                            }
                        ],
                    },
                )
            if sku_id == "sku-oos":
                return httpx.Response(
                    200,
                    json={
                        "items": [{"id": "sku-oos", "availability": "withoutStock", "sellingPrice": 1990}],
                        "logisticsInfo": [
                            {
                                "itemIndex": 0,
                                "slas": [
                                    {
                                        "id": "shelf-oos",
                                        "deliveryChannel": "pickup-in-point",
                                        "pickupPointId": "pp-1",
                                        "price": 0,
                                        "shippingEstimate": "2h",
                                    }
                                ],
                            }
                        ],
                    },
                )
        return httpx.Response(404)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter("carrefour", "https://carrefour.example", client=client)
            session = StoreSessionConfig(
                store_slug="carrefour",
                base_url="https://carrefour.example",
                cep="31270110",
                pickup_point_id="pp-1",
            )
            q_tie = await adapter.quote_pickup(
                CatalogCandidate(sku_id="sku-tie", product_id="p1", title="Arroz 5kg"), session
            )
            assert q_tie.in_stock is True
            assert q_tie.shipping_estimate == "2h"
            assert q_tie.in_store_now is True

            q_0bd = await adapter.quote_pickup(
                CatalogCandidate(sku_id="sku-0bd", product_id="p2", title="Feijao 1kg"), session
            )
            assert q_0bd.in_stock is True
            assert q_0bd.shipping_estimate == "0bd"
            assert q_0bd.in_store_now is True

            q_3bd = await adapter.quote_pickup(
                CatalogCandidate(sku_id="sku-3bd", product_id="p3", title="Cafe 500g"), session
            )
            assert q_3bd.in_stock is True
            assert q_3bd.shipping_estimate == "3bd"
            assert q_3bd.in_store_now is False

            q_oos = await adapter.quote_pickup(
                CatalogCandidate(sku_id="sku-oos", product_id="p4", title="Acucar 1kg"), session
            )
            assert q_oos.in_stock is False
            assert q_oos.shipping_estimate is None
            assert q_oos.in_store_now is False

    asyncio.run(run())


def test_normalize_unit_price_multipack_variants_and_no_false_positives() -> None:
    """Detached pack counts multiply mass/volume once without false-matching Tipo 1 or 5 Xicaras."""
    assert normalize_unit_price(75.0, "Kit Arroz Camil 5kg 3 Unidades") == UnitNorm(
        unit_price=5.0, unit_type="kg"
    )
    assert normalize_unit_price(75.0, "Arroz Camil 5kg c/ 3") == UnitNorm(
        unit_price=5.0, unit_type="kg"
    )
    assert normalize_unit_price(75.0, "Kit 3 Arroz Camil 5kg") == UnitNorm(
        unit_price=5.0, unit_type="kg"
    )
    assert normalize_unit_price(75.0, "Kit 3x Arroz Camil 5kg") == UnitNorm(
        unit_price=5.0, unit_type="kg"
    )
    assert normalize_unit_price(75.0, "Kit 3xArroz 5kg") == UnitNorm(
        unit_price=5.0, unit_type="kg"
    )
    assert normalize_unit_price(75.0, "Arroz Camil 5kg 3x") == UnitNorm(
        unit_price=5.0, unit_type="kg"
    )
    assert normalize_unit_price(75.0, "Kit 3 Arroz Camil 5kg 3 Unidades") == UnitNorm(
        unit_price=5.0, unit_type="kg"
    )
    assert normalize_unit_price(42.0, "Cerveja 350ml c/ 12") == UnitNorm(
        unit_price=10.0, unit_type="L"
    )
    assert normalize_unit_price(21.0, "Pack 6x350ml") == UnitNorm(
        unit_price=10.0, unit_type="L"
    )
    assert normalize_unit_price(25.0, "Arroz Tipo 1 Camil 5kg") == UnitNorm(
        unit_price=5.0, unit_type="kg"
    )
    assert normalize_unit_price(150.0, "Panela de Arroz Eletrica 5 Xicaras") is None


@pytest.mark.live
@pytest.mark.parametrize(
    ("store_slug", "base_url"),
    [
        ("carrefour", "https://carrefourbrfood.vtexcommercestable.com.br"),
        ("supernosso", "https://www.supernosso.com"),
        ("atacadao", "https://www.atacadao.com.br"),
        ("apoio", "https://www.apoioentrega.com"),
    ],
)
def test_vtex_live_probe_cep_31270110_arroz_5kg(store_slug: str, base_url: str) -> None:
    """Manual live probe against all 4 VTEX Click & Collect stores for CEP 31270110."""

    async def run() -> None:
        adapter = VtexAdapter(store_slug, base_url)
        session = await adapter.resolve_pickup_session("31270110")
        assert session.pickup_point_id
        candidates = await adapter.search_catalog("arroz 5kg", session, limit=5)
        assert len(candidates) > 0
        quotes = [await adapter.quote_pickup(candidate, session) for candidate in candidates]
        assert len(quotes) > 0
        assert all(q.delivery_channel == "pickup-in-point" for q in quotes)
        in_stock_quotes = [q for q in quotes if q.in_stock]
        for quote in in_stock_quotes:
            assert quote.price is not None and quote.price > 0
            assert len(quote.scraped_date) == 10

    asyncio.run(run())


def test_vtex_store_presets_and_cli_choices() -> None:
    import subprocess
    import sys

    from backend.scrapers.vtex import (
        _DEFAULT_SALES_CHANNEL,
        DEFAULT_VTEX_STORES,
        VTEX_STORE_PRESETS,
    )

    assert set(DEFAULT_VTEX_STORES) == {"carrefour", "supernosso", "atacadao", "apoio"}
    assert set(VTEX_STORE_PRESETS) == {"carrefour", "supernosso", "atacadao", "apoio"}
    assert _DEFAULT_SALES_CHANNEL == {"carrefour": "2", "apoio": "5"}
    assert VTEX_STORE_PRESETS["atacadao"].probe_wholesale is True
    assert VTEX_STORE_PRESETS["atacadao"].allow_unregioned_is_fallback is False
    assert VTEX_STORE_PRESETS["atacadao"].allow_catalog_fallback is False
    assert VTEX_STORE_PRESETS["apoio"].sales_channel == "5"
    assert VTEX_STORE_PRESETS["apoio"].probe_wholesale is True

    proc = subprocess.run(
        [sys.executable, "-m", "backend.scrapers.vtex", "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    for slug in ("all", "carrefour", "supernosso", "atacadao", "apoio"):
        assert slug in proc.stdout


def test_vtex_atacadao_regions_no_unregioned_fallback_and_wholesale_probe() -> None:
    seen_is_params: list[dict[str, str]] = []
    seen_sim_quantities: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/checkout/pub/pickup-points":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "distance": 1.2,
                            "pickupPoint": {
                                "id": "atacadaobr720_autoservico_pampulha",
                                "friendlyName": "Pampulha",
                            },
                        }
                    ]
                },
            )
        if request.url.path == "/api/checkout/pub/regions":
            return httpx.Response(200, json=[{"id": "U1cjdjI"}])
        if request.url.path == "/api/io/_v/api/intelligent-search/product_search/trade-policy/1":
            params = dict(request.url.params)
            seen_is_params.append(params)
            assert "regionId" in params and params["regionId"] == "U1cjdjI"
            return httpx.Response(
                200,
                json={
                    "products": [
                        {
                            "productId": "p13743",
                            "productName": "Arroz Tipo 1 5kg",
                            "link": "/arroz-tipo-1-5kg/p",
                            "items": [
                                {
                                    "itemId": "13743",
                                    "nameComplete": "Arroz Tipo 1 5kg",
                                    "sellers": [{"sellerId": "atacadaobr180", "sellerDefault": True}],
                                }
                            ],
                        }
                    ]
                },
            )
        if request.url.path == "/api/checkout/pub/orderForms/simulation":
            body = json.loads(request.content.decode("utf-8"))
            sku_id = body["items"][0]["id"]
            qty = int(body["items"][0]["quantity"])
            seen_sim_quantities.append(qty)
            if sku_id == "13743":
                unit_cents = 2390 if qty >= 6 else 2490
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "id": "13743",
                                "availability": "available",
                                "sellingPrice": unit_cents,
                                "price": unit_cents,
                                "listPrice": 2690,
                                "priceDefinition": {
                                    "reason": "priceTable" if qty >= 6 else "priceTable",
                                },
                            }
                        ],
                        "logisticsInfo": [
                            {
                                "slas": [
                                    {
                                        "id": "atacadaobr180_autoservico_contagem_br_40",
                                        "deliveryChannel": "pickup-in-point",
                                        "pickupPointId": "atacadaobr180_autoservico_contagem_br_40",
                                        "price": 0,
                                        "shippingEstimate": "2h",
                                        "pickupStoreInfo": {
                                            "friendlyName": "Contagem BR 40",
                                        },
                                    }
                                ]
                            }
                        ],
                    },
                )
            if sku_id == "no-wholesale":
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "id": "no-wholesale",
                                "availability": "available",
                                "sellingPrice": 1500,
                                "price": 1500,
                                "priceDefinition": {"reason": None},
                            }
                        ],
                        "logisticsInfo": [
                            {
                                "slas": [
                                    {
                                        "id": "atacadaobr180_autoservico_contagem_br_40",
                                        "deliveryChannel": "pickup-in-point",
                                        "pickupPointId": "atacadaobr180_autoservico_contagem_br_40",
                                        "price": 0,
                                        "shippingEstimate": "2h",
                                    }
                                ]
                            }
                        ],
                    },
                )
        return httpx.Response(404)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter("atacadao", "https://www.atacadao.com.br", client=client)
            session = await adapter.resolve_pickup_session("31270110")
            assert session.sales_channel == "1"
            assert session.region_id == "U1cjdjI"
            assert session.pickup_point_pinned is False

            candidates = await adapter.search_catalog("arroz 5kg", session, limit=5)
            assert len(candidates) == 1
            assert candidates[0].seller_id == "atacadaobr180"
            # Should NOT perform un-regioned fallback even when len(candidates) < 3
            assert all(p.get("regionId") == "U1cjdjI" for p in seen_is_params)

            quote = await adapter.quote_pickup(candidates[0], session)
            assert quote.in_stock is True
            assert quote.price == 24.90
            assert quote.wholesale_price == 23.90
            assert quote.wholesale_min_qty == 6
            assert quote.pickup_point_id == "atacadaobr180_autoservico_contagem_br_40"
            assert quote.pickup_branch_name == "Contagem BR 40"
            assert quote.in_store_now is True
            # Verify breakpoints 3, 6, 12 and intermediate 4, 5 were probed
            assert 1 in seen_sim_quantities
            assert {3, 6, 12, 4, 5} <= set(seen_sim_quantities)

            # SKU with priceDefinition.reason == None skips extra probes
            seen_sim_quantities.clear()
            no_ws_quote = await adapter.quote_pickup(
                CatalogCandidate(
                    sku_id="no-wholesale",
                    product_id="p-no",
                    title="Sal 1kg",
                    seller_id="atacadaobr180",
                ),
                session,
            )
            assert no_ws_quote.price == 15.0
            assert no_ws_quote.wholesale_price is None
            assert no_ws_quote.wholesale_min_qty is None
            assert seen_sim_quantities == [1]

    asyncio.run(run())


def test_vtex_apoio_sales_channel_5_catalog_hint_and_teaser_filtering() -> None:
    seen_paths: list[str] = []
    seen_sim_quantities: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(str(request.url))
        if request.url.path == "/api/checkout/pub/pickup-points":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "distance": 2.1,
                            "pickupPoint": {
                                "id": "1_523",
                                "friendlyName": "Retirar na Loja 523 (523)",
                            },
                        }
                    ]
                },
            )
        if request.url.path == "/api/catalog_system/pub/products/search/":
            assert "%20" in str(request.url)
            assert request.url.params.get("sc") == "5"
            return httpx.Response(
                200,
                json=[
                    {
                        "productId": "p-apoio-1",
                        "productName": "Arroz Prato Fino 5kg",
                        "link": "https://www.apoioentrega.com/arroz-prato-fino-5kg/p",
                        "Quantidade para atacado": ["3"],
                        "items": [
                            {
                                "itemId": "5001",
                                "nameComplete": "Arroz Prato Fino 5kg",
                                "sellers": [
                                    {
                                        "sellerId": "1",
                                        "sellerDefault": True,
                                        "commertialOffer": {
                                            "PromotionTeasers": [
                                                {
                                                    "Name": "Nosso Pay",
                                                    "conditions": {
                                                        "minimumQuantity": 0,
                                                        "parameters": [
                                                            {"name": "PaymentMethodId", "value": "201"}
                                                        ],
                                                    },
                                                }
                                            ]
                                        },
                                    }
                                ],
                            }
                        ],
                    }
                ],
            )
        if request.url.path == "/api/checkout/pub/orderForms/simulation":
            assert request.url.params.get("sc") == "5"
            body = json.loads(request.content.decode("utf-8"))
            qty = int(body["items"][0]["quantity"])
            seen_sim_quantities.append(qty)
            unit_cents = 1849 if qty >= 3 else 1899
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "5001",
                            "availability": "available",
                            "sellingPrice": unit_cents,
                            "price": unit_cents,
                            "priceDefinition": {
                                "reason": "priceTable" if qty >= 3 else "priceTable",
                            },
                        }
                    ],
                    "logisticsInfo": [
                        {
                            "slas": [
                                {
                                    "id": "Retirar na Loja 523 (523)",
                                    "deliveryChannel": "pickup-in-point",
                                    "pickupPointId": "1_523",
                                    "price": 0,
                                    "shippingEstimate": "6h",
                                }
                            ]
                        }
                    ],
                    "ratesAndBenefitsData": {
                        "teaser": [
                            {
                                "name": "Nosso Pay 5%",
                                "conditions": {
                                    "minimumQuantity": 0,
                                    "parameters": [{"name": "PaymentMethodId", "value": "201"}],
                                },
                                "effects": {
                                    "parameters": [{"name": "PercentualDiscount", "value": "5.0"}]
                                },
                            }
                        ]
                    },
                },
            )
        return httpx.Response(404)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter("apoio", "https://www.apoioentrega.com", client=client)
            session = await adapter.resolve_pickup_session("31270110")
            assert session.sales_channel == "5"
            assert session.pickup_point_id == "1_523"

            candidates = await adapter.search_catalog("arroz 5kg", session, limit=5)
            assert len(candidates) == 1
            assert candidates[0].wholesale_min_qty == 3

            quote = await adapter.quote_pickup(candidates[0], session)
            assert quote.in_stock is True
            assert quote.price == 18.99
            assert quote.wholesale_price == 18.49
            assert quote.wholesale_min_qty == 3
            assert quote.in_store_now is True
            # Hinted single probe: only qty=1 and qty=3 simulated
            assert seen_sim_quantities == [1, 3]

    asyncio.run(run())


def test_vtex_passive_wholesale_extraction_and_probe_resilience() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/checkout/pub/orderForms/simulation":
            return httpx.Response(404)
        body = json.loads(request.content.decode("utf-8"))
        sku_id = body["items"][0]["id"]
        qty = int(body["items"][0]["quantity"])
        if sku_id == "passive-teaser":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "passive-teaser",
                            "availability": "available",
                            "sellingPrice": 2000,
                            "price": 2000,
                        }
                    ],
                    "logisticsInfo": [
                        {
                            "slas": [
                                {
                                    "id": "pp-1",
                                    "deliveryChannel": "pickup-in-point",
                                    "pickupPointId": "pp-1",
                                    "price": 0,
                                    "shippingEstimate": "2h",
                                }
                            ]
                        }
                    ],
                    "ratesAndBenefitsData": {
                        "teaser": [
                            {
                                "name": "Leve 3 pague menos",
                                "conditions": {"minimumQuantity": 3, "parameters": []},
                                "effects": {
                                    "parameters": [{"name": "PercentualDiscount", "value": "10.0"}]
                                },
                            }
                        ]
                    },
                },
            )
        if sku_id == "passive-table":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "passive-table",
                            "availability": "available",
                            "sellingPrice": 1000,
                            "price": 1000,
                            "priceTables": [{"minQuantity": 6, "value": 850}],
                        }
                    ],
                    "logisticsInfo": [
                        {
                            "slas": [
                                {
                                    "id": "pp-1",
                                    "deliveryChannel": "pickup-in-point",
                                    "pickupPointId": "pp-1",
                                    "price": 0,
                                    "shippingEstimate": "2h",
                                }
                            ]
                        }
                    ],
                },
            )
        if sku_id == "probe-error":
            if qty > 1:
                return httpx.Response(500)
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "probe-error",
                            "availability": "available",
                            "sellingPrice": 2500,
                            "price": 2500,
                        }
                    ],
                    "logisticsInfo": [
                        {
                            "slas": [
                                {
                                    "id": "pp-1",
                                    "deliveryChannel": "pickup-in-point",
                                    "pickupPointId": "pp-1",
                                    "price": 0,
                                    "shippingEstimate": "2h",
                                }
                            ]
                        }
                    ],
                },
            )
        if sku_id == "oos-sku":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "oos-sku",
                            "availability": "withoutStock",
                            "sellingPrice": 2000,
                            "price": 2000,
                            "priceTables": [{"minQuantity": 3, "value": 1800}],
                        }
                    ],
                    "logisticsInfo": [{"slas": []}],
                },
            )
        return httpx.Response(404)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter("atacadao", "https://www.atacadao.com.br", client=client)
            session = StoreSessionConfig(
                store_slug="atacadao",
                base_url="https://www.atacadao.com.br",
                cep="31270110",
                pickup_point_id="pp-1",
            )

            q_teaser = await adapter.quote_pickup(
                CatalogCandidate(sku_id="passive-teaser", product_id="p1", title="Cafe 500g"),
                session,
            )
            assert q_teaser.wholesale_price == 18.0
            assert q_teaser.wholesale_min_qty == 3

            q_table = await adapter.quote_pickup(
                CatalogCandidate(sku_id="passive-table", product_id="p2", title="Leite 1L"),
                session,
            )
            assert q_table.wholesale_price == 8.5
            assert q_table.wholesale_min_qty == 6

            q_err = await adapter.quote_pickup(
                CatalogCandidate(
                    sku_id="probe-error", product_id="p3", title="Azeite 500ml", wholesale_min_qty=3
                ),
                session,
            )
            assert q_err.in_stock is True
            assert q_err.price == 25.0
            assert q_err.wholesale_price is None
            assert q_err.wholesale_min_qty is None

            q_oos = await adapter.quote_pickup(
                CatalogCandidate(sku_id="oos-sku", product_id="p4", title="Acucar 1kg"),
                session,
            )
            assert q_oos.in_stock is False
            assert q_oos.wholesale_price is None
            assert q_oos.wholesale_min_qty is None

    asyncio.run(run())


def test_store_adapter_quote_pickup_batch_fallback_for_two_arg_duck_adapter() -> None:
    from backend.scrapers.base import StoreAdapter, invoke_quote_pickup_batch

    class TwoArgAdapter:
        async def resolve_pickup_session(
            self, cep: str, pickup_point_id: str | None = None
        ) -> StoreSessionConfig:
            raise NotImplementedError

        async def search_catalog(
            self, query: str, session: StoreSessionConfig, limit: int = 10
        ) -> list[CatalogCandidate]:
            return []

        async def quote_pickup(
            self, candidate: CatalogCandidate, session: StoreSessionConfig
        ) -> PickupQuote:
            return PickupQuote(
                store_slug=session.store_slug,
                sku_id=candidate.sku_id,
                seller_id=candidate.seller_id,
                pickup_point_id=session.pickup_point_id,
                in_stock=True,
                shipping_estimate="0bd",
                in_store_now=True,
                price=12.5,
                scraped_date="2026-12-12",
            )

    adapter = TwoArgAdapter()
    session = StoreSessionConfig(
        store_slug="supernosso",
        base_url="https://www.supernosso.com",
        cep="31270110",
        pickup_point_id="pp-1",
    )
    cands = [
        CatalogCandidate(sku_id=f"sku-{i}", product_id=f"p-{i}", title=f"Item {i} 1kg")
        for i in range(6)
    ]

    async def run() -> None:
        direct = await StoreAdapter.quote_pickup_batch(adapter, cands, session)  # type: ignore[arg-type]
        via_helper = await invoke_quote_pickup_batch(adapter, cands, session)  # type: ignore[arg-type]
        assert [q.sku_id for q in direct] == [f"sku-{i}" for i in range(6)]
        assert [q.sku_id for q in via_helper] == [f"sku-{i}" for i in range(6)]
        assert await invoke_quote_pickup_batch(adapter, [], session) == []  # type: ignore[arg-type]

    asyncio.run(run())


def test_vtex_quote_pickup_batch_chunks_15_maps_item_index_and_updates_session() -> None:
    sim_requests: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/checkout/pub/orderForms/simulation":
            payload = json.loads(request.content.decode("utf-8"))
            req_ids = [str(it["id"]) for it in payload["items"]]
            sim_requests.append(req_ids)

            if len(req_ids) == 15:
                items = []
                logistics_info = []
                for req_idx in reversed(range(15)):
                    sku_id = req_ids[req_idx]
                    extra_tags: dict[str, Any] = {}
                    if sku_id == "sku-2":
                        extra_tags = {
                            "priceTables": [{"minQuantity": 3, "value": 1800}]
                        }
                    items.append(
                        {
                            "id": sku_id,
                            "requestIndex": req_idx,
                            "availability": "available" if sku_id != "sku-5" else "withoutStock",
                            "sellingPrice": 2000 + req_idx * 100,
                            "listPrice": 2500 + req_idx * 100,
                            **extra_tags,
                        }
                    )
                for resp_idx, item in enumerate(items):
                    logistics_info.append(
                        {
                            "itemIndex": resp_idx,
                            "slas": [
                                {
                                    "id": "delivery-1",
                                    "deliveryChannel": "delivery",
                                    "shippingEstimate": "1bd",
                                },
                                {
                                    "id": "pp-new",
                                    "pickupPointId": "pp-new",
                                    "deliveryChannel": "pickup-in-point",
                                    "shippingEstimate": "0bd" if item["id"] != "sku-1" else "2bd",
                                    "pickupStoreInfo": {
                                        "friendlyName": "LOJA BATCH",
                                        "address": {
                                            "street": "Av. Portugal",
                                            "number": "2500",
                                            "neighborhood": "Itapoã",
                                            "city": "Belo Horizonte",
                                            "state": "MG",
                                            "postalCode": "31710-400",
                                            "geoCoordinates": [-43.9555, -19.8444],
                                        },
                                    },
                                },
                            ],
                        }
                    )
                logistics_info.reverse()
                return httpx.Response(200, json={"items": items, "logisticsInfo": logistics_info})

            items = [
                {
                    "id": sku_id,
                    "availability": "available",
                    "sellingPrice": 1500 + idx * 100,
                    "listPrice": 1800,
                }
                for idx, sku_id in enumerate(req_ids)
            ]
            logistics_info = [
                {
                    "itemIndex": idx,
                    "slas": [
                        {
                            "id": "pp-new",
                            "pickupPointId": "pp-new",
                            "deliveryChannel": "pickup-in-point",
                            "shippingEstimate": "2h",
                        }
                    ],
                }
                for idx in range(len(req_ids))
            ]
            return httpx.Response(200, json={"items": items, "logisticsInfo": logistics_info})
        return httpx.Response(404)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter("supernosso", "https://www.supernosso.com", client=client)
            session = StoreSessionConfig(
                store_slug="supernosso",
                base_url="https://www.supernosso.com",
                cep="31270110",
                pickup_point_id="pp-old",
                pickup_point_pinned=False,
            )
            cands = [
                CatalogCandidate(sku_id=f"sku-{i}", product_id=f"p-{i}", title=f"Arroz {i} 5kg")
                for i in range(18)
            ]
            quotes = await adapter.quote_pickup_batch(cands, session)

            assert len(sim_requests) == 2
            assert len(sim_requests[0]) == 15
            assert len(sim_requests[1]) == 3
            assert [q.sku_id for q in quotes] == [f"sku-{i}" for i in range(18)]

            assert quotes[0].in_stock is True
            assert quotes[0].price == 20.0
            assert quotes[0].in_store_now is True
            assert quotes[1].in_store_now is False
            assert quotes[1].shipping_estimate == "2bd"
            assert quotes[2].wholesale_price == 18.0
            assert quotes[2].wholesale_min_qty == 3
            assert quotes[5].in_stock is False
            assert quotes[17].price == 17.0
            assert quotes[17].in_store_now is True
            assert session.pickup_point_id == "pp-new"
            assert session.pickup_branch_name == "LOJA BATCH"
            assert session.latitude == -19.8444

    asyncio.run(run())


def test_vtex_quote_pickup_batch_partial_fallback_and_teaser_isolation() -> None:
    single_sim_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/checkout/pub/orderForms/simulation":
            return httpx.Response(404)
        payload = json.loads(request.content.decode("utf-8"))
        req_ids = [str(it["id"]) for it in payload["items"]]

        if len(req_ids) > 1 and "err-1" in req_ids:
            return httpx.Response(500, json={"error": "chunk error"})

        if len(req_ids) > 1 and "iso-1" in req_ids:
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"id": "iso-1", "availability": "available", "sellingPrice": 1000},
                        {"id": "iso-2", "availability": "available", "sellingPrice": 1200},
                    ],
                    "logisticsInfo": [
                        {
                            "itemIndex": 0,
                            "slas": [
                                {
                                    "id": "pp-1",
                                    "pickupPointId": "pp-1",
                                    "deliveryChannel": "pickup-in-point",
                                    "shippingEstimate": "0bd",
                                }
                            ],
                        },
                        {
                            "itemIndex": 1,
                            "slas": [
                                {
                                    "id": "pp-1",
                                    "pickupPointId": "pp-1",
                                    "deliveryChannel": "pickup-in-point",
                                    "shippingEstimate": "0bd",
                                }
                            ],
                        },
                    ],
                    "ratesAndBenefitsData": {
                        "teaser": [
                            {
                                "conditions": {"minimumQuantity": 3},
                                "effects": {
                                    "parameters": [{"name": "nominalDiscount", "value": "2.00"}]
                                },
                            }
                        ]
                    },
                },
            )

        sku_id = req_ids[0]
        single_sim_calls.append(sku_id)
        if sku_id == "iso-1":
            return httpx.Response(
                200,
                json={
                    "items": [{"id": "iso-1", "availability": "available", "sellingPrice": 1000}],
                    "logisticsInfo": [
                        {
                            "itemIndex": 0,
                            "slas": [
                                {
                                    "id": "pp-1",
                                    "pickupPointId": "pp-1",
                                    "deliveryChannel": "pickup-in-point",
                                    "shippingEstimate": "0bd",
                                }
                            ],
                        }
                    ],
                    "ratesAndBenefitsData": {
                        "teaser": [
                            {
                                "conditions": {"minimumQuantity": 3},
                                "effects": {
                                    "parameters": [{"name": "nominalDiscount", "value": "2.00"}]
                                },
                            }
                        ]
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "items": [{"id": sku_id, "availability": "available", "sellingPrice": 1200}],
                "logisticsInfo": [
                    {
                        "itemIndex": 0,
                        "slas": [
                            {
                                "id": "pp-1",
                                "pickupPointId": "pp-1",
                                "deliveryChannel": "pickup-in-point",
                                "shippingEstimate": "0bd",
                            }
                        ],
                    }
                ],
            },
        )

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter("supernosso", "https://www.supernosso.com", client=client)
            session = StoreSessionConfig(
                store_slug="supernosso",
                base_url="https://www.supernosso.com",
                cep="31270110",
                pickup_point_id="pp-1",
            )
            cands_err = [
                CatalogCandidate(sku_id="err-1", product_id="p1", title="Item A 1kg"),
                CatalogCandidate(sku_id="ok-2", product_id="p2", title="Item B 1kg"),
            ]
            quotes_err = await adapter.quote_pickup_batch(cands_err, session)
            assert [q.price for q in quotes_err] == [12.0, 12.0]

            cands_iso = [
                CatalogCandidate(sku_id="iso-1", product_id="p3", title="Item C 1kg"),
                CatalogCandidate(sku_id="iso-2", product_id="p4", title="Item D 1kg"),
            ]
            quotes_iso = await adapter.quote_pickup_batch(cands_iso, session)
            assert quotes_iso[0].wholesale_price == 8.0
            assert quotes_iso[0].wholesale_min_qty == 3
            assert quotes_iso[1].wholesale_price is None
            assert quotes_iso[1].wholesale_min_qty is None
            assert "iso-1" in single_sim_calls and "iso-2" in single_sim_calls

    asyncio.run(run())


def test_run_cli_uses_pooled_client_and_quote_pickup_batch(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from backend.scrapers import vtex as vtex_mod

    batch_calls: list[str] = []

    class FakeCliAdapter:
        def __init__(
            self, store_slug: str, base_url: str, client: httpx.AsyncClient | None = None
        ) -> None:
            self.store_slug = store_slug
            self.base_url = base_url
            self.client = client

        async def resolve_pickup_session(self, cep: str) -> StoreSessionConfig:
            return StoreSessionConfig(
                store_slug=self.store_slug,
                base_url=self.base_url,
                cep=cep,
                pickup_point_id=f"pp-{self.store_slug}",
                pickup_point_name=f"Branch {self.store_slug}",
            )

        async def search_catalog(
            self, query: str, session: StoreSessionConfig, limit: int = 10
        ) -> list[CatalogCandidate]:
            return [
                CatalogCandidate(
                    sku_id=f"{self.store_slug}-1",
                    product_id="p1",
                    title="Arroz 5kg",
                )
            ]

        async def quote_pickup_batch(
            self,
            candidates: list[CatalogCandidate],
            session: StoreSessionConfig,
            quantity: int = 1,
        ) -> list[PickupQuote]:
            assert self.client is not None
            batch_calls.append(self.store_slug)
            return [
                PickupQuote(
                    store_slug=self.store_slug,
                    sku_id=c.sku_id,
                    seller_id=c.seller_id,
                    pickup_point_id=session.pickup_point_id,
                    in_stock=True,
                    shipping_estimate="0bd",
                    in_store_now=True,
                    price=22.5,
                    unit_price=4.5,
                    unit_type="kg",
                    scraped_date="2026-12-12",
                )
                for c in candidates
            ]

    monkeypatch.setattr(vtex_mod, "VtexAdapter", FakeCliAdapter)
    exit_code = asyncio.run(vtex_mod._run_cli("arroz 5kg", "31270110", "all", 5))
    assert exit_code == 0
    assert set(batch_calls) == set(vtex_mod.DEFAULT_VTEX_STORES)
    out = capsys.readouterr().out
    for slug in vtex_mod.DEFAULT_VTEX_STORES:
        assert f"[{slug}]" in out


def test_resolve_pickup_session_prefers_pampulha_branch_by_haversine() -> None:
    """resolve_pickup_session prefers <= 6.0 km Haversine branch even if VTEX distance order differs."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/pickup-points"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "distance": 1.0,
                            "pickupPoint": {
                                "id": "belvedere_far",
                                "friendlyName": "Carrefour Belvedere",
                                "address": {
                                    "street": "Rodovia BR-356",
                                    "number": "3049",
                                    "neighborhood": "Belvedere",
                                    "geoCoordinates": [-43.9400, -19.9500],
                                },
                            },
                        },
                        {
                            "distance": 4.5,
                            "pickupPoint": {
                                "id": "pampulha_near",
                                "friendlyName": "Carrefour Pampulha",
                                "address": {
                                    "street": "Av. Antônio Carlos",
                                    "number": "6600",
                                    "neighborhood": "Pampulha",
                                    "geoCoordinates": [-43.9632, -19.8654],
                                },
                            },
                        },
                    ]
                },
            )
        return httpx.Response(200, json=[{"id": "reg1"}])

    async def _run() -> StoreSessionConfig:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter(
                "carrefour",
                "https://carrefourbrfood.vtexcommercestable.com.br",
                client=client,
            )
            return await adapter.resolve_pickup_session(
                "31270110",
                home_lat=-19.8634,
                home_lng=-43.9667,
            )

    session = asyncio.run(_run())
    assert session.pickup_point_id == "pampulha_near"
    assert session.pickup_branch_name == "Carrefour Pampulha"
    assert session.home_lat == pytest.approx(-19.8634)
    assert session.home_lng == pytest.approx(-43.9667)


def test_unpinned_quote_pickup_and_batch_prefer_pampulha_sla_over_distant_sla() -> None:
    """Unpinned quote_pickup and quote_pickup_batch prefer <= 6.0 km pickup-in-point SLA."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/orderForms/simulation"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "sku-1",
                            "requestIndex": 0,
                            "availability": "available",
                            "sellingPrice": 2490,
                            "priceDefinition": {"reason": None},
                        }
                    ],
                    "logisticsInfo": [
                        {
                            "itemIndex": 0,
                            "slas": [
                                {
                                    "id": "distant_1",
                                    "pickupPointId": "distant_1",
                                    "deliveryChannel": "pickup-in-point",
                                    "shippingEstimate": "0bd",
                                    "price": 0,
                                    "pickupStoreInfo": {
                                        "friendlyName": "Supernosso Belvedere",
                                        "address": {
                                            "street": "Av. Celso Porfírio Machado",
                                            "neighborhood": "Belvedere",
                                            "geoCoordinates": [-43.9400, -19.9500],
                                        },
                                    },
                                },
                                {
                                    "id": "pampulha_near",
                                    "pickupPointId": "pampulha_near",
                                    "deliveryChannel": "pickup-in-point",
                                    "shippingEstimate": "0bd",
                                    "price": 0,
                                    "pickupStoreInfo": {
                                        "friendlyName": "Supernosso Pampulha",
                                        "address": {
                                            "street": "Av. Presidente Antônio Carlos",
                                            "neighborhood": "Pampulha",
                                            "geoCoordinates": [-43.9632, -19.8654],
                                        },
                                    },
                                },
                            ],
                        }
                    ],
                },
            )
        return httpx.Response(404)

    cand = CatalogCandidate(sku_id="sku-1", product_id="p1", title="Arroz 5kg")

    async def _run() -> tuple[PickupQuote, list[PickupQuote]]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter(
                "supernosso",
                "https://www.supernosso.com",
                client=client,
            )
            sess_single = StoreSessionConfig(
                store_slug="supernosso",
                base_url="https://www.supernosso.com",
                cep="31270110",
                pickup_point_id="distant_1",
                pickup_point_pinned=False,
                home_lat=-19.8634,
                home_lng=-43.9667,
            )
            q_single = await adapter.quote_pickup(cand, sess_single)

            sess_batch = StoreSessionConfig(
                store_slug="supernosso",
                base_url="https://www.supernosso.com",
                cep="31270110",
                pickup_point_id="distant_1",
                pickup_point_pinned=False,
                home_lat=-19.8634,
                home_lng=-43.9667,
            )
            q_batch = await adapter.quote_pickup_batch([cand], sess_batch)
            return q_single, q_batch

    q_single, q_batch = asyncio.run(_run())
    assert q_single.in_stock is True
    assert q_single.pickup_point_id == "pampulha_near"
    assert q_batch[0].in_stock is True
    assert q_batch[0].pickup_point_id == "pampulha_near"


def test_pinned_quote_pickup_preserves_strict_pickup_point_id() -> None:
    """When pickup_point_pinned=True, only the pinned pickup_point_id is accepted."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/orderForms/simulation"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "sku-1",
                            "requestIndex": 0,
                            "availability": "available",
                            "sellingPrice": 2490,
                            "priceDefinition": {"reason": None},
                        }
                    ],
                    "logisticsInfo": [
                        {
                            "itemIndex": 0,
                            "slas": [
                                {
                                    "id": "pampulha_near",
                                    "pickupPointId": "pampulha_near",
                                    "deliveryChannel": "pickup-in-point",
                                    "shippingEstimate": "0bd",
                                    "price": 0,
                                    "pickupStoreInfo": {
                                        "friendlyName": "Supernosso Pampulha",
                                        "address": {
                                            "geoCoordinates": [-43.9632, -19.8654],
                                        },
                                    },
                                }
                            ],
                        }
                    ],
                },
            )
        return httpx.Response(404)

    cand = CatalogCandidate(sku_id="sku-1", product_id="p1", title="Arroz 5kg")

    async def _run() -> PickupQuote:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter(
                "supernosso",
                "https://www.supernosso.com",
                client=client,
            )
            sess_pinned = StoreSessionConfig(
                store_slug="supernosso",
                base_url="https://www.supernosso.com",
                cep="31270110",
                pickup_point_id="distant_1",
                pickup_point_pinned=True,
                home_lat=-19.8634,
                home_lng=-43.9667,
            )
            return await adapter.quote_pickup(cand, sess_pinned)

    quote = asyncio.run(_run())
    assert quote.in_stock is False


def test_pampulha_sla_beats_distant_sla_with_cheaper_price_and_0bd_estimate() -> None:
    """<= 6.0 km Pampulha SLA with 1bd/higher SLA price must beat distant 0bd/0 SLA."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/orderForms/simulation"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "sku-1",
                            "requestIndex": 0,
                            "availability": "available",
                            "sellingPrice": 2490,
                            "priceDefinition": {"reason": None},
                        }
                    ],
                    "logisticsInfo": [
                        {
                            "itemIndex": 0,
                            "slas": [
                                {
                                    "id": "distant_0bd",
                                    "pickupPointId": "distant_0bd",
                                    "deliveryChannel": "pickup-in-point",
                                    "shippingEstimate": "0bd",
                                    "price": 0,
                                    "pickupStoreInfo": {
                                        "friendlyName": "Supernosso Belvedere",
                                        "address": {
                                            "street": "Av. Celso Porfírio Machado",
                                            "neighborhood": "Belvedere",
                                            "geoCoordinates": [-43.9400, -19.9500],
                                        },
                                    },
                                },
                                {
                                    "id": "pampulha_1bd",
                                    "pickupPointId": "pampulha_1bd",
                                    "deliveryChannel": "pickup-in-point",
                                    "shippingEstimate": "1bd",
                                    "price": 500,
                                    "pickupStoreInfo": {
                                        "friendlyName": "Supernosso Pampulha",
                                        "address": {
                                            "street": "Av. Presidente Antônio Carlos",
                                            "neighborhood": "Pampulha",
                                            "geoCoordinates": [-43.9632, -19.8654],
                                        },
                                    },
                                },
                            ],
                        }
                    ],
                },
            )
        return httpx.Response(404)

    cand = CatalogCandidate(sku_id="sku-1", product_id="p1", title="Arroz 5kg")

    async def _run() -> tuple[PickupQuote, list[PickupQuote]]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = VtexAdapter(
                "supernosso",
                "https://www.supernosso.com",
                client=client,
            )
            sess_single = StoreSessionConfig(
                store_slug="supernosso",
                base_url="https://www.supernosso.com",
                cep="31270110",
                pickup_point_id="distant_0bd",
                pickup_point_pinned=False,
                home_lat=-19.8634,
                home_lng=-43.9667,
            )
            q_single = await adapter.quote_pickup(cand, sess_single)

            sess_batch = StoreSessionConfig(
                store_slug="supernosso",
                base_url="https://www.supernosso.com",
                cep="31270110",
                pickup_point_id="distant_0bd",
                pickup_point_pinned=False,
                home_lat=-19.8634,
                home_lng=-43.9667,
            )
            q_batch = await adapter.quote_pickup_batch([cand], sess_batch)
            return q_single, q_batch

    q_single, q_batch = asyncio.run(_run())
    assert q_single.in_stock is True
    assert q_single.pickup_point_id == "pampulha_1bd"
    assert q_single.shipping_estimate == "1bd"
    assert q_batch[0].in_stock is True
    assert q_batch[0].pickup_point_id == "pampulha_1bd"
    assert q_batch[0].shipping_estimate == "1bd"
