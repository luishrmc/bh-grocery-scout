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
        by_slug = {s["slug"]: s for s in stores}
        assert set(by_slug) == {"carrefour", "supernosso", "atacadao", "apoio"}
        assert by_slug["atacadao"]["base_url"] == "https://www.atacadao.com.br"
        assert by_slug["apoio"]["base_url"] == "https://www.apoioentrega.com"


def test_init_db_idempotently_seeds_new_stores_on_existing_db(isolated_db_path: Path) -> None:
    init_db()
    with get_db() as conn:
        # Simulate a legacy 2-store database with an existing product
        conn.execute("DELETE FROM stores WHERE slug IN ('atacadao', 'apoio')")
        product = create_product(conn, name="Arroz 5kg", target_query="arroz 5kg", unit_type="kg")
        legacy_ids = {s["slug"]: s["id"] for s in list_stores(conn)}
        assert set(legacy_ids) == {"carrefour", "supernosso"}

    init_db()
    with get_db() as conn:
        stores = {s["slug"]: s for s in list_stores(conn)}
        assert set(stores) == {"carrefour", "supernosso", "atacadao", "apoio"}
        assert stores["carrefour"]["id"] == legacy_ids["carrefour"]
        assert stores["supernosso"]["id"] == legacy_ids["supernosso"]
        products = list_watchlist(conn)
        assert [p["id"] for p in products] == [product["id"]]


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


def test_migrate_price_history_shelf_presence_and_atomic_upsert(tmp_path) -> None:
    legacy_db = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.executescript(
        """
        CREATE TABLE stores (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            base_url TEXT NOT NULL,
            adapter_type TEXT NOT NULL
        );
        CREATE TABLE store_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            store_id INTEGER NOT NULL UNIQUE REFERENCES stores(id) ON DELETE CASCADE,
            cep TEXT NOT NULL,
            pickup_point_id TEXT,
            pickup_branch_name TEXT,
            seller_id TEXT NOT NULL DEFAULT '1',
            sales_channel TEXT NOT NULL DEFAULT '1',
            region_id TEXT,
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            target_query TEXT NOT NULL,
            unit_type TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE sku_links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
            store_id INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
            sku_id TEXT NOT NULL,
            seller_id TEXT NOT NULL DEFAULT '1',
            title TEXT NOT NULL,
            public_url TEXT,
            measurement_unit TEXT,
            unit_multiplier REAL NOT NULL DEFAULT 1.0,
            UNIQUE(store_id, sku_id)
        );
        CREATE TABLE price_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sku_link_id INTEGER NOT NULL REFERENCES sku_links(id) ON DELETE CASCADE,
            scraped_date TEXT NOT NULL,
            in_stock INTEGER NOT NULL CHECK (in_stock IN (0, 1)),
            price REAL,
            list_price REAL,
            unit_price REAL,
            unit_type TEXT,
            wholesale_price REAL,
            wholesale_min_qty INTEGER,
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(sku_link_id, scraped_date)
        );
        """
    )
    conn.commit()
    conn.close()

    # init_db must idempotently add shipping_estimate and in_store_now
    init_db(legacy_db)
    init_db(legacy_db)

    with get_db(legacy_db) as db:
        cols = {
            row["name"]
            for row in db.execute("PRAGMA table_info(price_history)").fetchall()
        }
        assert "shipping_estimate" in cols
        assert "in_store_now" in cols

        product = create_product(db, name="Arroz 5kg", target_query="arroz 5kg", unit_type="kg")
        sku = link_sku(
            db,
            product_id=product["id"],
            store_slug="carrefour",
            sku_id="sku-1",
            title="Arroz 5kg",
        )
        upsert_price_history(
            db,
            sku_link_id=sku["id"],
            scraped_date="2026-12-12",
            in_stock=True,
            price=22.0,
            shipping_estimate="2bd",
            in_store_now=False,
        )
        upsert_price_history(
            db,
            sku_link_id=sku["id"],
            scraped_date="2026-12-12",
            in_stock=True,
            price=20.0,
            shipping_estimate="2h",
            in_store_now=True,
        )
        # Higher price must not overwrite lower price or its shelf status
        upsert_price_history(
            db,
            sku_link_id=sku["id"],
            scraped_date="2026-12-12",
            in_stock=True,
            price=25.0,
            shipping_estimate="3bd",
            in_store_now=False,
        )
        row = db.execute(
            "SELECT price, shipping_estimate, in_store_now FROM price_history WHERE sku_link_id = ?",
            (sku["id"],),
        ).fetchone()
        assert row["price"] == 20.0
        assert row["shipping_estimate"] == "2h"
        assert row["in_store_now"] == 1


