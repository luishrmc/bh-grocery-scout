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
    assert slugs == ["carrefour", "supernosso"]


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
