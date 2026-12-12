"""Offline FastAPI TestClient tests for watchlist and store session endpoints."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.database import get_db, upsert_price_history
from backend.main import app


def test_health_endpoint_initializes_db_and_lists_stores(isolated_db_path: Path) -> None:
    """GET /api/health initializes the tmp_path SQLite DB and returns seeded stores."""
    with TestClient(app) as client:
        response = client.get("/api/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["db_path"] == str(isolated_db_path)
    assert isolated_db_path.exists()
    slugs = [store["slug"] for store in payload["stores"]]
    assert slugs == ["carrefour", "supernosso", "atacadao", "apoio"]


def test_watchlist_crud_with_sku_links_and_latest_price() -> None:
    """Watchlist GET/POST/DELETE persists products, SKU links, latest quotes, and 404s."""
    with TestClient(app) as client:
        assert client.get("/api/watchlist").json() == []

        create_payload = {
            "name": "Arroz Tipo 1 5kg",
            "target_query": "arroz 5kg",
            "unit_type": "kg",
            "sku_links": [
                {
                    "store_slug": "carrefour",
                    "sku_id": "20201",
                    "title": "Arroz Tipo 1 5kg Carrefour",
                    "seller_id": "1",
                    "public_url": "https://mercado.carrefour.com.br/arroz-5kg/p",
                    "measurement_unit": "kg",
                    "unit_multiplier": 5.0,
                },
                {
                    "store_slug": "supernosso",
                    "sku_id": "30301",
                    "title": "Arroz Tipo 1 5kg Supernosso",
                    "measurement_unit": "kg",
                    "unit_multiplier": 5.0,
                },
            ],
        }
        created_resp = client.post("/api/watchlist", json=create_payload)
        assert created_resp.status_code == 201
        created = created_resp.json()
        assert created["name"] == "Arroz Tipo 1 5kg"
        assert created["target_query"] == "arroz 5kg"
        assert len(created["sku_links"]) == 2
        assert created["sku_links"][0]["latest_price"] is None

        sku_link_id = created["sku_links"][0]["id"]
        with get_db() as conn:
            upsert_price_history(
                conn,
                sku_link_id=sku_link_id,
                scraped_date="2026-12-12",
                in_stock=True,
                price=24.90,
                list_price=29.90,
                unit_price=4.98,
                unit_type="kg",
            )

        listed = client.get("/api/watchlist").json()
        assert len(listed) == 1
        assert listed[0]["sku_links"][0]["latest_price"]["price"] == 24.90
        assert listed[0]["sku_links"][0]["latest_price"]["in_stock"] is True
        assert listed[0]["sku_links"][1]["latest_price"] is None

        product_id = created["id"]
        delete_resp = client.delete(f"/api/watchlist/{product_id}")
        assert delete_resp.status_code in (200, 204)
        assert client.get("/api/watchlist").json() == []

        missing_resp = client.delete(f"/api/watchlist/{product_id}")
        assert missing_resp.status_code == 404


def test_watchlist_create_validation_and_unknown_store() -> None:
    """POST /api/watchlist rejects invalid payloads (422) and unknown store_slug (404) atomically."""
    with TestClient(app) as client:
        invalid_resp = client.post("/api/watchlist", json={"name": "", "target_query": ""})
        assert invalid_resp.status_code == 422

        unknown_store_resp = client.post(
            "/api/watchlist",
            json={
                "name": "Feijao Carioca 1kg",
                "target_query": "feijao 1kg",
                "sku_links": [
                    {
                        "store_slug": "nonexistent_store",
                        "sku_id": "999",
                        "title": "Feijao",
                    }
                ],
            },
        )
        assert unknown_store_resp.status_code == 404
        assert client.get("/api/watchlist").json() == []


def test_store_sessions_get_and_put_persistence() -> None:
    """GET/PUT /api/stores/sessions persists Click & Collect config and rejects unknown stores."""
    with TestClient(app) as client:
        assert client.get("/api/stores/sessions").json() == []

        put_resp = client.put(
            "/api/stores/sessions/carrefour",
            json={
                "cep": "31270110",
                "pickup_point_id": "1_301",
                "pickup_branch_name": "HIPERMERCADO PAMPULHA",
                "seller_id": "1",
                "sales_channel": "2",
                "region_id": "U1cjdGVzdA==",
                "cookies": {"vtex_session": "abc"},
                "user_agent": "Mozilla/5.0",
            },
        )
        assert put_resp.status_code == 200
        session = put_resp.json()
        assert session["store_slug"] == "carrefour"
        assert session["cep"] == "31270110"
        assert session["pickup_point_id"] == "1_301"
        assert session["pickup_branch_name"] == "HIPERMERCADO PAMPULHA"
        assert session["sales_channel"] == "2"
        assert session["cookies"] == {"vtex_session": "abc"}
        assert session["user_agent"] == "Mozilla/5.0"

        sessions = client.get("/api/stores/sessions").json()
        assert len(sessions) == 1
        assert sessions[0]["pickup_branch_name"] == "HIPERMERCADO PAMPULHA"

        update_resp = client.put(
            "/api/stores/sessions/carrefour",
            json={
                "cep": "30140071",
                "pickup_point_id": "1_302",
                "pickup_branch_name": "BAIRRO FUNCIONARIOS",
                "sales_channel": "1",
            },
        )
        assert update_resp.status_code == 200
        assert update_resp.json()["cep"] == "30140071"
        assert len(client.get("/api/stores/sessions").json()) == 1

        unknown_resp = client.put(
            "/api/stores/sessions/unknown",
            json={"cep": "31270110"},
        )
        assert unknown_resp.status_code == 404

        invalid_cep_resp = client.put(
            "/api/stores/sessions/carrefour",
            json={"cep": "123"},
        )
        assert invalid_cep_resp.status_code == 422


def test_put_store_session_cep_only_preserves_sales_channel_and_triggers_resolve() -> None:
    """PUT with only {cep} preserves Carrefour sales_channel='2', clears stale pickup fields, and triggers resolve on search."""
    from backend.main import get_adapter_factory
    from backend.scrapers.base import CatalogCandidate, PickupQuote, StoreSessionConfig

    resolve_calls: list[tuple[str, str]] = []

    class TrackingAdapter:
        def __init__(self, slug: str, base_url: str) -> None:
            self.slug = slug
            self.base_url = base_url

        async def resolve_pickup_session(
            self, cep: str, pickup_point_id: str | None = None
        ) -> StoreSessionConfig:
            resolve_calls.append((self.slug, cep))
            return StoreSessionConfig(
                store_slug=self.slug,
                base_url=self.base_url,
                cep=cep,
                pickup_point_id=f"{self.slug}-resolved-{cep}",
                pickup_branch_name=f"{self.slug.title()} {cep}",
                pickup_point_pinned=False,
                sales_channel="2" if self.slug == "carrefour" else "1",
                region_id=f"reg-{cep}",
            )

        async def search_catalog(
            self, query: str, session: StoreSessionConfig, limit: int = 10
        ) -> list[CatalogCandidate]:
            return [
                CatalogCandidate(
                    sku_id=f"{self.slug}-sku-1",
                    product_id=f"{self.slug}-p1",
                    title="Arroz Camil 5kg",
                )
            ]

        async def quote_pickup(
            self, candidate: CatalogCandidate, session: StoreSessionConfig
        ) -> PickupQuote:
            return PickupQuote(
                store_slug=self.slug,
                sku_id=candidate.sku_id,
                seller_id=session.seller_id,
                pickup_point_id=session.pickup_point_id,
                pickup_branch_name=session.pickup_branch_name,
                in_stock=True,
                shipping_estimate="2h",
                in_store_now=True,
                price=25.0,
                unit_price=5.0,
                unit_type="kg",
                scraped_date="2026-12-12",
            )

    app.dependency_overrides[get_adapter_factory] = lambda: (
        lambda slug, base_url: TrackingAdapter(slug, base_url)
    )
    try:
        with TestClient(app) as client:
            # 1. Fresh PUT with only {cep} on carrefour defaults sales_channel to '2'
            first_resp = client.put(
                "/api/stores/sessions/carrefour",
                json={"cep": "31270110"},
            )
            assert first_resp.status_code == 200
            assert first_resp.json()["sales_channel"] == "2"
            assert first_resp.json()["pickup_point_id"] is None

            # 2. Pin full branch details, then update only {cep}
            pinned_resp = client.put(
                "/api/stores/sessions/carrefour",
                json={
                    "cep": "31270110",
                    "pickup_point_id": "1_301",
                    "pickup_branch_name": "HIPERMERCADO PAMPULHA",
                    "sales_channel": "2",
                    "region_id": "reg-old",
                },
            )
            assert pinned_resp.status_code == 200
            assert pinned_resp.json()["pickup_point_id"] == "1_301"

            cep_only_resp = client.put(
                "/api/stores/sessions/carrefour",
                json={"cep": "30130010"},
            )
            assert cep_only_resp.status_code == 200
            updated = cep_only_resp.json()
            assert updated["cep"] == "30130010"
            assert updated["sales_channel"] == "2"
            assert updated["pickup_point_id"] is None
            assert updated["pickup_branch_name"] is None
            assert updated["region_id"] is None

            # 3. GET /api/search with matching CEP but missing pickup_point_id triggers resolve_pickup_session
            search_resp = client.get("/api/search?q=arroz&cep=30130010&stores=carrefour")
            assert search_resp.status_code == 200
            assert ("carrefour", "30130010") in resolve_calls
            results = search_resp.json()["results"]
            assert len(results) == 1
            assert results[0]["pickup_point_id"] == "carrefour-resolved-30130010"

            # Verify resolved session was persisted
            sessions = client.get("/api/stores/sessions").json()
            assert sessions[0]["pickup_point_id"] == "carrefour-resolved-30130010"
            assert sessions[0]["sales_channel"] == "2"
    finally:
        app.dependency_overrides.clear()


def test_put_store_session_clears_stale_branch_and_region_on_cep_change_or_pickup_reset() -> None:
    """PUT clears pickup_branch_name and region_id on CEP change (unless supplied) or explicit pickup_point_id=None."""
    with TestClient(app) as client:
        seed_resp = client.put(
            "/api/stores/sessions/carrefour",
            json={
                "cep": "31270110",
                "pickup_point_id": "1_301",
                "pickup_branch_name": "HIPERMERCADO PAMPULHA",
                "sales_channel": "2",
                "region_id": "reg-old",
            },
        )
        assert seed_resp.status_code == 200

        # 1. CEP changes with explicit pickup_point_id -> stale branch & region cleared
        cep_with_pickup = client.put(
            "/api/stores/sessions/carrefour",
            json={
                "cep": "30130010",
                "pickup_point_id": "1_999",
            },
        )
        assert cep_with_pickup.status_code == 200
        data = cep_with_pickup.json()
        assert data["pickup_point_id"] == "1_999"
        assert data["pickup_branch_name"] is None
        assert data["region_id"] is None

        # 2. CEP changes with explicit branch/region -> supplied values preserved
        cep_with_explicit = client.put(
            "/api/stores/sessions/carrefour",
            json={
                "cep": "30140071",
                "pickup_point_id": "1_302",
                "pickup_branch_name": "BAIRRO FUNCIONARIOS",
                "region_id": "reg-new",
            },
        )
        assert cep_with_explicit.status_code == 200
        explicit_data = cep_with_explicit.json()
        assert explicit_data["pickup_branch_name"] == "BAIRRO FUNCIONARIOS"
        assert explicit_data["region_id"] == "reg-new"

        # 3. Same CEP with pickup_point_id explicitly reset to None -> branch & region cleared
        reset_resp = client.put(
            "/api/stores/sessions/carrefour",
            json={
                "cep": "30140071",
                "pickup_point_id": None,
            },
        )
        assert reset_resp.status_code == 200
        reset_data = reset_resp.json()
        assert reset_data["pickup_point_id"] is None
        assert reset_data["pickup_branch_name"] is None
        assert reset_data["region_id"] is None


def test_search_and_watchlist_pin_endpoints() -> None:
    """S1C-1: GET /api/search and POST /api/watchlist/pin work offline via Depends seam."""
    from backend.main import get_adapter_factory
    from backend.scrapers.base import (
        CatalogCandidate,
        PickupQuote,
        StoreAdapterError,
        StoreSessionConfig,
    )

    class FakeAdapter:
        def __init__(self, slug: str, base_url: str) -> None:
            self.slug = slug
            self.base_url = base_url

        async def resolve_pickup_session(
            self, cep: str, pickup_point_id: str | None = None
        ) -> StoreSessionConfig:
            return StoreSessionConfig(
                store_slug=self.slug,
                base_url=self.base_url,
                cep=cep,
                pickup_point_id=f"{self.slug}-pp-1",
                pickup_branch_name=f"{self.slug.title()} Pampulha",
                pickup_point_pinned=False,
                sales_channel="2" if self.slug == "carrefour" else "1",
            )

        async def search_catalog(
            self, query: str, session: StoreSessionConfig, limit: int = 10
        ) -> list[CatalogCandidate]:
            if self.slug == "supernosso" and "fail" in query:
                raise StoreAdapterError("supernosso timeout")
            return [
                CatalogCandidate(
                    sku_id=f"{self.slug}-sku-shelf",
                    product_id=f"{self.slug}-p1",
                    title="Arroz Camil 5kg",
                    brand="Camil",
                    measurement_unit="kg",
                    unit_multiplier=5.0,
                    public_url=f"https://{self.slug}.example/arroz-5kg/p",
                ),
                CatalogCandidate(
                    sku_id=f"{self.slug}-sku-transfer",
                    product_id=f"{self.slug}-p2",
                    title="Arroz Tio Joao 5kg",
                    brand="Tio Joao",
                    measurement_unit="kg",
                    unit_multiplier=5.0,
                    public_url=f"https://{self.slug}.example/arroz-tj-5kg/p",
                ),
            ][:limit]

        async def quote_pickup(
            self, candidate: CatalogCandidate, session: StoreSessionConfig, quantity: int = 1
        ) -> PickupQuote:
            if candidate.sku_id.endswith("shelf"):
                price = 22.50 if self.slug == "carrefour" else 24.00
                return PickupQuote(
                    store_slug=self.slug,
                    sku_id=candidate.sku_id,
                    seller_id="1",
                    pickup_point_id=session.pickup_point_id,
                    pickup_branch_name=session.pickup_branch_name,
                    in_stock=True,
                    shipping_estimate="2h",
                    in_store_now=True,
                    price=price,
                    unit_price=round(price / 5.0, 2),
                    unit_type="kg",
                    public_url=candidate.public_url,
                    scraped_date="2026-12-12",
                )
            return PickupQuote(
                store_slug=self.slug,
                sku_id=candidate.sku_id,
                seller_id="1",
                pickup_point_id=session.pickup_point_id,
                pickup_branch_name=session.pickup_branch_name,
                in_stock=True,
                shipping_estimate="2bd",
                in_store_now=False,
                price=19.90,
                unit_price=3.98,
                unit_type="kg",
                public_url=candidate.public_url,
                scraped_date="2026-12-12",
            )

    app.dependency_overrides[get_adapter_factory] = lambda: FakeAdapter
    try:
        with TestClient(app) as client:
            assert client.get("/api/search", params={"q": "   "}).status_code == 422
            assert client.get("/api/search", params={"q": "arroz", "cep": "123"}).status_code == 422
            assert (
                client.get("/api/search", params={"q": "arroz", "stores": "unknown"}).status_code
                == 404
            )

            resp = client.get("/api/search", params={"q": "arroz 5kg", "cep": "31270-110"})
            assert resp.status_code == 200
            data = resp.json()
            assert data["cep"] == "31270110"
            assert data["total"] == 8
            assert data["store_errors"] == []
            # in_store_now=True sorted before in_store_now=False
            assert data["results"][0]["in_store_now"] is True
            assert data["results"][0]["unit_price"] == 3.98 or data["results"][0]["shipping_estimate"] == "2h"
            assert all(r["in_store_now"] for r in data["results"][:4])
            assert not any(r["in_store_now"] for r in data["results"][4:])

            # in_store_only=true filters out 2bd transfer SKUs
            in_store_resp = client.get(
                "/api/search",
                params={"q": "arroz 5kg", "cep": "31270110", "in_store_only": "true"},
            )
            assert in_store_resp.status_code == 200
            in_store_data = in_store_resp.json()
            assert in_store_data["total"] == 4
            assert all(r["in_store_now"] is True for r in in_store_data["results"])

            # Partial store error still returns healthy store results
            partial_resp = client.get("/api/search", params={"q": "arroz fail", "cep": "31270110"})
            assert partial_resp.status_code == 200
            partial_data = partial_resp.json()
            assert partial_data["total"] == 6
            assert len(partial_data["store_errors"]) == 1
            assert partial_data["store_errors"][0]["store_slug"] == "supernosso"

            # Pin new product with immediate snapshot
            pin1 = client.post(
                "/api/watchlist/pin",
                json={
                    "name": "Arroz Camil 5kg",
                    "target_query": "arroz 5kg",
                    "unit_type": "kg",
                    "sku": {
                        "store_slug": "carrefour",
                        "sku_id": "carrefour-sku-shelf",
                        "title": "Arroz Camil 5kg",
                        "public_url": "https://carrefour.example/arroz-5kg/p",
                        "measurement_unit": "kg",
                        "unit_multiplier": 5.0,
                        "in_stock": True,
                        "price": 22.50,
                        "unit_price": 4.50,
                        "unit_type": "kg",
                        "shipping_estimate": "2h",
                        "in_store_now": True,
                        "scraped_date": "2026-12-12",
                    },
                },
            )
            assert pin1.status_code == 201
            p1 = pin1.json()
            assert len(p1["sku_links"]) == 1
            assert p1["sku_links"][0]["latest_price"]["price"] == 22.50
            assert p1["sku_links"][0]["latest_price"]["in_store_now"] is True

            # Repeat pin of same (store_slug, sku_id) with product_id=None reuses existing product
            pin_dup = client.post(
                "/api/watchlist/pin",
                json={
                    "sku": {
                        "store_slug": "carrefour",
                        "sku_id": "carrefour-sku-shelf",
                        "title": "Arroz Camil 5kg",
                        "in_stock": True,
                        "price": 21.00,
                        "unit_price": 4.20,
                        "unit_type": "kg",
                        "shipping_estimate": "2h",
                        "in_store_now": True,
                        "scraped_date": "2026-12-12",
                    }
                },
            )
            assert pin_dup.status_code == 201
            assert pin_dup.json()["id"] == p1["id"]
            assert len(client.get("/api/watchlist").json()) == 1

            # Attach second store SKU to existing product_id
            pin2 = client.post(
                "/api/watchlist/pin",
                json={
                    "product_id": p1["id"],
                    "sku": {
                        "store_slug": "supernosso",
                        "sku_id": "supernosso-sku-shelf",
                        "title": "Arroz Camil 5kg",
                        "in_stock": True,
                        "price": 24.00,
                        "unit_price": 4.80,
                        "unit_type": "kg",
                        "shipping_estimate": "2h",
                        "in_store_now": True,
                        "scraped_date": "2026-12-12",
                    },
                },
            )
            assert pin2.status_code == 201
            assert len(pin2.json()["sku_links"]) == 2

            # 404s for missing product_id or unknown store_slug
            assert (
                client.post(
                    "/api/watchlist/pin",
                    json={
                        "product_id": 99999,
                        "sku": {"store_slug": "carrefour", "sku_id": "x", "title": "X"},
                    },
                ).status_code
                == 404
            )
            assert (
                client.post(
                    "/api/watchlist/pin",
                    json={
                        "sku": {"store_slug": "unknown", "sku_id": "x", "title": "X"},
                    },
                ).status_code
                == 404
            )
    finally:
        app.dependency_overrides.clear()


def test_watchlist_compare_and_product_history_endpoints() -> None:
    """S1C-2: GET /api/watchlist/compare and GET /api/products/{id}/history."""
    from datetime import date, timedelta

    from backend.database import local_today

    today = date.fromisoformat(local_today())
    d1 = (today - timedelta(days=5)).isoformat()
    d2 = (today - timedelta(days=2)).isoformat()
    d3 = today.isoformat()

    with TestClient(app) as client:
        client.put(
            "/api/stores/sessions/carrefour",
            json={"cep": "31270110", "pickup_point_id": "pp-c", "pickup_branch_name": "Carrefour Pampulha"},
        )
        client.put(
            "/api/stores/sessions/supernosso",
            json={"cep": "31270110", "pickup_point_id": "pp-s", "pickup_branch_name": "Supernosso Pampulha"},
        )
        created = client.post(
            "/api/watchlist",
            json={
                "name": "Arroz 5kg",
                "target_query": "arroz 5kg",
                "unit_type": "kg",
                "sku_links": [
                    {
                        "store_slug": "carrefour",
                        "sku_id": "c-1",
                        "title": "Arroz Camil 5kg",
                        "measurement_unit": "kg",
                        "unit_multiplier": 5.0,
                    },
                    {
                        "store_slug": "supernosso",
                        "sku_id": "s-1",
                        "title": "Arroz Camil 5kg",
                        "measurement_unit": "kg",
                        "unit_multiplier": 5.0,
                    },
                ],
            },
        ).json()
        pid = created["id"]
        c_link = created["sku_links"][0]["id"]
        s_link = created["sku_links"][1]["id"]

        with get_db() as conn:
            upsert_price_history(
                conn, sku_link_id=c_link, scraped_date=d1, in_stock=True, price=25.0, unit_price=5.0, unit_type="kg"
            )
            upsert_price_history(
                conn, sku_link_id=c_link, scraped_date=d2, in_stock=False, price=None
            )
            upsert_price_history(
                conn,
                sku_link_id=c_link,
                scraped_date=d3,
                in_stock=True,
                price=22.0,
                unit_price=4.40,
                unit_type="kg",
                shipping_estimate="2h",
                in_store_now=True,
            )
            upsert_price_history(
                conn,
                sku_link_id=s_link,
                scraped_date=d1,
                in_stock=True,
                price=21.0,
                unit_price=4.20,
                unit_type="kg",
            )
            upsert_price_history(
                conn,
                sku_link_id=s_link,
                scraped_date=d3,
                in_stock=True,
                price=24.0,
                unit_price=4.80,
                unit_type="kg",
                shipping_estimate="2bd",
                in_store_now=False,
            )

        comp_resp = client.get("/api/watchlist/compare", params={"days": 30})
        assert comp_resp.status_code == 200
        comp = comp_resp.json()
        assert comp["window_days"] == 30
        assert len(comp["products"]) == 1
        prod = comp["products"][0]
        assert prod["best_store_slug"] == "carrefour"
        assert prod["best_price"] == 22.0
        assert prod["product_is_30d_low"] is False  # supernosso had 21.0 on d1

        offers_by_slug = {o["store_slug"]: o for o in prod["offers"]}
        assert offers_by_slug["carrefour"]["is_cheapest_offer"] is True
        assert offers_by_slug["carrefour"]["is_30d_low"] is True
        assert offers_by_slug["carrefour"]["in_store_now"] is True
        assert offers_by_slug["carrefour"]["pickup_branch_name"] == "Carrefour Pampulha"
        assert offers_by_slug["supernosso"]["is_cheapest_offer"] is False
        assert offers_by_slug["supernosso"]["is_30d_low"] is False
        assert offers_by_slug["supernosso"]["min_30d_price"] == 21.0

        hist_resp = client.get(f"/api/products/{pid}/history", params={"days": 30})
        assert hist_resp.status_code == 200
        hist = hist_resp.json()
        assert hist["dates"] == [d1, d2, d3]
        assert len(hist["series"]) == 2
        c_series = next(s for s in hist["series"] if s["store_slug"] == "carrefour")
        assert [p["price"] for p in c_series["points"]] == [25.0, None, 22.0]

        assert client.get("/api/products/99999/history").status_code == 404


def test_cart_simulate_endpoint() -> None:
    """S1C-3: POST /api/cart/simulate computes single-store vs split-cart, wholesale, and in-store-only."""
    with TestClient(app) as client:
        client.put(
            "/api/stores/sessions/carrefour",
            json={"cep": "31270110", "pickup_point_id": "pp-c", "pickup_branch_name": "Carrefour Pampulha"},
        )
        client.put(
            "/api/stores/sessions/supernosso",
            json={"cep": "31270110", "pickup_point_id": "pp-s", "pickup_branch_name": "Supernosso Pampulha"},
        )

        # Product 1: Arroz 5kg — cheaper at Carrefour (in-store 20.00 vs Supernosso 25.00),
        # with wholesale tier at qty >= 3 (18.00 at Carrefour)
        p1 = client.post(
            "/api/watchlist",
            json={
                "name": "Arroz 5kg",
                "target_query": "arroz 5kg",
                "sku_links": [
                    {"store_slug": "carrefour", "sku_id": "c-arroz", "title": "Arroz 5kg"},
                    {"store_slug": "supernosso", "sku_id": "s-arroz", "title": "Arroz 5kg"},
                ],
            },
        ).json()
        # Product 2: Cafe 500g — cheaper at Supernosso (12.00, 2bd) vs Carrefour (18.00, 2h)
        p2 = client.post(
            "/api/watchlist",
            json={
                "name": "Cafe 500g",
                "target_query": "cafe 500g",
                "sku_links": [
                    {"store_slug": "carrefour", "sku_id": "c-cafe", "title": "Cafe 500g"},
                    {"store_slug": "supernosso", "sku_id": "s-cafe", "title": "Cafe 500g"},
                ],
            },
        ).json()
        # Product 3: Azeite 500ml — only in stock at Supernosso (30.00, 2h)
        p3 = client.post(
            "/api/watchlist",
            json={
                "name": "Azeite 500ml",
                "target_query": "azeite 500ml",
                "sku_links": [
                    {"store_slug": "supernosso", "sku_id": "s-azeite", "title": "Azeite 500ml"},
                ],
            },
        ).json()

        with get_db() as conn:
            upsert_price_history(
                conn,
                sku_link_id=p1["sku_links"][0]["id"],
                scraped_date="2026-12-12",
                in_stock=True,
                price=20.0,
                wholesale_price=18.0,
                wholesale_min_qty=3,
                shipping_estimate="2h",
                in_store_now=True,
            )
            upsert_price_history(
                conn,
                sku_link_id=p1["sku_links"][1]["id"],
                scraped_date="2026-12-12",
                in_stock=True,
                price=25.0,
                shipping_estimate="2h",
                in_store_now=True,
            )
            upsert_price_history(
                conn,
                sku_link_id=p2["sku_links"][0]["id"],
                scraped_date="2026-12-12",
                in_stock=True,
                price=18.0,
                shipping_estimate="2h",
                in_store_now=True,
            )
            upsert_price_history(
                conn,
                sku_link_id=p2["sku_links"][1]["id"],
                scraped_date="2026-12-12",
                in_stock=True,
                price=12.0,
                shipping_estimate="2bd",
                in_store_now=False,
            )
            upsert_price_history(
                conn,
                sku_link_id=p3["sku_links"][0]["id"],
                scraped_date="2026-12-12",
                in_stock=True,
                price=30.0,
                shipping_estimate="2h",
                in_store_now=True,
            )

        # 1. Split cart across p1 (qty 2+1=3 coalesced -> wholesale 18.00 at Carrefour = 54.00)
        #    and p2 (qty 1 -> 12.00 at Supernosso)
        resp = client.post(
            "/api/cart/simulate",
            json={
                "items": [
                    {"product_id": p1["id"], "quantity": 2},
                    {"product_id": p1["id"], "quantity": 1},
                    {"product_id": p2["id"], "quantity": 1},
                ],
                "in_store_only": False,
                "use_wholesale": True,
            },
        )
        assert resp.status_code == 200
        sim = resp.json()
        # Carrefour single-store: 3*18 + 18 = 72.0; Supernosso single-store: 3*25 + 12 = 87.0
        assert sim["best_single_store"]["store_slug"] == "carrefour"
        assert sim["best_single_store"]["total_price"] == 72.0
        # Optimal split: Carrefour 54.0 + Supernosso 12.0 = 66.0
        assert sim["optimal_split"]["total_price"] == 66.0
        assert sim["optimal_split"]["store_count"] == 2
        assert sim["savings_vs_best_single"] == 6.0
        assert sim["recommend_split"] is True
        assert sim["full_cart_only_via_split"] is False

        # 2. in_store_only=True excludes Supernosso's 2bd Cafe, so Carrefour wins Cafe too
        resp_shelf = client.post(
            "/api/cart/simulate",
            json={
                "items": [
                    {"product_id": p1["id"], "quantity": 1},
                    {"product_id": p2["id"], "quantity": 1},
                ],
                "in_store_only": True,
                "use_wholesale": False,
            },
        )
        assert resp_shelf.status_code == 200
        shelf_sim = resp_shelf.json()
        assert shelf_sim["optimal_split"]["total_price"] == 38.0
        assert shelf_sim["optimal_split"]["store_count"] == 1
        assert shelf_sim["recommend_split"] is False
        sn_opt = next(o for o in shelf_sim["single_store_options"] if o["store_slug"] == "supernosso")
        assert sn_opt["missing_items"][0]["reason"] == "not_in_store_now"

        # 3. Partial single-store coverage (p1 + p3): Carrefour lacks p3, Supernosso has both
        #    Now make p3 out of stock at Supernosso? No, make p1 Carrefour-only? Better:
        #    Test p1 (Carrefour 20, Supernosso 25) + p3 (Supernosso 30, Carrefour not_linked)
        #    Wait: Supernosso covers both (55.0). To test full_cart_only_via_split=True,
        #    create p4 only at Carrefour and simulate [p3, p4].
        p4 = client.post(
            "/api/watchlist",
            json={
                "name": "Farinha 1kg",
                "target_query": "farinha 1kg",
                "sku_links": [{"store_slug": "carrefour", "sku_id": "c-farinha", "title": "Farinha 1kg"}],
            },
        ).json()
        with get_db() as conn:
            upsert_price_history(
                conn,
                sku_link_id=p4["sku_links"][0]["id"],
                scraped_date="2026-12-12",
                in_stock=True,
                price=8.0,
                shipping_estimate="2h",
                in_store_now=True,
            )

        split_only = client.post(
            "/api/cart/simulate",
            json={"items": [{"product_id": p3["id"], "quantity": 1}, {"product_id": p4["id"], "quantity": 1}]},
        )
        assert split_only.status_code == 200
        so_data = split_only.json()
        assert so_data["full_cart_only_via_split"] is True
        assert so_data["recommend_split"] is True
        assert so_data["optimal_split"]["covered_count"] == 2
        assert so_data["best_single_store"]["available_count"] == 1
        assert so_data["savings_vs_best_single"] == 0.0

        # 4. Unknown product_id -> 404
        assert (
            client.post("/api/cart/simulate", json={"items": [{"product_id": 99999, "quantity": 1}]}).status_code
            == 404
        )


def test_four_store_sessions_search_and_wholesale_split_cart() -> None:
    """S2-1: 4-store sessions, wholesale search propagation, compare, and split-cart metadata."""
    from backend.database import local_today
    from backend.main import get_adapter_factory
    from backend.scrapers.base import (
        CatalogCandidate,
        PickupQuote,
        StoreSessionConfig,
    )

    class FourStoreAdapter:
        def __init__(self, slug: str, base_url: str) -> None:
            self.slug = slug
            self.base_url = base_url

        async def resolve_pickup_session(
            self, cep: str, pickup_point_id: str | None = None
        ) -> StoreSessionConfig:
            default_channels = {"carrefour": "2", "apoio": "5"}
            return StoreSessionConfig(
                store_slug=self.slug,
                base_url=self.base_url,
                cep=cep,
                pickup_point_id=f"{self.slug}-pp",
                pickup_branch_name=f"{self.slug.title()} BH",
                pickup_point_pinned=False,
                sales_channel=default_channels.get(self.slug, "1"),
            )

        async def search_catalog(
            self, query: str, session: StoreSessionConfig, limit: int = 10
        ) -> list[CatalogCandidate]:
            return [
                CatalogCandidate(
                    sku_id=f"{self.slug}-sku-1",
                    product_id=f"{self.slug}-p1",
                    title=f"{query.title()} {self.slug}",
                    measurement_unit="kg",
                    unit_multiplier=5.0,
                    public_url=f"{self.base_url}/{query.replace(' ', '-')}/p",
                )
            ][:limit]

        async def quote_pickup(
            self, candidate: CatalogCandidate, session: StoreSessionConfig, quantity: int = 1
        ) -> PickupQuote:
            table = {
                "carrefour": (25.00, None, None),
                "supernosso": (26.00, None, None),
                "atacadao": (24.90, 23.90, 6),
                "apoio": (25.50, 22.90, 3),
            }
            price, ws_price, ws_min = table[self.slug]
            return PickupQuote(
                store_slug=self.slug,
                sku_id=candidate.sku_id,
                seller_id="1",
                pickup_point_id=session.pickup_point_id,
                pickup_branch_name=session.pickup_branch_name,
                in_stock=True,
                shipping_estimate="2h",
                in_store_now=True,
                price=price,
                unit_price=round(price / 5.0, 2),
                unit_type="kg",
                wholesale_price=ws_price,
                wholesale_min_qty=ws_min,
                public_url=candidate.public_url,
                scraped_date="2026-12-12",
            )

    app.dependency_overrides[get_adapter_factory] = lambda: (
        lambda slug, base_url: FourStoreAdapter(slug, base_url)
    )
    try:
        with TestClient(app) as client:
            apoio_sess = client.put(
                "/api/stores/sessions/apoio",
                json={"cep": "31270110"},
            )
            assert apoio_sess.status_code == 200
            assert apoio_sess.json()["sales_channel"] == "5"

            search_all = client.get("/api/search", params={"q": "arroz 5kg"})
            assert search_all.status_code == 200
            all_items = search_all.json()["results"]
            assert {item["store_slug"] for item in all_items} == {
                "carrefour",
                "supernosso",
                "atacadao",
                "apoio",
            }

            search_filtered = client.get(
                "/api/search", params={"q": "arroz 5kg", "stores": "atacadao,apoio"}
            )
            assert search_filtered.status_code == 200
            filtered_by_store = {
                item["store_slug"]: item for item in search_filtered.json()["results"]
            }
            assert set(filtered_by_store) == {"atacadao", "apoio"}
            assert filtered_by_store["atacadao"]["wholesale_price"] == 23.90
            assert filtered_by_store["atacadao"]["wholesale_min_qty"] == 6
            assert filtered_by_store["apoio"]["wholesale_price"] == 22.90
            assert filtered_by_store["apoio"]["wholesale_min_qty"] == 3

            arroz_id: int | None = None
            for item in all_items:
                pin_payload: dict[str, object] = {
                    "sku": {
                        "store_slug": item["store_slug"],
                        "sku_id": item["sku_id"],
                        "title": item["title"],
                        "price": item["price"],
                        "unit_price": item["unit_price"],
                        "unit_type": item["unit_type"],
                        "wholesale_price": item["wholesale_price"],
                        "wholesale_min_qty": item["wholesale_min_qty"],
                        "in_stock": True,
                        "shipping_estimate": "2h",
                        "in_store_now": True,
                    }
                }
                if arroz_id is None:
                    pin_payload["name"] = "Arroz 5kg"
                    pin_payload["target_query"] = "arroz 5kg"
                    pin_payload["unit_type"] = "kg"
                else:
                    pin_payload["product_id"] = arroz_id
                pin_resp = client.post("/api/watchlist/pin", json=pin_payload)
                assert pin_resp.status_code == 201
                arroz_id = pin_resp.json()["id"]
            assert arroz_id is not None

            leite_resp = client.post(
                "/api/watchlist",
                json={
                    "name": "Leite 1L",
                    "target_query": "leite 1l",
                    "unit_type": "L",
                    "sku_links": [
                        {"store_slug": "carrefour", "sku_id": "c-leite", "title": "Leite 1L"},
                        {"store_slug": "supernosso", "sku_id": "s-leite", "title": "Leite 1L"},
                        {"store_slug": "atacadao", "sku_id": "at-leite", "title": "Leite 1L"},
                        {"store_slug": "apoio", "sku_id": "ap-leite", "title": "Leite 1L"},
                    ],
                },
            )
            assert leite_resp.status_code == 201
            leite_id = leite_resp.json()["id"]
            leite_links = {
                link["store_slug"]: link["id"] for link in leite_resp.json()["sku_links"]
            }

            with get_db() as conn:
                today = local_today()
                for slug, price in (
                    ("carrefour", 4.00),
                    ("supernosso", 4.50),
                    ("atacadao", 4.80),
                    ("apoio", 4.90),
                ):
                    upsert_price_history(
                        conn,
                        sku_link_id=leite_links[slug],
                        scraped_date=today,
                        in_stock=True,
                        price=price,
                        unit_price=price,
                        unit_type="L",
                        shipping_estimate="2h",
                        in_store_now=True,
                    )

            compare = client.get("/api/watchlist/compare").json()
            assert [s["slug"] for s in compare["stores"]] == [
                "carrefour",
                "supernosso",
                "atacadao",
                "apoio",
            ]

            sim = client.post(
                "/api/cart/simulate",
                json={
                    "items": [
                        {"product_id": arroz_id, "quantity": 3},
                        {"product_id": leite_id, "quantity": 2},
                    ],
                    "use_wholesale": True,
                    "in_store_only": True,
                },
            )
            assert sim.status_code == 200
            sim_data = sim.json()
            assert len(sim_data["single_store_options"]) == 4
            groups = {g["store_slug"]: g for g in sim_data["optimal_split"]["store_groups"]}
            assert set(groups) == {"apoio", "carrefour"}
            arroz_line = groups["apoio"]["items"][0]
            assert arroz_line["wholesale_applied"] is True
            assert arroz_line["wholesale_price"] == 22.90
            assert arroz_line["wholesale_min_qty"] == 3
            assert arroz_line["unit_price_paid"] == 22.90
            assert arroz_line["line_subtotal"] == 68.70
    finally:
        app.dependency_overrides.clear()


def test_store_session_location_and_cart_simulate_propagation(isolated_db_path: Path) -> None:
    """Branch location metadata propagates through PUT/GET sessions, /api/search, and /api/cart/simulate."""
    from backend.database import local_today
    from backend.main import get_adapter_factory
    from backend.scrapers.base import CatalogCandidate, PickupQuote, StoreSessionConfig

    class LocationFakeAdapter:
        def __init__(self, slug: str, base_url: str) -> None:
            self.slug = slug
            self.base_url = base_url

        async def resolve_pickup_session(
            self, cep: str, pickup_point_id: str | None = None
        ) -> StoreSessionConfig:
            return StoreSessionConfig(
                store_slug=self.slug,
                base_url=self.base_url,
                cep=cep,
                pickup_point_id=f"{self.slug}-pp",
                pickup_branch_name=f"{self.slug.title()} Pampulha",
                branch_address=f"Av. Carlos Luz, 100 - {self.slug}",
                branch_neighborhood="Pampulha",
                latitude=-19.8654,
                longitude=-43.9632,
                maps_url="https://www.google.com/maps/search/?api=1&query=-19.8654,-43.9632",
            )

        async def search_catalog(
            self, query: str, session: StoreSessionConfig, limit: int = 10
        ) -> list[CatalogCandidate]:
            return [
                CatalogCandidate(
                    sku_id=f"{self.slug}-arroz",
                    product_id=f"{self.slug}-p1",
                    title="Arroz 5kg",
                    measurement_unit="kg",
                    unit_multiplier=5.0,
                )
            ]

        async def quote_pickup(
            self, candidate: CatalogCandidate, session: StoreSessionConfig, quantity: int = 1
        ) -> PickupQuote:
            price = 19.90 if self.slug == "carrefour" else 22.90
            return PickupQuote(
                store_slug=self.slug,
                sku_id=candidate.sku_id,
                seller_id="1",
                pickup_point_id=session.pickup_point_id,
                pickup_branch_name=session.pickup_branch_name,
                in_stock=True,
                shipping_estimate="2h",
                in_store_now=True,
                price=price,
                unit_price=round(price / 5.0, 2),
                unit_type="kg",
                scraped_date=local_today(),
            )

    app.dependency_overrides[get_adapter_factory] = lambda: LocationFakeAdapter
    try:
        with TestClient(app) as client:
            put_resp = client.put(
                "/api/stores/sessions/carrefour",
                json={
                    "cep": "31270110",
                    "pickup_point_id": "pp-crf",
                    "pickup_branch_name": "Carrefour Pampulha",
                    "branch_address": "Av. Presidente Carlos Luz, 4000",
                    "branch_neighborhood": "Pampulha",
                    "latitude": -19.8654,
                    "longitude": -43.9632,
                },
            )
            assert put_resp.status_code == 200
            put_data = put_resp.json()
            assert put_data["branch_address"] == "Av. Presidente Carlos Luz, 4000"
            assert put_data["branch_neighborhood"] == "Pampulha"
            assert put_data["latitude"] == -19.8654
            assert put_data["longitude"] == -43.9632
            assert (
                put_data["maps_url"]
                == "https://www.google.com/maps/search/?api=1&query=-19.8654,-43.9632"
            )

            # CEP change clears stale location fields
            cep_reset_resp = client.put(
                "/api/stores/sessions/carrefour",
                json={"cep": "30130151"},
            )
            assert cep_reset_resp.status_code == 200
            reset_data = cep_reset_resp.json()
            assert reset_data["branch_address"] is None
            assert reset_data["branch_neighborhood"] is None
            assert reset_data["latitude"] is None
            assert reset_data["longitude"] is None
            assert reset_data["maps_url"] is None

            # GET /api/search resolves and persists location metadata
            search_resp = client.get(
                "/api/search",
                params={"q": "arroz 5kg", "cep": "31270110", "stores": "carrefour,supernosso"},
            )
            assert search_resp.status_code == 200

            sessions_resp = client.get("/api/stores/sessions")
            assert sessions_resp.status_code == 200
            by_slug = {s["store_slug"]: s for s in sessions_resp.json()}
            assert by_slug["carrefour"]["branch_neighborhood"] == "Pampulha"
            assert (
                by_slug["supernosso"]["maps_url"]
                == "https://www.google.com/maps/search/?api=1&query=-19.8654,-43.9632"
            )

            # Pin and simulate cart -> store_groups & best_single_store include location metadata
            pin_resp = client.post(
                "/api/watchlist/pin",
                json={
                    "name": "Arroz 5kg",
                    "target_query": "arroz 5kg",
                    "unit_type": "kg",
                    "sku": {
                        "store_slug": "carrefour",
                        "sku_id": "carrefour-arroz",
                        "title": "Arroz 5kg",
                        "in_stock": True,
                        "price": 19.90,
                        "unit_price": 3.98,
                        "unit_type": "kg",
                        "shipping_estimate": "2h",
                        "in_store_now": True,
                    },
                },
            )
            assert pin_resp.status_code == 201
            prod_id = pin_resp.json()["id"]

            sim_resp = client.post(
                "/api/cart/simulate",
                json={"items": [{"product_id": prod_id, "quantity": 1}]},
            )
            assert sim_resp.status_code == 200
            sim_data = sim_resp.json()
            best_single = sim_data["best_single_store"]
            assert best_single["branch_neighborhood"] == "Pampulha"
            assert (
                best_single["maps_url"]
                == "https://www.google.com/maps/search/?api=1&query=-19.8654,-43.9632"
            )
            group = sim_data["optimal_split"]["store_groups"][0]
            assert group["branch_address"] == "Av. Carlos Luz, 100 - carrefour"
            assert group["branch_neighborhood"] == "Pampulha"
            assert (
                group["maps_url"]
                == "https://www.google.com/maps/search/?api=1&query=-19.8654,-43.9632"
            )
    finally:
        app.dependency_overrides.clear()


def test_lifespan_initializes_shared_http_pool_and_injects_vtex_adapter() -> None:
    import httpx
    from starlette.requests import Request

    from backend.main import app, get_adapter_factory
    from backend.scrapers.vtex import VtexAdapter

    with TestClient(app) as client:
        pool = getattr(app.state, "http_client", None)
        assert isinstance(pool, httpx.AsyncClient)
        assert pool._transport._pool._max_connections == 40  # type: ignore[attr-defined]
        assert pool._transport._pool._max_keepalive_connections == 20  # type: ignore[attr-defined]

        # Build a minimal ASGI Request attached to app to exercise get_adapter_factory(request)
        req = Request({"type": "http", "app": app, "headers": []})
        factory = get_adapter_factory(req)
        adapter = factory("carrefour", "https://carrefourbrfood.vtexcommercestable.com.br")
        assert isinstance(adapter, VtexAdapter)
        assert adapter._client is pool

        # Sanity check health endpoint works with lifespan active
        assert client.get("/api/health").status_code == 200

    assert getattr(app.state, "http_client", None) is None
    assert pool.is_closed


def test_search_cache_ttl_lru_refresh_and_session_invalidation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.main as main_mod
    from backend.main import app, get_adapter_factory
    from backend.scrapers.base import CatalogCandidate, PickupQuote, StoreSessionConfig

    calls: list[tuple[str, str]] = []

    class CountingAdapter:
        def __init__(self, store_slug: str, base_url: str) -> None:
            self.slug = store_slug
            self.base_url = base_url

        async def resolve_pickup_session(
            self, cep: str, pickup_point_id: str | None = None
        ) -> StoreSessionConfig:
            return StoreSessionConfig(
                store_slug=self.slug,
                base_url=self.base_url,
                cep=cep,
                pickup_point_id=f"pp-{self.slug}",
                pickup_branch_name=f"Branch {self.slug}",
            )

        async def search_catalog(
            self, query: str, session: StoreSessionConfig, limit: int = 10
        ) -> list[CatalogCandidate]:
            calls.append((self.slug, query))
            return [
                CatalogCandidate(
                    sku_id=f"{self.slug}-in",
                    product_id=f"p-{self.slug}-1",
                    title=f"{query} InStore 1kg",
                ),
                CatalogCandidate(
                    sku_id=f"{self.slug}-delay",
                    product_id=f"p-{self.slug}-2",
                    title=f"{query} Delayed 1kg",
                ),
            ][:limit]

        async def quote_pickup_batch(
            self,
            candidates: list[CatalogCandidate],
            session: StoreSessionConfig,
            quantity: int = 1,
        ) -> list[PickupQuote]:
            return [
                PickupQuote(
                    store_slug=self.slug,
                    sku_id=c.sku_id,
                    seller_id="1",
                    pickup_point_id=session.pickup_point_id,
                    pickup_branch_name=session.pickup_branch_name,
                    in_stock=True,
                    shipping_estimate="0bd" if c.sku_id.endswith("-in") else "2bd",
                    in_store_now=c.sku_id.endswith("-in"),
                    price=10.0 if c.sku_id.endswith("-in") else 8.0,
                    unit_price=10.0 if c.sku_id.endswith("-in") else 8.0,
                    unit_type="kg",
                    scraped_date="2026-12-12",
                )
                for c in candidates
            ]

    now = [1000.0]
    monkeypatch.setattr(main_mod.time, "monotonic", lambda: now[0])
    app.dependency_overrides[get_adapter_factory] = lambda: (
        lambda slug, url: CountingAdapter(slug, url)
    )
    try:
        with TestClient(app) as client:
            # 1. Initial query -> 2 store calls
            r1 = client.get(
                "/api/search",
                params={"q": "  Arroz  5kg ", "cep": "31270-110", "stores": "carrefour,supernosso"},
            )
            assert r1.status_code == 200
            assert r1.json()["store_errors"] == []
            assert len(calls) == 2
            assert r1.json()["total"] == 4

            # 2. Normalized query + CEP + reversed store order + in_store_only=true -> cache hit!
            r2 = client.get(
                "/api/search",
                params={
                    "q": "arroz 5kg",
                    "cep": "31270110",
                    "stores": "supernosso,carrefour",
                    "in_store_only": "true",
                },
            )
            assert r2.status_code == 200
            assert len(calls) == 2
            assert r2.json()["total"] == 2
            assert all(item["in_store_now"] for item in r2.json()["results"])

            # 3. refresh=true bypasses cache
            r3 = client.get(
                "/api/search",
                params={
                    "q": "arroz 5kg",
                    "cep": "31270110",
                    "stores": "carrefour,supernosso",
                    "refresh": "true",
                },
            )
            assert r3.status_code == 200
            assert len(calls) == 4

            # 4. TTL expiry past 300s
            now[0] += 301.0
            r4 = client.get(
                "/api/search",
                params={"q": "arroz 5kg", "cep": "31270110", "stores": "carrefour,supernosso"},
            )
            assert r4.status_code == 200
            assert len(calls) == 6

            # 5. PUT /api/stores/sessions/{slug} invalidates cache
            put_resp = client.put(
                "/api/stores/sessions/carrefour",
                json={"cep": "30130000", "pickup_point_id": "pp-new"},
            )
            assert put_resp.status_code == 200
            r5 = client.get(
                "/api/search",
                params={"q": "arroz 5kg", "cep": "31270110", "stores": "carrefour,supernosso"},
            )
            assert r5.status_code == 200
            assert len(calls) == 8

            # 6. LRU capacity (64 entries): fill 64 distinct keys, touch first, insert 65th -> evicts second
            calls.clear()
            for i in range(64):
                resp = client.get(
                    "/api/search",
                    params={"q": f"item-{i}", "cep": "31270110", "stores": "carrefour"},
                )
                assert resp.status_code == 200
            assert len(calls) == 64

            # Touch item-0 (moves to MRU; item-1 becomes LRU)
            assert (
                client.get(
                    "/api/search",
                    params={"q": "item-0", "cep": "31270110", "stores": "carrefour"},
                ).status_code
                == 200
            )
            assert len(calls) == 64

            # Insert item-64 -> evicts item-1
            assert (
                client.get(
                    "/api/search",
                    params={"q": "item-64", "cep": "31270110", "stores": "carrefour"},
                ).status_code
                == 200
            )
            assert len(calls) == 65
            assert len(app.state.search_cache) == 64

            # item-0 is still cached, item-1 was evicted
            assert (
                client.get(
                    "/api/search",
                    params={"q": "item-0", "cep": "31270110", "stores": "carrefour"},
                ).status_code
                == 200
            )
            assert len(calls) == 65
            assert (
                client.get(
                    "/api/search",
                    params={"q": "item-1", "cep": "31270110", "stores": "carrefour"},
                ).status_code
                == 200
            )
            assert len(calls) == 66
    finally:
        app.dependency_overrides.clear()