def test_get_watchlist_compare_ignores_prices_older_than_window() -> None:
    from datetime import date, timedelta

    from backend.database import get_watchlist_compare

    init_db()
    today = date.fromisoformat(local_today())
    old_date = (today - timedelta(days=45)).isoformat()
    recent_date = (today - timedelta(days=5)).isoformat()
    today_str = today.isoformat()

    with get_db() as conn:
        product = create_product(conn, name="Cafe 500g", target_query="cafe 500g", unit_type="kg")
        sku = link_sku(
            conn,
            product_id=product["id"],
            store_slug="carrefour",
            sku_id="cafe-500",
            title="Cafe 500g",
        )
        # 45 days ago was cheaper, must be ignored for 30d window
        upsert_price_history(
            conn,
            sku_link_id=sku["id"],
            scraped_date=old_date,
            in_stock=True,
            price=10.0,
            unit_price=20.0,
            unit_type="kg",
        )
        upsert_price_history(
            conn,
            sku_link_id=sku["id"],
            scraped_date=recent_date,
            in_stock=True,
            price=18.0,
            unit_price=36.0,
            unit_type="kg",
        )
        upsert_price_history(
            conn,
            sku_link_id=sku["id"],
            scraped_date=today_str,
            in_stock=True,
            price=16.0,
            unit_price=32.0,
            unit_type="kg",
            shipping_estimate="2h",
            in_store_now=True,
        )
        compare = get_watchlist_compare(conn, days=30)

    assert len(compare["products"]) == 1
    offer = compare["products"][0]["offers"][0]
    assert offer["min_30d_price"] == 16.0
    assert offer["is_30d_low"] is True
    assert offer["in_store_now"] is True


