"""Tests for SQLite schema, WAL/PRAGMA lifecycle, and atomic lowest-price upserts."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from backend.database import (
    create_product,
    delete_product,
    get_db,
    get_db_path,
    init_db,
    link_sku,
    list_store_sessions,
    list_stores,
    list_watchlist,
    local_today,
    upsert_price_history,
    upsert_store_session,
)


def test_db_path_uses_env_and_creates_parent(isolated_db_path: Path) -> None:
    resolved = get_db_path()
    assert resolved == isolated_db_path
    assert resolved.parent.exists()


def test_init_db_sets_pragmas_and_seeds_stores(isolated_db_path: Path) -> None:
    init_db()
    with get_db() as conn:
        fk = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        jm = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        bt = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
        assert fk == 1
        assert str(jm).lower() == "wal"
        assert bt == 5000

        stores = list_stores(conn)
        slugs = {s["slug"] for s in stores}
        assert {"carrefour", "supernosso"} <= slugs


def test_foreign_key_enforcement_and_cascade_delete() -> None:
    init_db()
    with get_db() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO sku_links (product_id, store_id, sku_id, title)
                VALUES (9999, 1, 'sku-missing-prod', 'Invalid')
                """
            )

        product = create_product(conn, name="Arroz 5kg", target_query="arroz 5kg", unit_type="kg")
        sku = link_sku(
            conn,
            product_id=product["id"],
            store_slug="carrefour",
            sku_id="328832260",
            title="ARROZ TP 1 PATOSUL 5KG",
            public_url="https://mercado.carrefour.com.br/arroz-tp-1-patosul-5kg-4029445/p",
        )
        upsert_price_history(
            conn,
            sku_link_id=sku["id"],
            scraped_date="2026-12-12",
            in_stock=True,
            price=19.98,
            unit_price=4.0,
            unit_type="kg",
        )
        assert delete_product(conn, product["id"]) is True
        remaining_links = conn.execute("SELECT COUNT(*) FROM sku_links").fetchone()[0]
        remaining_prices = conn.execute("SELECT COUNT(*) FROM price_history").fetchone()[0]
        assert remaining_links == 0
        assert remaining_prices == 0


def test_atomic_lowest_price_upsert_and_out_of_stock_non_overwrite() -> None:
    init_db()
    with get_db() as conn:
        product = create_product(conn, name="Arroz 5kg", target_query="arroz 5kg", unit_type="kg")
        sku = link_sku(
            conn,
            product_id=product["id"],
            store_slug="supernosso",
            sku_id="1001",
            title="Arroz Branco 5kg",
        )
        day = "2026-12-12"

        # 1. Initial out-of-stock record
        upsert_price_history(conn, sku_link_id=sku["id"], scraped_date=day, in_stock=False)
        row = conn.execute(
            "SELECT * FROM price_history WHERE sku_link_id = ? AND scraped_date = ?",
            (sku["id"], day),
        ).fetchone()
        assert row["in_stock"] == 0
        assert row["price"] is None

        # 2. In-stock record overwrites out-of-stock
        upsert_price_history(
            conn,
            sku_link_id=sku["id"],
            scraped_date=day,
            in_stock=True,
            price=24.90,
            list_price=28.90,
            unit_price=4.98,
            unit_type="kg",
            wholesale_price=22.90,
            wholesale_min_qty=3,
        )
        row = conn.execute(
            "SELECT * FROM price_history WHERE sku_link_id = ? AND scraped_date = ?",
            (sku["id"], day),
        ).fetchone()
        assert row["in_stock"] == 1
        assert row["price"] == 24.90
        assert row["unit_price"] == 4.98
        assert row["wholesale_price"] == 22.90
        assert row["wholesale_min_qty"] == 3

        # 3. Higher intra-day price does NOT overwrite lower price
        upsert_price_history(
            conn,
            sku_link_id=sku["id"],
            scraped_date=day,
            in_stock=True,
            price=26.50,
            unit_price=5.30,
            unit_type="kg",
            wholesale_price=25.00,
            wholesale_min_qty=3,
        )
        row = conn.execute(
            "SELECT * FROM price_history WHERE sku_link_id = ? AND scraped_date = ?",
            (sku["id"], day),
        ).fetchone()
        assert row["price"] == 24.90
        assert row["unit_price"] == 4.98
        assert row["wholesale_price"] == 22.90

        # 4. Out-of-stock later same day does NOT overwrite in-stock
        upsert_price_history(conn, sku_link_id=sku["id"], scraped_date=day, in_stock=False)
        row = conn.execute(
            "SELECT * FROM price_history WHERE sku_link_id = ? AND scraped_date = ?",
            (sku["id"], day),
        ).fetchone()
        assert row["in_stock"] == 1
        assert row["price"] == 24.90

        # 5. Lower intra-day price DOES overwrite all price fields atomically
        upsert_price_history(
            conn,
            sku_link_id=sku["id"],
            scraped_date=day,
            in_stock=True,
            price=21.50,
            list_price=28.90,
            unit_price=4.30,
            unit_type="kg",
            wholesale_price=19.90,
            wholesale_min_qty=6,
        )
        row = conn.execute(
            "SELECT * FROM price_history WHERE sku_link_id = ? AND scraped_date = ?",
            (sku["id"], day),
        ).fetchone()
        assert row["price"] == 21.50
        assert row["unit_price"] == 4.30
        assert row["wholesale_price"] == 19.90
        assert row["wholesale_min_qty"] == 6


def test_local_today_uses_sao_paulo_timezone() -> None:
    # 2026-12-13 01:30 UTC is 2026-12-12 22:30 in America/Sao_Paulo (UTC-3)
    utc_dt = datetime(2026, 12, 13, 1, 30, tzinfo=timezone.utc)
    assert local_today(utc_dt) == "2026-12-12"


def test_store_sessions_and_watchlist_helpers() -> None:
    init_db()
    with get_db() as conn:
        session = upsert_store_session(
            conn,
            store_slug="carrefour",
            cep="31270110",
            pickup_point_id="carrefourbrfood161_carrefourbrfood161-161_2",
            pickup_branch_name="HIPERMERCADO PAMPULHA",
            seller_id="1",
            sales_channel="2",
            region_id="v2.BHREGION",
        )
        assert session["store_slug"] == "carrefour"
        assert session["pickup_branch_name"] == "HIPERMERCADO PAMPULHA"
        sessions = list_store_sessions(conn)
        assert len(sessions) == 1

        product = create_product(conn, name="Arroz 5kg", target_query="arroz 5kg", unit_type="kg")
        sku = link_sku(
            conn,
            product_id=product["id"],
            store_slug="carrefour",
            sku_id="328832260",
            title="ARROZ TP 1 PATOSUL 5KG",
            public_url="https://mercado.carrefour.com.br/arroz-tp-1-patosul-5kg-4029445/p",
        )
        upsert_price_history(
            conn,
            sku_link_id=sku["id"],
            scraped_date="2026-12-12",
            in_stock=True,
            price=19.98,
            unit_price=4.0,
            unit_type="kg",
        )
        watchlist = list_watchlist(conn)
        assert len(watchlist) == 1
        assert watchlist[0]["sku_links"][0]["latest_price"]["price"] == 19.98
