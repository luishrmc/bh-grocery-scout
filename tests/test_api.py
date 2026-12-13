"""Offline FastAPI TestClient tests for watchlist and store session endpoints."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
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


def test_watchlist_aisle_categories_and_patch_endpoint() -> None:
    """S1C-5: All 8 canonical aisle categories round-trip across watchlist, pin, patch, compare, and history."""
    from backend.models import AISLE_CATEGORIES

    assert AISLE_CATEGORIES == (
        "Mercearia & Grãos",
        "Açougue & Peixaria",
        "Frios & Laticínios",
        "Hortifrúti",
        "Padaria & Matinais",
        "Bebidas",
        "Limpeza",
        "Higiene & Perfumaria",
    )

    with TestClient(app) as client:
        # 1. Invalid category and blank/whitespace name -> 422
        assert (
            client.post(
                "/api/watchlist",
                json={"name": "   ", "target_query": "arroz", "category": "Bebidas"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/watchlist",
                json={"name": "Arroz", "target_query": "   ", "category": "Bebidas"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/watchlist",
                json={"name": "Arroz", "target_query": "arroz", "category": "Eletrônicos"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/watchlist/pin",
                json={
                    "category": "Bazar",
                    "sku": {"store_slug": "carrefour", "sku_id": "x-1", "title": "Item"},
                },
            ).status_code
            == 422
        )

        # 2. Create with whitespace-padded fields + category, verify round-trip in compare & history
        created_resp = client.post(
            "/api/watchlist",
            json={
                "name": "  Picanha Bovina 1kg  ",
                "target_query": "  picanha 1kg  ",
                "unit_type": "kg",
                "category": "  Açougue & Peixaria  ",
                "sku_links": [
                    {"store_slug": "carrefour", "sku_id": "pic-1", "title": "Picanha Bovina 1kg"}
                ],
            },
        )
        assert created_resp.status_code == 201
        created = created_resp.json()
        pid = created["id"]
        assert created["name"] == "Picanha Bovina 1kg"
        assert created["target_query"] == "picanha 1kg"
        assert created["category"] == "Açougue & Peixaria"

        # 3. Round-trip every canonical aisle category through PATCH /api/watchlist/{product_id}
        for aisle in AISLE_CATEGORIES:
            patch_resp = client.patch(f"/api/watchlist/{pid}", json={"category": aisle})
            assert patch_resp.status_code == 200
            assert patch_resp.json()["category"] == aisle

        compare = client.get("/api/watchlist/compare").json()
        assert compare["products"][0]["category"] == AISLE_CATEGORIES[-1]
        history = client.get(f"/api/products/{pid}/history").json()
        assert history["category"] == AISLE_CATEGORIES[-1]

        # 4. Pin onto existing product does not overwrite assigned category
        pin_existing = client.post(
            "/api/watchlist/pin",
            json={
                "product_id": pid,
                "category": "Bebidas",
                "sku": {"store_slug": "supernosso", "sku_id": "pic-2", "title": "Picanha 1kg"},
            },
        )
        assert pin_existing.status_code == 201
        assert pin_existing.json()["category"] == AISLE_CATEGORIES[-1]

        # 5. Pin new product sets category, and pin onto legacy uncategorized product fills NULL category
        pin_new = client.post(
            "/api/watchlist/pin",
            json={
                "name": "Suco de Laranja 1L",
                "category": "Bebidas",
                "sku": {"store_slug": "carrefour", "sku_id": "suco-1", "title": "Suco 1L"},
            },
        )
        assert pin_new.status_code == 201
        assert pin_new.json()["category"] == "Bebidas"

        legacy_uncat = client.post(
            "/api/watchlist",
            json={"name": "Tomate Italiano", "target_query": "tomate", "category": ""},
        ).json()
        assert legacy_uncat["category"] is None

        fill_uncat = client.post(
            "/api/watchlist/pin",
            json={
                "product_id": legacy_uncat["id"],
                "category": "Hortifrúti",
                "sku": {"store_slug": "carrefour", "sku_id": "tom-1", "title": "Tomate 1kg"},
            },
        )
        assert fill_uncat.status_code == 201
        assert fill_uncat.json()["category"] == "Hortifrúti"

        # 6. PATCH validation (null name/target_query, blank name, unknown category) and 404
        assert client.patch(f"/api/watchlist/{pid}", json={"name": None}).status_code == 422
        assert client.patch(f"/api/watchlist/{pid}", json={"target_query": None}).status_code == 422
        assert client.patch(f"/api/watchlist/{pid}", json={"name": "   "}).status_code == 422
        assert client.patch(f"/api/watchlist/{pid}", json={"category": "Invalid"}).status_code == 422
        assert client.patch("/api/watchlist/99999", json={"category": "Bebidas"}).status_code == 404

        # 7. PATCH clearing category via "" and null
        cleared = client.patch(
            f"/api/watchlist/{pid}",
            json={"name": "  Sabão Líquido  ", "unit_type": "L", "category": ""},
        )
        assert cleared.status_code == 200
        assert cleared.json()["name"] == "Sabão Líquido"
        assert cleared.json()["unit_type"] == "L"
        assert cleared.json()["category"] is None

        re_set = client.patch(f"/api/watchlist/{pid}", json={"category": "Limpeza"})
        assert re_set.status_code == 200 and re_set.json()["category"] == "Limpeza"
        cleared_null = client.patch(f"/api/watchlist/{pid}", json={"category": None})
        assert cleared_null.status_code == 200
        assert cleared_null.json()["category"] is None


def test_grocery_list_crud_validation_and_on_delete_set_null() -> None:
    """S1C-5: GET/POST/PATCH/DELETE /api/grocery-list validation, 404s, ordering, and ON DELETE SET NULL."""
    with TestClient(app) as client:
        assert client.get("/api/grocery-list").json() == []

        # Create a categorized watchlist product and an uncategorized one
        p_bebida = client.post(
            "/api/watchlist",
            json={
                "name": "Água Mineral 1,5L",
                "target_query": "agua mineral 1.5l",
                "unit_type": "L",
                "category": "Bebidas",
            },
        ).json()
        p_uncat = client.post(
            "/api/watchlist",
            json={"name": "Pão de Forma", "target_query": "pao de forma"},
        ).json()

        # 1. POST validation errors (422) and unknown product_id (404)
        assert client.post("/api/grocery-list", json={"name": "   "}).status_code == 422
        assert (
            client.post(
                "/api/grocery-list",
                json={"name": "Água", "category": "Não Existe"},
            ).status_code
            == 422
        )
        assert (
            client.post("/api/grocery-list", json={"name": "Água", "quantity": 0}).status_code
            == 422
        )
        assert (
            client.post("/api/grocery-list", json={"name": "Água", "quantity": 100}).status_code
            == 422
        )
        assert (
            client.post(
                "/api/grocery-list",
                json={"name": "Água", "notes": "x" * 301},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/grocery-list",
                json={"name": "Água", "product_id": 99999},
            ).status_code
            == 404
        )

        # 2. POST unlinked defaults to Mercearia & Grãos; empty notes coerced to None
        r1 = client.post(
            "/api/grocery-list",
            json={"name": "  Feijão Carioca 1kg  ", "notes": "   "},
        )
        assert r1.status_code == 201
        item1 = r1.json()
        assert item1["name"] == "Feijão Carioca 1kg"
        assert item1["category"] == "Mercearia & Grãos"
        assert item1["quantity"] == 1
        assert item1["checked"] is False
        assert item1["notes"] is None
        assert item1["product_id"] is None

        # 3. POST linked without category (or empty string) inherits product.category and hydrates metadata
        r2 = client.post(
            "/api/grocery-list",
            json={
                "name": "Água sem gás",
                "category": "",
                "product_id": p_bebida["id"],
                "quantity": 6,
                "notes": "  Sem gás  ",
            },
        )
        assert r2.status_code == 201
        item2 = r2.json()
        assert item2["category"] == "Bebidas"
        assert item2["quantity"] == 6
        assert item2["product_id"] == p_bebida["id"]
        assert item2["product_name"] == "Água Mineral 1,5L"
        assert item2["product_target_query"] == "agua mineral 1.5l"
        assert item2["notes"] == "Sem gás"

        # 4. POST linked with explicit category overrides product category
        r3 = client.post(
            "/api/grocery-list",
            json={
                "name": "Pão Integral",
                "category": "Padaria & Matinais",
                "product_id": p_uncat["id"],
            },
        )
        assert r3.status_code == 201
        item3 = r3.json()
        assert item3["category"] == "Padaria & Matinais"

        # 5. PATCH validation: reject null/empty on non-nullable fields, 404 on unknown item/product
        for bad_patch in (
            {"name": None},
            {"name": "   "},
            {"category": None},
            {"category": ""},
            {"category": "Desconhecida"},
            {"quantity": None},
            {"quantity": 0},
            {"quantity": 100},
            {"checked": None},
        ):
            assert (
                client.patch(f"/api/grocery-list/{item1['id']}", json=bad_patch).status_code
                == 422
            )

        assert client.patch("/api/grocery-list/99999", json={"checked": True}).status_code == 404
        assert (
            client.patch(f"/api/grocery-list/{item1['id']}", json={"product_id": 99999}).status_code
            == 404
        )

        # 6. PATCH partial updates & ordering (unchecked first, then id)
        patched1 = client.patch(
            f"/api/grocery-list/{item1['id']}",
            json={"checked": True, "quantity": 2, "category": "Hortifrúti", "notes": "Comprado"},
        )
        assert patched1.status_code == 200
        p1_data = patched1.json()
        assert p1_data["checked"] is True
        assert p1_data["quantity"] == 2
        assert p1_data["category"] == "Hortifrúti"
        assert p1_data["notes"] == "Comprado"

        # Clear notes via empty string and unlink via explicit product_id: null, then re-link
        patched3 = client.patch(
            f"/api/grocery-list/{item3['id']}",
            json={"product_id": None, "notes": ""},
        )
        assert patched3.status_code == 200
        assert patched3.json()["product_id"] is None
        assert patched3.json()["product_name"] is None
        assert patched3.json()["notes"] is None

        relinked3 = client.patch(
            f"/api/grocery-list/{item3['id']}",
            json={"product_id": p_uncat["id"]},
        )
        assert relinked3.status_code == 200
        assert relinked3.json()["product_id"] == p_uncat["id"]
        assert relinked3.json()["product_name"] == "Pão de Forma"
        assert relinked3.json()["product_target_query"] == "pao de forma"

        listed = client.get("/api/grocery-list").json()
        # item2 (unchecked), item3 (unchecked), item1 (checked)
        assert [i["id"] for i in listed] == [item2["id"], item3["id"], item1["id"]]

        # 7. Deleting linked watchlist product triggers ON DELETE SET NULL on grocery_list
        assert client.delete(f"/api/watchlist/{p_bebida['id']}").status_code == 204
        listed_after_del = client.get("/api/grocery-list").json()
        item2_after = next(i for i in listed_after_del if i["id"] == item2["id"])
        assert item2_after["product_id"] is None
        assert item2_after["product_name"] is None
        assert item2_after["product_target_query"] is None
        assert item2_after["category"] == "Bebidas"

        # 8. DELETE grocery list item returns 204 then 404
        assert client.delete(f"/api/grocery-list/{item1['id']}").status_code == 204
        assert client.delete(f"/api/grocery-list/{item1['id']}").status_code == 404
        assert client.delete("/api/grocery-list/99999").status_code == 404


def test_travel_geometry_helpers_and_loop_solver() -> None:
    """S1C-6: Pure Haversine, road-adjusted distance, drive time, directions URL, and loop solver."""
    from backend.models import (
        build_directions_url,
        compute_optimal_loop_km,
        estimate_drive_minutes,
        haversine_km,
        road_distance_km,
    )

    # Zero-distance & missing coordinate boundaries
    assert road_distance_km(None, -43.9721, -19.8659, -43.9721) is None
    assert road_distance_km(0.0, 0.0, -19.8659, -43.9721) is None
    assert road_distance_km(-19.8659, -43.9721, -19.8659, -43.9721) == 0.0
    assert estimate_drive_minutes(None) is None
    assert estimate_drive_minutes(0.0) == 0
    assert estimate_drive_minutes(0.1) == 1
    assert estimate_drive_minutes(14.0) == 30

    assert build_directions_url(None, -43.9721, -19.8654, -43.9632) is None
    assert (
        build_directions_url(-19.8659, -43.9721, -19.8654, -43.9632)
        == "https://www.google.com/maps/dir/?api=1&origin=-19.8659,-43.9721&destination=-19.8654,-43.9632&travelmode=driving"
    )

    # Pampulha origin -> Savassi (~8.78 km great-circle * 1.25 ~ 10.98 km)
    straight = haversine_km(-19.8659, -43.9721, -19.9367, -43.9347)
    assert 8.5 < straight < 9.1
    road = road_distance_km(-19.8659, -43.9721, -19.9367, -43.9347)
    assert road == round(straight * 1.25, 2)

    # Loop solver: 0 stops -> 0.0, <=7 permutations, >7 nearest-neighbor greedy
    assert compute_optimal_loop_km(-19.8659, -43.9721, []) == 0.0
    two_stops = compute_optimal_loop_km(
        -19.8659,
        -43.9721,
        [(-19.8654, -43.9632), (-19.9367, -43.9347)],
    )
    assert two_stops > 20.0
    many_stops = [(-19.86 - i * 0.005, -43.97 - i * 0.005) for i in range(9)]
    greedy_loop = compute_optimal_loop_km(-19.8659, -43.9721, many_stops)
    assert greedy_loop > 0.0


def test_settings_get_put_and_validation() -> None:
    """S1C-6: GET/PUT /api/settings manages singleton home origin with partial updates and 422 checks."""
    with TestClient(app) as client:
        get_resp = client.get("/api/settings")
        assert get_resp.status_code == 200
        defaults = get_resp.json()
        assert defaults["id"] == 1
        assert defaults["home_address"] == "R. Barão de Nepomuceno, 38, Belo Horizonte - MG"
        assert defaults["cep"] == "31270110"
        assert defaults["home_lat"] == -19.8634
        assert defaults["home_lng"] == -43.9667
        assert defaults["updated_at"]

        # Partial update normalizes CEP & strips address while preserving coordinates when Nominatim returns []
        orig_client = app.state.http_client
        app.state.http_client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json=[]))
        )
        try:
            partial = client.put(
                "/api/settings",
                json={"home_address": "  Av. Afonso Pena, 1500  ", "cep": "30130-005"},
            )
        finally:
            app.state.http_client = orig_client
        assert partial.status_code == 200
        p_data = partial.json()
        assert p_data["home_address"] == "Av. Afonso Pena, 1500"
        assert p_data["cep"] == "30130005"
        assert p_data["home_lat"] == -19.8634
        assert p_data["home_lng"] == -43.9667

        # Full coordinate update
        full = client.put(
            "/api/settings",
            json={
                "home_address": "Rua Pernambuco, 1000, Savassi - BH",
                "cep": "30130151",
                "home_lat": -19.9367,
                "home_lng": -43.9347,
            },
        )
        assert full.status_code == 200
        assert full.json()["home_lat"] == -19.9367
        assert full.json()["home_lng"] == -43.9347

        # Validation rejections -> 422
        for bad_payload in (
            {"home_address": "   "},
            {"home_address": None},
            {"cep": None},
            {"home_lat": None},
            {"home_lng": None},
            {"cep": "1234567"},
            {"cep": "123456789"},
            {"cep": "abcdefgh"},
            {"home_lat": 0.0, "home_lng": 0.0},
            {"home_lat": 91.0, "home_lng": -43.9},
        ):
            assert client.put("/api/settings", json=bad_payload).status_code == 422


def test_travel_metrics_and_split_cart_detour_math() -> None:
    """S1C-6: Travel metrics propagate to sessions, compare, and split-cart detour; settings recalc dynamically."""
    from backend.database import local_today

    today = local_today()
    with TestClient(app) as client:
        # Carrefour (Pampulha), Supernosso (Savassi), Atacadão (no coords)
        crf_sess = client.put(
            "/api/stores/sessions/carrefour",
            json={
                "cep": "31270110",
                "pickup_point_id": "1_301",
                "pickup_branch_name": "Carrefour Pampulha",
                "latitude": -19.8654,
                "longitude": -43.9632,
            },
        )
        assert crf_sess.status_code == 200
        crf_data = crf_sess.json()
        assert crf_data["distance_km"] == pytest.approx(0.54, abs=0.02)
        assert crf_data["drive_minutes"] == 1
        assert (
            crf_data["directions_url"]
            == "https://www.google.com/maps/dir/?api=1&origin=R.%20Bar%C3%A3o%20de%20Nepomuceno%2C%2038%2C%20Belo%20Horizonte%20-%20MG&destination=-19.8654,-43.9632&travelmode=driving"
        )

        sn_sess = client.put(
            "/api/stores/sessions/supernosso",
            json={
                "cep": "31270110",
                "pickup_point_id": "sn_savassi",
                "pickup_branch_name": "Supernosso Savassi",
                "latitude": -19.9367,
                "longitude": -43.9347,
            },
        )
        assert sn_sess.status_code == 200
        sn_data = sn_sess.json()
        assert sn_data["distance_km"] > 10.0
        assert sn_data["drive_minutes"] >= 20

        atc_sess = client.put(
            "/api/stores/sessions/atacadao",
            json={"cep": "31270110", "pickup_point_id": "atc_1"},
        )
        assert atc_sess.status_code == 200
        assert atc_sess.json()["distance_km"] is None
        assert atc_sess.json()["directions_url"] is None

        # Pin 3 products: P1 cheaper at Carrefour, P2 cheaper at Supernosso, P3 only at Atacadão
        p1 = client.post(
            "/api/watchlist/pin",
            json={
                "name": "Arroz 5kg",
                "sku": {
                    "store_slug": "carrefour",
                    "sku_id": "crf-arroz",
                    "title": "Arroz 5kg",
                    "in_stock": True,
                    "price": 19.90,
                    "in_store_now": True,
                    "scraped_date": today,
                },
            },
        ).json()
        client.post(
            "/api/watchlist/pin",
            json={
                "product_id": p1["id"],
                "sku": {
                    "store_slug": "supernosso",
                    "sku_id": "sn-arroz",
                    "title": "Arroz 5kg",
                    "in_stock": True,
                    "price": 24.90,
                    "in_store_now": True,
                    "scraped_date": today,
                },
            },
        )
        p2 = client.post(
            "/api/watchlist/pin",
            json={
                "name": "Café 500g",
                "sku": {
                    "store_slug": "carrefour",
                    "sku_id": "crf-cafe",
                    "title": "Café 500g",
                    "in_stock": True,
                    "price": 18.90,
                    "in_store_now": True,
                    "scraped_date": today,
                },
            },
        ).json()
        client.post(
            "/api/watchlist/pin",
            json={
                "product_id": p2["id"],
                "sku": {
                    "store_slug": "supernosso",
                    "sku_id": "sn-cafe",
                    "title": "Café 500g",
                    "in_stock": True,
                    "price": 12.90,
                    "in_store_now": True,
                    "scraped_date": today,
                },
            },
        )
        p3 = client.post(
            "/api/watchlist/pin",
            json={
                "name": "Açúcar 5kg",
                "sku": {
                    "store_slug": "atacadao",
                    "sku_id": "atc-acucar",
                    "title": "Açúcar 5kg",
                    "in_stock": True,
                    "price": 16.00,
                    "in_store_now": True,
                    "scraped_date": today,
                },
            },
        ).json()

        # Verify compare travel metrics
        compare = client.get("/api/watchlist/compare").json()
        p1_offers = {o["store_slug"]: o for o in compare["products"][0]["offers"]}
        assert p1_offers["carrefour"]["distance_km"] == pytest.approx(0.54, abs=0.02)
        assert p1_offers["carrefour"]["drive_minutes"] == 1
        assert (
            "origin=R.%20Bar%C3%A3o%20de%20Nepomuceno%2C%2038%2C%20Belo%20Horizonte%20-%20MG"
            in p1_offers["carrefour"]["directions_url"]
        )
        p3_offer = compare["products"][2]["offers"][0]
        assert p3_offer["distance_km"] is None
        assert p3_offer["drive_minutes"] is None

        # Simulate 2-stop split cart (P1 at Carrefour, P2 at Supernosso)
        sim_2 = client.post(
            "/api/cart/simulate",
            json={"items": [{"product_id": p1["id"], "quantity": 1}, {"product_id": p2["id"], "quantity": 1}]},
        ).json()
        assert sim_2["optimal_split"]["store_count"] == 2
        best_single = sim_2["best_single_store"]
        assert best_single["round_trip_km"] == round(2.0 * best_single["distance_km"], 2)
        assert best_single["round_trip_minutes"] >= 1
        assert (
            "origin=R.%20Bar%C3%A3o%20de%20Nepomuceno%2C%2038%2C%20Belo%20Horizonte%20-%20MG"
            in best_single["directions_url"]
        )
        split = sim_2["optimal_split"]
        assert split["total_route_km"] > best_single["round_trip_km"]
        assert split["total_drive_minutes"] > best_single["round_trip_minutes"]
        assert split["extra_detour_km"] == round(split["total_route_km"] - best_single["round_trip_km"], 2)
        assert split["extra_detour_minutes"] == split["total_drive_minutes"] - best_single["round_trip_minutes"]
        assert sim_2["extra_detour_km"] == split["extra_detour_km"]
        assert sim_2["extra_detour_minutes"] == split["extra_detour_minutes"]

        # Adding P3 (missing coords at Atacadão) keeps route/detour metrics gracefully None
        sim_3 = client.post(
            "/api/cart/simulate",
            json={
                "items": [
                    {"product_id": p1["id"], "quantity": 1},
                    {"product_id": p2["id"], "quantity": 1},
                    {"product_id": p3["id"], "quantity": 1},
                ]
            },
        ).json()
        assert sim_3["optimal_split"]["total_route_km"] is None
        assert sim_3["optimal_split"]["extra_detour_km"] is None
        assert sim_3["extra_detour_km"] is None

        # Updating home origin to Savassi recalculates travel metrics dynamically
        client.put(
            "/api/settings",
            json={"home_address": "Savassi", "cep": "30130151", "home_lat": -19.9367, "home_lng": -43.9347},
        )
        sessions_after = {s["store_slug"]: s for s in client.get("/api/stores/sessions").json()}
        assert sessions_after["supernosso"]["distance_km"] == 0.0
        assert sessions_after["supernosso"]["drive_minutes"] == 0
        assert "origin=Savassi" in sessions_after["carrefour"]["directions_url"]


def test_manual_stores_search_isolation_and_manual_price_flow() -> None:
    """S1C-6: Manual store creation, CEP preservation, search exclusion, manual-price logging & cart integration."""
    from datetime import date, timedelta

    from backend.database import local_today
    from backend.main import get_adapter_factory
    from backend.scrapers.base import CatalogCandidate, PickupQuote, StoreSessionConfig

    today = date.fromisoformat(local_today())
    stale_date = (today - timedelta(days=15)).isoformat()
    today_str = today.isoformat()

    searched_slugs: list[str] = []

    class TrackingSearchAdapter:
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
                pickup_branch_name=f"{self.slug.title()} BH",
            )

        async def search_catalog(
            self, query: str, session: StoreSessionConfig, limit: int = 10
        ) -> list[CatalogCandidate]:
            searched_slugs.append(self.slug)
            return []

        async def quote_pickup(
            self, candidate: CatalogCandidate, session: StoreSessionConfig, quantity: int = 1
        ) -> PickupQuote:
            raise AssertionError("No candidates to quote")

    app.dependency_overrides[get_adapter_factory] = lambda: TrackingSearchAdapter
    try:
        with TestClient(app) as client:
            # Validation errors -> 422
            assert (
                client.post(
                    "/api/stores/manual",
                    json={"name": "Sacolão", "latitude": -19.86},
                ).status_code
                == 422
            )
            assert (
                client.post(
                    "/api/stores/manual",
                    json={"name": "Sacolão", "latitude": 0.0, "longitude": 0.0},
                ).status_code
                == 422
            )
            assert (
                client.post(
                    "/api/stores/manual",
                    json={"name": "Sacolão", "cep": "123"},
                ).status_code
                == 422
            )
            assert (
                client.post(
                    "/api/stores/manual",
                    json={"name": "Sacolão", "slug": "Invalid Slug!"},
                ).status_code
                == 422
            )

            # Create manual neighborhood market -> 201
            create_resp = client.post(
                "/api/stores/manual",
                json={
                    "name": "Sacolão da Praça",
                    "slug": "sacolao-praca",
                    "branch_name": "Sacolão Pampulha",
                    "branch_address": "Rua das Flores, 50",
                    "branch_neighborhood": "Jaraguá",
                    "cep": "31270-110",
                    "latitude": -19.8620,
                    "longitude": -43.9680,
                },
            )
            assert create_resp.status_code == 201
            manual_sess = create_resp.json()
            assert manual_sess["store_slug"] == "sacolao-praca"
            assert manual_sess["source_type"] == "manual"
            assert manual_sess["pickup_point_id"] == "manual:sacolao-praca"
            assert manual_sess["distance_km"] is not None
            assert manual_sess["drive_minutes"] is not None
            assert manual_sess["directions_url"].startswith("https://www.google.com/maps/dir/")

            # Duplicate explicit slug -> 409 Conflict
            assert (
                client.post(
                    "/api/stores/manual",
                    json={"name": "Outro", "slug": "sacolao-praca"},
                ).status_code
                == 409
            )

            # GET /api/health exposes source_type = 'manual'
            health_stores = {s["slug"]: s for s in client.get("/api/health").json()["stores"]}
            assert health_stores["sacolao-praca"]["source_type"] == "manual"

            # PUT /api/stores/sessions/{manual_slug} with new CEP preserves branch metadata & coords
            cep_put = client.put(
                "/api/stores/sessions/sacolao-praca",
                json={"cep": "30140071"},
            )
            assert cep_put.status_code == 200
            cep_data = cep_put.json()
            assert cep_data["cep"] == "30140071"
            assert cep_data["pickup_point_id"] == "manual:sacolao-praca"
            assert cep_data["pickup_branch_name"] == "Sacolão Pampulha"
            assert cep_data["branch_address"] == "Rua das Flores, 50"
            assert cep_data["latitude"] == -19.8620
            assert cep_data["longitude"] == -43.9680

            # GET /api/search omits manual stores by default AND ignores explicit manual slug
            search_default = client.get("/api/search", params={"q": "tomate", "cep": "31270110"})
            assert search_default.status_code == 200
            assert search_default.json()["store_errors"] == []
            assert "sacolao-praca" not in searched_slugs

            searched_slugs.clear()
            search_explicit = client.get(
                "/api/search",
                params={"q": "tomate", "cep": "31270110", "stores": "carrefour,sacolao-praca"},
            )
            assert search_explicit.status_code == 200
            assert search_explicit.json()["store_errors"] == []
            assert searched_slugs == ["carrefour"]

            # Manual price validation errors -> 422 / 404
            assert (
                client.post(
                    "/api/watchlist/manual-price",
                    json={"store_slug": "carrefour", "product_name": "Tomate", "price": 5.0},
                ).status_code
                == 422
            )
            assert (
                client.post(
                    "/api/watchlist/manual-price",
                    json={"store_slug": "nao-existe", "product_name": "Tomate", "price": 5.0},
                ).status_code
                == 404
            )
            assert (
                client.post(
                    "/api/watchlist/manual-price",
                    json={"store_slug": "sacolao-praca", "product_id": 99999, "price": 5.0},
                ).status_code
                == 404
            )
            assert (
                client.post(
                    "/api/watchlist/manual-price",
                    json={"store_slug": "sacolao-praca", "product_name": "Tomate", "in_stock": True},
                ).status_code
                == 422
            )
            assert (
                client.post(
                    "/api/watchlist/manual-price",
                    json={
                        "store_slug": "sacolao-praca",
                        "product_name": "Tomate",
                        "price": 5.0,
                        "wholesale_price": 4.0,
                    },
                ).status_code
                == 422
            )
            assert (
                client.post(
                    "/api/watchlist/manual-price",
                    json={
                        "store_slug": "sacolao-praca",
                        "product_name": "Tomate",
                        "price": 5.0,
                        "scraped_date": "20-11-2026",
                    },
                ).status_code
                == 422
            )
            assert (
                client.post(
                    "/api/watchlist/manual-price",
                    json={"store_slug": "sacolao-praca", "price": 5.0},
                ).status_code
                == 422
            )

            # Log manual price for new product with stale date (15 days ago) -> 201
            stale_resp = client.post(
                "/api/watchlist/manual-price",
                json={
                    "store_slug": "sacolao-praca",
                    "product_name": "Mamão Formosa 1.5kg",
                    "category": "Hortifrúti",
                    "price": 9.00,
                    "wholesale_price": 7.50,
                    "wholesale_min_qty": 3,
                    "scraped_date": stale_date,
                },
            )
            assert stale_resp.status_code == 201
            stale_prod = stale_resp.json()
            assert stale_prod["category"] == "Hortifrúti"
            link = stale_prod["sku_links"][0]
            assert link["source_type"] == "manual"
            assert link["latest_price"]["in_store_now"] is True
            assert link["latest_price"]["unit_price"] == 6.0
            assert link["latest_price"]["unit_type"] == "kg"

            # Today update on same product -> ADR-003 + replace_today overwrite
            client.post(
                "/api/watchlist/manual-price",
                json={
                    "store_slug": "sacolao-praca",
                    "product_id": stale_prod["id"],
                    "price": 8.40,
                    "scraped_date": today_str,
                },
            )
            higher_ignored = client.post(
                "/api/watchlist/manual-price",
                json={
                    "store_slug": "sacolao-praca",
                    "product_id": stale_prod["id"],
                    "price": 9.90,
                    "scraped_date": today_str,
                    "replace_today": False,
                },
            ).json()
            assert higher_ignored["sku_links"][0]["latest_price"]["price"] == 8.40

            replaced = client.post(
                "/api/watchlist/manual-price",
                json={
                    "store_slug": "sacolao-praca",
                    "product_id": stale_prod["id"],
                    "price": 9.10,
                    "scraped_date": today_str,
                    "replace_today": True,
                },
            ).json()
            assert replaced["sku_links"][0]["latest_price"]["price"] == 9.10

            # Second product logged with stale_date to check price_age_days == 15 in compare
            stale_only = client.post(
                "/api/watchlist/manual-price",
                json={
                    "store_slug": "sacolao-praca",
                    "product_name": "Abacate 1kg",
                    "price": 7.00,
                    "scraped_date": stale_date,
                },
            ).json()

            compare = client.get("/api/watchlist/compare").json()
            by_pid = {p["product_id"]: p for p in compare["products"]}
            fresh_offer = by_pid[stale_prod["id"]]["offers"][0]
            assert fresh_offer["source_type"] == "manual"
            assert fresh_offer["price_age_days"] == 0
            assert fresh_offer["distance_km"] is not None
            stale_offer = by_pid[stale_only["id"]]["offers"][0]
            assert stale_offer["source_type"] == "manual"
            assert stale_offer["price_age_days"] == 15

            # Split-cart simulation uses manual store offer with source_type and travel metrics
            sim = client.post(
                "/api/cart/simulate",
                json={"items": [{"product_id": stale_prod["id"], "quantity": 1}]},
            ).json()
            assert sim["best_single_store"]["store_slug"] == "sacolao-praca"
            assert sim["best_single_store"]["source_type"] == "manual"
            assert sim["best_single_store"]["distance_km"] is not None
            assert sim["optimal_split"]["store_groups"][0]["source_type"] == "manual"
            assert sim["optimal_split"]["extra_detour_km"] == 0.0
            assert sim["optimal_split"]["extra_detour_minutes"] == 0
    finally:
        app.dependency_overrides.clear()


def test_compare_surfaces_pack_size_variance_and_best_unit_value() -> None:
    """S1C-7: GET /api/watchlist/compare surfaces pack-size variance and best unit value flags."""
    from backend.database import local_today

    today = local_today()
    with TestClient(app) as client:
        p1 = client.post(
            "/api/watchlist/pin",
            json={
                "name": "Café Pilão",
                "target_query": "cafe pilao",
                "unit_type": "kg",
                "sku": {
                    "store_slug": "carrefour",
                    "sku_id": "crf-500",
                    "title": "Café Pilão 500g",
                    "measurement_unit": "g",
                    "unit_multiplier": 500.0,
                    "in_stock": True,
                    "price": 22.00,
                    "unit_price": 44.00,
                    "unit_type": "kg",
                    "scraped_date": today,
                },
            },
        ).json()
        client.post(
            "/api/watchlist/pin",
            json={
                "product_id": p1["id"],
                "sku": {
                    "store_slug": "supernosso",
                    "sku_id": "sn-250",
                    "title": "Café Pilão 250g",
                    "measurement_unit": "g",
                    "unit_multiplier": 250.0,
                    "in_stock": True,
                    "price": 13.00,
                    "unit_price": 52.00,
                    "unit_type": "kg",
                    "scraped_date": today,
                },
            },
        )

        compare = client.get("/api/watchlist/compare")
        assert compare.status_code == 200
        row = compare.json()["products"][0]
        assert row["has_pack_size_variance"] is True
        assert row["best_unit_value_store_slug"] == "carrefour"
        offers = {o["store_slug"]: o for o in row["offers"]}
        assert offers["carrefour"]["is_best_unit_value"] is True
        assert offers["carrefour"]["measurement_unit"] == "g"
        assert offers["carrefour"]["unit_multiplier"] == 500.0
        assert offers["supernosso"]["is_best_unit_value"] is False


def test_store_rules_and_transport_cost_endpoints() -> None:
    """S1C-8: GET /api/stores, PATCH /api/stores/{slug}/rules, and transport_cost_per_km in /api/settings."""
    with TestClient(app) as client:
        stores_resp = client.get("/api/stores")
        assert stores_resp.status_code == 200
        by_slug = {s["slug"]: s for s in stores_resp.json()}
        assert by_slug["atacadao"]["min_order_delivery"] == pytest.approx(250.0)
        assert by_slug["carrefour"]["min_order_delivery"] == pytest.approx(0.0)
        assert by_slug["carrefour"]["min_order_pickup"] == pytest.approx(0.0)
        assert by_slug["carrefour"]["base_delivery_fee"] is None
        assert by_slug["carrefour"]["free_delivery_above"] is None

        # Update rules via PATCH
        patch_resp = client.patch(
            "/api/stores/carrefour/rules",
            json={
                "min_order_pickup": 30.0,
                "min_order_delivery": 100.0,
                "base_delivery_fee": 14.90,
                "free_delivery_above": 199.0,
            },
        )
        assert patch_resp.status_code == 200
        patched = patch_resp.json()
        assert patched["min_order_pickup"] == pytest.approx(30.0)
        assert patched["min_order_delivery"] == pytest.approx(100.0)
        assert patched["base_delivery_fee"] == pytest.approx(14.90)
        assert patched["free_delivery_above"] == pytest.approx(199.0)

        # Clear nullable delivery fee fields with null -> 200
        clear_resp = client.patch(
            "/api/stores/carrefour/rules",
            json={"base_delivery_fee": None, "free_delivery_above": None},
        )
        assert clear_resp.status_code == 200
        assert clear_resp.json()["base_delivery_fee"] is None
        assert clear_resp.json()["free_delivery_above"] is None
        assert clear_resp.json()["min_order_delivery"] == pytest.approx(100.0)

        # Propagates to /api/stores/sessions, /api/health, and /api/watchlist/compare
        client.put("/api/stores/sessions/carrefour", json={"cep": "31270110", "pickup_point_id": "pp-1"})
        sessions = {s["store_slug"]: s for s in client.get("/api/stores/sessions").json()}
        assert sessions["carrefour"]["min_order_delivery"] == pytest.approx(100.0)
        health_stores = {s["slug"]: s for s in client.get("/api/health").json()["stores"]}
        assert health_stores["atacadao"]["min_order_delivery"] == pytest.approx(250.0)
        compare_stores = {s["slug"]: s for s in client.get("/api/watchlist/compare").json()["stores"]}
        assert compare_stores["carrefour"]["min_order_pickup"] == pytest.approx(30.0)

        # Validation & 404 checks
        assert client.patch("/api/stores/unknown-store/rules", json={"min_order_pickup": 10.0}).status_code == 404
        for bad_rule in (
            {"min_order_pickup": None},
            {"min_order_delivery": None},
            {"min_order_delivery": -1.0},
            {"base_delivery_fee": -0.5},
        ):
            assert client.patch("/api/stores/carrefour/rules", json=bad_rule).status_code == 422

        # Settings transport_cost_per_km
        settings = client.get("/api/settings").json()
        assert settings["transport_cost_per_km"] == pytest.approx(1.20)
        upd = client.put("/api/settings", json={"transport_cost_per_km": 1.85})
        assert upd.status_code == 200
        assert upd.json()["transport_cost_per_km"] == pytest.approx(1.85)
        partial = client.put("/api/settings", json={"home_address": "Av. Brasil, 500"})
        assert partial.status_code == 200
        assert partial.json()["transport_cost_per_km"] == pytest.approx(1.85)
        assert client.put("/api/settings", json={"transport_cost_per_km": None}).status_code == 422
        assert client.put("/api/settings", json={"transport_cost_per_km": -0.1}).status_code == 422


def test_cart_simulate_landed_cost_pickup_and_delivery() -> None:
    """S1C-8: simulate_split_cart accounts for transport/delivery fees, min orders, and landed-cost savings."""
    from backend.database import local_today

    today = local_today()
    with TestClient(app) as client:
        # Carrefour Pampulha (1.17 km one-way -> 2.34 km round-trip), Supernosso Savassi (>10 km), Atacadão (no coords)
        client.put(
            "/api/stores/sessions/carrefour",
            json={
                "cep": "31270110",
                "pickup_point_id": "pp-crf",
                "pickup_branch_name": "Carrefour Pampulha",
                "latitude": -19.8654,
                "longitude": -43.9632,
            },
        )
        client.put(
            "/api/stores/sessions/supernosso",
            json={
                "cep": "31270110",
                "pickup_point_id": "pp-sn",
                "pickup_branch_name": "Supernosso Savassi",
                "latitude": -19.9367,
                "longitude": -43.9347,
            },
        )
        client.put(
            "/api/stores/sessions/atacadao",
            json={"cep": "31270110", "pickup_point_id": "pp-atc"},
        )

        p1 = client.post(
            "/api/watchlist/pin",
            json={
                "name": "Arroz 5kg",
                "category": "Mercearia & Grãos",
                "unit_type": "kg",
                "sku": {
                    "store_slug": "carrefour",
                    "sku_id": "crf-arroz",
                    "title": "Arroz 5kg",
                    "in_stock": True,
                    "price": 20.00,
                    "unit_price": 4.00,
                    "unit_type": "kg",
                    "in_store_now": True,
                    "scraped_date": today,
                },
            },
        ).json()
        client.post(
            "/api/watchlist/pin",
            json={
                "product_id": p1["id"],
                "sku": {
                    "store_slug": "supernosso",
                    "sku_id": "sn-arroz",
                    "title": "Arroz 5kg",
                    "in_stock": True,
                    "price": 28.00,
                    "unit_price": 5.60,
                    "unit_type": "kg",
                    "in_store_now": True,
                    "scraped_date": today,
                },
            },
        )
        p2 = client.post(
            "/api/watchlist/pin",
            json={
                "name": "Café 500g",
                "category": "Padaria & Matinais",
                "unit_type": "kg",
                "sku": {
                    "store_slug": "carrefour",
                    "sku_id": "crf-cafe",
                    "title": "Café 500g",
                    "in_stock": True,
                    "price": 18.00,
                    "unit_price": 36.00,
                    "unit_type": "kg",
                    "in_store_now": True,
                    "scraped_date": today,
                },
            },
        ).json()
        client.post(
            "/api/watchlist/pin",
            json={
                "product_id": p2["id"],
                "sku": {
                    "store_slug": "supernosso",
                    "sku_id": "sn-cafe",
                    "title": "Café 500g",
                    "in_stock": True,
                    "price": 12.00,
                    "unit_price": 24.00,
                    "unit_type": "kg",
                    "in_store_now": True,
                    "scraped_date": today,
                },
            },
        )

        # 1. Pickup without transport cost: split saves R$ 6.00 (38.00 vs 32.00)
        no_fuel = client.post(
            "/api/cart/simulate",
            json={
                "items": [{"product_id": p1["id"], "quantity": 1}, {"product_id": p2["id"], "quantity": 1}],
                "fulfillment_mode": "pickup",
                "include_transport_cost": False,
            },
        )
        assert no_fuel.status_code == 200
        nf = no_fuel.json()
        assert nf["fulfillment_mode"] == "pickup"
        assert nf["include_transport_cost"] is False
        assert nf["best_single_store"]["store_slug"] == "carrefour"
        assert nf["best_single_store"]["transport_fee"] == 0.0
        assert nf["best_single_store"]["landed_total"] == pytest.approx(38.00)
        assert nf["optimal_split"]["transport_fee"] == 0.0
        assert nf["optimal_split"]["landed_total"] == pytest.approx(32.00)
        assert nf["extra_detour_cost"] == 0.0
        assert nf["savings_vs_best_single"] == pytest.approx(6.00)
        assert nf["recommend_split"] is True

        # 2. Pickup WITH transport cost (default 1.20/km): Savassi detour outweighs R$ 6 item savings
        with_fuel = client.post(
            "/api/cart/simulate",
            json={
                "items": [{"product_id": p1["id"], "quantity": 1}, {"product_id": p2["id"], "quantity": 1}],
                "fulfillment_mode": "pickup",
                "include_transport_cost": True,
            },
        )
        assert with_fuel.status_code == 200
        wf = with_fuel.json()
        assert wf["transport_cost_per_km"] == pytest.approx(1.20)
        best_single = wf["best_single_store"]
        assert best_single["store_slug"] == "carrefour"
        assert best_single["transport_fee"] == pytest.approx(1.30)  # round(1.08 * 1.20, 2)
        assert best_single["landed_total"] == pytest.approx(39.30)
        split = wf["optimal_split"]
        expected_split_fee = round(split["total_route_km"] * 1.20, 2)
        assert split["transport_fee"] == pytest.approx(expected_split_fee)
        assert split["fee_total"] == pytest.approx(expected_split_fee)
        assert split["landed_total"] == pytest.approx(round(32.00 + expected_split_fee, 2))
        assert wf["extra_detour_cost"] == pytest.approx(round(split["extra_detour_km"] * 1.20, 2))
        assert round(sum(g["transport_fee"] for g in split["store_groups"]), 2) == pytest.approx(expected_split_fee)
        assert wf["savings_vs_best_single"] == 0.0
        assert wf["recommend_split"] is False

        # 3. Delivery mode: fee rules, free_delivery_above waiver, and Atacadão R$ 250 min_order
        client.patch(
            "/api/stores/carrefour/rules",
            json={"min_order_delivery": 100.0, "base_delivery_fee": 12.0, "free_delivery_above": 200.0},
        )
        p3 = client.post(
            "/api/watchlist/pin",
            json={
                "name": "Açúcar 5kg",
                "category": "Mercearia & Grãos",
                "sku": {
                    "store_slug": "atacadao",
                    "sku_id": "atc-acucar",
                    "title": "Açúcar 5kg",
                    "in_stock": True,
                    "price": 16.00,
                    "in_store_now": True,
                    "scraped_date": today,
                },
            },
        ).json()
        client.post(
            "/api/watchlist/pin",
            json={
                "product_id": p3["id"],
                "sku": {
                    "store_slug": "carrefour",
                    "sku_id": "crf-acucar",
                    "title": "Açúcar 5kg",
                    "in_stock": True,
                    "price": 18.00,
                    "in_store_now": True,
                    "scraped_date": today,
                },
            },
        )

        deliv = client.post(
            "/api/cart/simulate",
            json={
                "items": [{"product_id": p1["id"], "quantity": 1}, {"product_id": p3["id"], "quantity": 1}],
                "fulfillment_mode": "delivery",
            },
        ).json()
        assert deliv["fulfillment_mode"] == "delivery"
        assert deliv["extra_detour_cost"] == 0.0
        by_single = {o["store_slug"]: o for o in deliv["single_store_options"]}
        assert by_single["carrefour"]["delivery_fee"] == pytest.approx(12.00)
        assert by_single["carrefour"]["transport_fee"] == 0.0
        assert by_single["carrefour"]["landed_total"] == pytest.approx(50.00)
        assert by_single["carrefour"]["below_min_order"] is True
        assert by_single["carrefour"]["min_order_shortfall"] == pytest.approx(62.00)
        assert by_single["atacadao"]["below_min_order"] is True
        assert by_single["atacadao"]["min_order_required"] == pytest.approx(250.00)
        assert by_single["atacadao"]["min_order_shortfall"] == pytest.approx(234.00)
        assert deliv["optimal_split"]["below_min_order"] is True
        assert deliv["optimal_split"]["min_order_shortfall"] == pytest.approx(314.00)

        # Free delivery threshold waiver (10x R$ 20.00 = R$ 200.00 >= free_delivery_above 200.00)
        waived = client.post(
            "/api/cart/simulate",
            json={"items": [{"product_id": p1["id"], "quantity": 10}], "fulfillment_mode": "delivery"},
        ).json()
        crf_waived = next(o for o in waived["single_store_options"] if o["store_slug"] == "carrefour")
        assert crf_waived["items_subtotal"] == pytest.approx(200.00)
        assert crf_waived["delivery_fee"] == 0.0
        assert crf_waived["landed_total"] == pytest.approx(200.00)
        assert crf_waived["below_min_order"] is False
        assert crf_waived["min_order_shortfall"] == 0.0


def test_cart_export_csv_bom_and_centavo_reconciliation() -> None:
    """S1C-8: POST /api/cart/export-csv emits UTF-8 BOM, 13 columns, and exact centavo fee allocation."""
    import csv
    import io

    from backend.database import local_today
    from backend.models import allocate_centavos

    assert allocate_centavos(10.00, [10.00, 10.00, 10.00]) == [3.33, 3.33, 3.34]
    assert allocate_centavos(0.0, [10.00, 20.00]) == [0.0, 0.0]

    today = local_today()
    with TestClient(app) as client:
        client.patch("/api/stores/carrefour/rules", json={"base_delivery_fee": 10.00})
        pids: list[int] = []
        for idx in range(1, 4):
            prod = client.post(
                "/api/watchlist/pin",
                json={
                    "name": f"Item {idx}",
                    "category": "Mercearia & Grãos",
                    "unit_type": "un",
                    "sku": {
                        "store_slug": "carrefour",
                        "sku_id": f"crf-item-{idx}",
                        "title": f"Item {idx} 1un",
                        "in_stock": True,
                        "price": 10.00,
                        "unit_price": 10.00,
                        "unit_type": "un",
                        "in_store_now": True,
                        "scraped_date": today,
                    },
                },
            ).json()
            pids.append(prod["id"])

        # Add higher-priced Supernosso option on item 1 so split vs best_single can also be tested
        client.post(
            "/api/watchlist/pin",
            json={
                "product_id": pids[0],
                "sku": {
                    "store_slug": "supernosso",
                    "sku_id": "sn-item-1",
                    "title": "Item 1 1un",
                    "in_stock": True,
                    "price": 13.00,
                    "unit_price": 13.00,
                    "unit_type": "un",
                    "in_store_now": True,
                    "scraped_date": today,
                },
            },
        )

        resp = client.post(
            "/api/cart/export-csv",
            json={
                "items": [{"product_id": pid, "quantity": 1} for pid in pids],
                "fulfillment_mode": "delivery",
                "strategy": "optimal_split",
            },
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/csv; charset=utf-8")
        assert resp.headers["content-disposition"] == f'attachment; filename="bh-grocery-scout-{today}.csv"'
        assert resp.content.startswith(b"\xef\xbb\xbf")

        text = resp.content.decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(text)))
        assert rows[0] == [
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
        data_rows = rows[1:]
        assert len(data_rows) == 3
        assert [r[10] for r in data_rows] == ["3.33", "3.33", "3.34"]
        assert [r[11] for r in data_rows] == ["13.33", "13.33", "13.34"]
        assert sum(float(r[10]) for r in data_rows) == pytest.approx(10.00)
        assert sum(float(r[11]) for r in data_rows) == pytest.approx(40.00)
        assert data_rows[0][0] == today
        assert data_rows[0][2] == "delivery"
        assert data_rows[0][3] == "Mercearia & Grãos"

        # Multi-store split export with savings allocation & best_single_store zero savings
        client.patch("/api/stores/carrefour/rules", json={"base_delivery_fee": 0.0})
        client.post(
            "/api/watchlist/pin",
            json={
                "product_id": pids[1],
                "sku": {
                    "store_slug": "supernosso",
                    "sku_id": "sn-item-2",
                    "title": "Item 2 1un",
                    "in_stock": True,
                    "price": 7.00,
                    "unit_price": 7.00,
                    "unit_type": "un",
                    "in_store_now": True,
                    "scraped_date": today,
                },
            },
        )
        split_csv = client.post(
            "/api/cart/export-csv",
            json={
                "items": [{"product_id": pids[0], "quantity": 1}, {"product_id": pids[1], "quantity": 1}],
                "fulfillment_mode": "delivery",
                "strategy": "optimal_split",
            },
        )
        assert split_csv.status_code == 200
        split_rows = list(csv.reader(io.StringIO(split_csv.content.decode("utf-8-sig"))))[1:]
        assert len(split_rows) == 2
        assert round(sum(float(r[12]) for r in split_rows), 2) == pytest.approx(3.00)

        single_csv = client.post(
            "/api/cart/export-csv",
            json={
                "items": [{"product_id": pids[0], "quantity": 1}, {"product_id": pids[1], "quantity": 1}],
                "fulfillment_mode": "delivery",
                "strategy": "best_single_store",
            },
        )
        assert single_csv.status_code == 200
        single_rows = list(csv.reader(io.StringIO(single_csv.content.decode("utf-8-sig"))))[1:]
        assert all(r[12] == "0.00" for r in single_rows)

        # Unknown product_id -> 404
        assert (
            client.post(
                "/api/cart/export-csv",
                json={"items": [{"product_id": 99999, "quantity": 1}]},
            ).status_code
            == 404
        )


def test_nominatim_auto_geocoding_on_put_settings() -> None:
    """PUT /api/settings auto-geocodes home_address via Nominatim when coords omitted, with fallback."""
    calls: list[httpx.Request] = []
    mode = {"behavior": "ok"}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if mode["behavior"] == "ok":
            return httpx.Response(
                200,
                json=[{"lat": "-19.9245", "lon": "-43.9352"}],
            )
        if mode["behavior"] == "empty":
            return httpx.Response(200, json=[])
        if mode["behavior"] == "error_500":
            return httpx.Response(500, text="upstream error")
        raise httpx.ConnectError("offline", request=request)

    with TestClient(app) as client:
        orig_client = app.state.http_client
        app.state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            # 1) New home_address without coords -> Nominatim updates lat/lng
            res1 = client.put(
                "/api/settings",
                json={"home_address": "Av. Afonso Pena, 1500, Belo Horizonte - MG"},
            )
            assert res1.status_code == 200
            d1 = res1.json()
            assert d1["home_lat"] == pytest.approx(-19.9245)
            assert d1["home_lng"] == pytest.approx(-43.9352)
            assert len(calls) == 1
            assert "nominatim.openstreetmap.org/search" in str(calls[0].url)

            # 2) Nominatim empty / 500 / network error -> graceful fallback to existing coords
            for err_mode, addr in (
                ("empty", "Rua Vazia, 10, BH"),
                ("error_500", "Rua Erro 500, 20, BH"),
                ("connect_error", "Rua Offline, 30, BH"),
            ):
                mode["behavior"] = err_mode
                res_err = client.put("/api/settings", json={"home_address": addr})
                assert res_err.status_code == 200
                assert res_err.json()["home_address"] == addr
                assert res_err.json()["home_lat"] == pytest.approx(-19.9245)
                assert res_err.json()["home_lng"] == pytest.approx(-43.9352)

            # 3) Explicit home_lat/home_lng skips Nominatim (0 additional requests)
            calls_before = len(calls)
            res_explicit = client.put(
                "/api/settings",
                json={
                    "home_address": "Rua Explicit, 40, BH",
                    "home_lat": -19.9367,
                    "home_lng": -43.9347,
                },
            )
            assert res_explicit.status_code == 200
            assert len(calls) == calls_before
            assert res_explicit.json()["home_lat"] == pytest.approx(-19.9367)
            assert res_explicit.json()["home_lng"] == pytest.approx(-43.9347)
        finally:
            app.state.http_client = orig_client


def test_directions_url_uses_encoded_origin_address() -> None:
    """build_directions_url and API travel endpoints encode origin_address and fall back to coords."""
    from backend.models import build_directions_url

    encoded = build_directions_url(
        -19.8634,
        -43.9667,
        -19.8654,
        -43.9632,
        origin_address="R. Barão de Nepomuceno, 38, Belo Horizonte - MG",
    )
    assert (
        encoded
        == "https://www.google.com/maps/dir/?api=1&origin=R.%20Bar%C3%A3o%20de%20Nepomuceno%2C%2038%2C%20Belo%20Horizonte%20-%20MG&destination=-19.8654,-43.9632&travelmode=driving"
    )
    fallback = build_directions_url(
        -19.8634,
        -43.9667,
        -19.8654,
        -43.9632,
        origin_address="   ",
    )
    assert (
        fallback
        == "https://www.google.com/maps/dir/?api=1&origin=-19.8634,-43.9667&destination=-19.8654,-43.9632&travelmode=driving"
    )