def test_store_sessions_location_migration_and_compare_join(tmp_path) -> None:
    import sqlite3

    from backend.database import get_watchlist_compare

    legacy_db = tmp_path / "legacy_sessions.db"
    conn = sqlite3.connect(legacy_db)
    conn.executescript(
        """
        CREATE TABLE stores (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            base_url TEXT NOT NULL,
            adapter_type TEXT NOT NULL DEFAULT 'vtex',
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE store_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            store_id INTEGER NOT NULL UNIQUE REFERENCES stores(id) ON DELETE CASCADE,
            cep TEXT NOT NULL,
            pickup_point_id TEXT,
            pickup_branch_name TEXT,
            seller_id TEXT NOT NULL DEFAULT '1',
            sales_channel TEXT NOT NULL DEFAULT '1',
            region_id TEXT,
            cookies_json TEXT NOT NULL DEFAULT '{}',
            user_agent TEXT,
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        INSERT INTO stores (id, slug, name, base_url, adapter_type)
        VALUES (1, 'carrefour', 'Carrefour', 'https://carrefourbrfood.vtexcommercestable.com.br', 'vtex');
        INSERT INTO store_sessions (store_id, cep, pickup_point_id, pickup_branch_name)
        VALUES (1, '31270110', 'pp-1', 'HIPERMERCADO PAMPULHA');
        """
    )
    conn.commit()
    conn.close()

    init_db(legacy_db)
    init_db(legacy_db)

    with get_db(legacy_db) as db:
        cols = {
            row["name"]
            for row in db.execute("PRAGMA table_info(store_sessions)").fetchall()
        }
        assert {
            "branch_address",
            "branch_neighborhood",
            "latitude",
            "longitude",
            "maps_url",
        } <= cols

        sessions = list_store_sessions(db)
        assert len(sessions) == 1
        assert sessions[0]["pickup_branch_name"] == "HIPERMERCADO PAMPULHA"
        assert sessions[0]["maps_url"] is None

        updated = upsert_store_session(
            db,
            store_slug="carrefour",
            cep="31270110",
            pickup_point_id="pp-1",
            pickup_branch_name="HIPERMERCADO PAMPULHA",
            branch_address="Av. Carlos Luz, 4000, Pampulha, Belo Horizonte/MG",
            branch_neighborhood="Pampulha",
            latitude=-19.8654,
            longitude=-43.9632,
        )
        assert updated["branch_address"] == "Av. Carlos Luz, 4000, Pampulha, Belo Horizonte/MG"
        assert updated["branch_neighborhood"] == "Pampulha"
        assert updated["latitude"] == -19.8654
        assert updated["longitude"] == -43.9632
        assert (
            updated["maps_url"]
            == "https://www.google.com/maps/search/?api=1&query=-19.8654,-43.9632"
        )

        product = create_product(db, name="Arroz 5kg", target_query="arroz 5kg", unit_type="kg")
        sku = link_sku(
            db,
            product_id=product["id"],
            store_slug="carrefour",
            sku_id="sku-1",
            title="Arroz 5kg",
        )
        upsert_price_history(
            db,
            sku_link_id=sku["id"],
            scraped_date=local_today(),
            in_stock=True,
            price=20.0,
            unit_price=4.0,
            unit_type="kg",
        )
        compare = get_watchlist_compare(db, days=30)
        offer = compare["products"][0]["offers"][0]
        assert offer["branch_address"] == "Av. Carlos Luz, 4000, Pampulha, Belo Horizonte/MG"
        assert offer["branch_neighborhood"] == "Pampulha"
        assert offer["latitude"] == -19.8654
        assert offer["longitude"] == -43.9632
        assert (
            offer["maps_url"]
            == "https://www.google.com/maps/search/?api=1&query=-19.8654,-43.9632"
        )


def test_init_db_creates_composite_indexes_on_fresh_and_legacy_dbs(
    isolated_db_path: Path,
) -> None:
    def _index_columns(conn: sqlite3.Connection, table: str) -> dict[str, list[str]]:
        indexes: dict[str, list[str]] = {}
        for row in conn.execute(f"PRAGMA index_list('{table}')").fetchall():
            idx_name = str(row["name"])
            cols = [
                str(c["name"])
                for c in conn.execute(f"PRAGMA index_info('{idx_name}')").fetchall()
            ]
            indexes[idx_name] = cols
        return indexes

    init_db()
    with get_db() as conn:
        sku_indexes = _index_columns(conn, "sku_links")
        ph_indexes = _index_columns(conn, "price_history")
        assert sku_indexes["idx_sku_links_product_id"] == ["product_id"]
        assert sku_indexes["idx_sku_links_product_store"] == ["product_id", "store_id"]
        assert ph_indexes["idx_price_history_sku_date"] == ["sku_link_id", "scraped_date"]
        assert ph_indexes["idx_price_history_sku_stock_date"] == [
            "sku_link_id",
            "in_stock",
            "scraped_date",
        ]

        # Simulate legacy DB lacking the new composite indexes
        conn.execute("DROP INDEX idx_sku_links_product_store")
        conn.execute("DROP INDEX idx_price_history_sku_stock_date")

    init_db()
    with get_db() as conn:
        sku_indexes = _index_columns(conn, "sku_links")
        ph_indexes = _index_columns(conn, "price_history")
        assert sku_indexes["idx_sku_links_product_store"] == ["product_id", "store_id"]
        assert ph_indexes["idx_price_history_sku_stock_date"] == [
            "sku_link_id",
            "in_stock",
            "scraped_date",
        ]
