"""Tests for SQLite schema, WAL/PRAGMA lifecycle, and atomic lowest-price upserts."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from backend.database import (
    DEFAULT_GROCERY_CATEGORY,
    create_grocery_list_item,
    create_product,
    delete_grocery_list_item,
    delete_product,
    get_db,
    get_db_path,
    get_grocery_list_item,
    get_product_history,
    get_watchlist_compare,
    init_db,
    link_sku,
    list_grocery_list,
    list_store_sessions,
    list_stores,
    list_watchlist,
    local_today,
    pin_watchlist_sku,
    update_grocery_list_item,
    update_product,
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


def test_expand_contract_products_category_and_grocery_list_schema(
    tmp_path: Path,
) -> None:
    """S1C-5: Fresh and legacy DBs add products.category and grocery_list with idx_grocery_list_category."""
    # 1. Fresh DB checks
    init_db()
    with get_db() as conn:
        prod_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(products)").fetchall()
        }
        assert "category" in prod_cols

        gl_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(grocery_list)").fetchall()
        }
        assert {
            "id",
            "name",
            "category",
            "quantity",
            "product_id",
            "checked",
            "notes",
            "created_at",
            "updated_at",
        } <= gl_cols

        gl_indexes = {
            str(row["name"]): [
                str(c["name"])
                for c in conn.execute(f"PRAGMA index_info('{row['name']}')").fetchall()
            ]
            for row in conn.execute("PRAGMA index_list('grocery_list')").fetchall()
        }
        assert gl_indexes["idx_grocery_list_category"] == ["category", "checked", "id"]

    # 2. Legacy pre-S1C-5 DB upgrade (no products.category, no grocery_list)
    legacy_db = tmp_path / "legacy_s1c5.db"
    raw_conn = sqlite3.connect(str(legacy_db))
    raw_conn.executescript(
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
            branch_address TEXT,
            branch_neighborhood TEXT,
            latitude REAL,
            longitude REAL,
            maps_url TEXT,
            seller_id TEXT NOT NULL DEFAULT '1',
            sales_channel TEXT NOT NULL DEFAULT '1',
            region_id TEXT,
            cookies_json TEXT NOT NULL DEFAULT '{}',
            user_agent TEXT,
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
            shipping_estimate TEXT,
            in_store_now INTEGER NOT NULL DEFAULT 0 CHECK (in_store_now IN (0, 1)),
            price REAL,
            list_price REAL,
            unit_price REAL,
            unit_type TEXT,
            wholesale_price REAL,
            wholesale_min_qty INTEGER,
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(sku_link_id, scraped_date)
        );
        INSERT INTO products (id, name, target_query, unit_type)
        VALUES (1, 'Arroz Legacy 5kg', 'arroz 5kg', 'kg');
        """
    )
    raw_conn.commit()
    raw_conn.close()

    # Run init_db twice for idempotency
    init_db(legacy_db)
    init_db(legacy_db)

    with get_db(legacy_db) as db:
        prod_cols = {
            row["name"]
            for row in db.execute("PRAGMA table_info(products)").fetchall()
        }
        assert "category" in prod_cols
        legacy_prod = db.execute("SELECT * FROM products WHERE id = 1").fetchone()
        assert legacy_prod is not None
        assert legacy_prod["name"] == "Arroz Legacy 5kg"
        assert legacy_prod["category"] is None

        item = create_grocery_list_item(
            db,
            name="Arroz Legacy 5kg",
            product_id=1,
            quantity=2,
        )
        assert item["category"] == DEFAULT_GROCERY_CATEGORY
        assert item["product_id"] == 1
        assert item["product_name"] == "Arroz Legacy 5kg"
        assert item["checked"] is False


def test_grocery_list_category_inheritance_crud_and_on_delete_set_null() -> None:
    """S1C-5: Grocery list inherits product category, supports partial updates, and sets product_id NULL on delete."""
    init_db()
    with get_db() as conn:
        bebida = create_product(
            conn,
            name="Café Torrado 500g",
            target_query="cafe 500g",
            unit_type="kg",
            category="Padaria & Matinais",
        )
        # 1. Linked item inherits product.category when category is omitted
        linked_item = create_grocery_list_item(
            conn,
            name="Café da manhã",
            product_id=bebida["id"],
            quantity=2,
            notes="Torra média",
        )
        assert linked_item["category"] == "Padaria & Matinais"
        assert linked_item["product_name"] == "Café Torrado 500g"
        assert linked_item["product_target_query"] == "cafe 500g"
        assert linked_item["notes"] == "Torra média"

        # 2. Unlinked item defaults to Mercearia & Grãos
        unlinked_item = create_grocery_list_item(conn, name="Sal Refinado")
        assert unlinked_item["category"] == "Mercearia & Grãos"
        assert unlinked_item["product_id"] is None
        assert unlinked_item["checked"] is False

        # 3. Unknown product_id raises ValueError
        with pytest.raises(ValueError, match="not found"):
            create_grocery_list_item(conn, name="Inexistente", product_id=99999)

        # 4. Update item checked & quantity; ordering places unchecked before checked
        updated = update_grocery_list_item(
            conn,
            linked_item["id"],
            fields_set={"checked", "quantity", "notes"},
            checked=True,
            quantity=3,
            notes=None,
        )
        assert updated is not None
        assert updated["checked"] is True
        assert updated["quantity"] == 3
        assert updated["notes"] is None

        items = list_grocery_list(conn)
        assert [i["id"] for i in items] == [unlinked_item["id"], linked_item["id"]]

        # 5. Deleting linked product sets grocery_list.product_id = NULL without deleting item
        assert delete_product(conn, bebida["id"]) is True
        surviving = get_grocery_list_item(conn, linked_item["id"])
        assert surviving is not None
        assert surviving["product_id"] is None
        assert surviving["product_name"] is None
        assert surviving["product_target_query"] is None
        assert surviving["category"] == "Padaria & Matinais"

        assert delete_grocery_list_item(conn, unlinked_item["id"]) is True
        assert delete_grocery_list_item(conn, unlinked_item["id"]) is False


def test_product_update_pin_category_and_analytics_propagation() -> None:
    """S1C-5: update_product, pin_watchlist_sku category rules, compare, and history propagation."""
    init_db()
    with get_db() as conn:
        # 1. Pin new SKU with category
        pinned = pin_watchlist_sku(
            conn,
            product_id=None,
            name="Detergente Neutro 500ml",
            target_query="detergente neutro",
            unit_type="L",
            category="Limpeza",
            sku_data={
                "store_slug": "carrefour",
                "sku_id": "det-1",
                "title": "Detergente Neutro 500ml",
                "in_stock": True,
                "price": 2.99,
                "unit_price": 5.98,
                "unit_type": "L",
                "scraped_date": local_today(),
            },
        )
        assert pinned["category"] == "Limpeza"

        # 2. Attaching a second SKU with another category must NOT overwrite existing category
        pinned_again = pin_watchlist_sku(
            conn,
            product_id=pinned["id"],
            name=None,
            target_query=None,
            unit_type=None,
            category="Mercearia & Grãos",
            sku_data={
                "store_slug": "supernosso",
                "sku_id": "det-2",
                "title": "Detergente Neutro 500ml",
            },
        )
        assert pinned_again["category"] == "Limpeza"

        # 3. Product with NULL category gets filled when pinning with category
        uncat = create_product(conn, name="Sabonete", target_query="sabonete")
        assert uncat["category"] is None
        filled = pin_watchlist_sku(
            conn,
            product_id=uncat["id"],
            name=None,
            target_query=None,
            unit_type=None,
            category="Higiene & Perfumaria",
            sku_data={
                "store_slug": "carrefour",
                "sku_id": "sab-1",
                "title": "Sabonete 90g",
            },
        )
        assert filled["category"] == "Higiene & Perfumaria"

        # 4. update_product updates and clears category; returns None on unknown id
        patched = update_product(
            conn,
            pinned["id"],
            fields_set={"name", "category"},
            name="Detergente Ypê 500ml",
            category="Bebidas",
        )
        assert patched is not None
        assert patched["name"] == "Detergente Ypê 500ml"
        assert patched["category"] == "Bebidas"

        compare = get_watchlist_compare(conn, days=30)
        by_id = {p["product_id"]: p for p in compare["products"]}
        assert by_id[pinned["id"]]["category"] == "Bebidas"
        assert by_id[uncat["id"]]["category"] == "Higiene & Perfumaria"

        history = get_product_history(conn, pinned["id"], days=30)
        assert history is not None
        assert history["category"] == "Bebidas"

        cleared = update_product(
            conn,
            pinned["id"],
            fields_set={"category"},
            category=None,
        )
        assert cleared is not None
        assert cleared["category"] is None
        assert update_product(conn, 99999, fields_set={"name"}, name="Nope") is None


def test_user_settings_singleton_seed_and_upsert(isolated_db_path: Path) -> None:
    """S1C-6: init_db() seeds singleton user_settings (id=1) and upsert_user_settings updates in place."""
    from backend.database import get_user_settings, upsert_user_settings

    init_db()
    with get_db() as conn:
        defaults = get_user_settings(conn)
        assert defaults["id"] == 1
        assert defaults["home_address"] == "R. Barão de Nepomuceno, 38, Belo Horizonte - MG"
        assert defaults["cep"] == "31270110"
        assert defaults["home_lat"] == pytest.approx(-19.8634)
        assert defaults["home_lng"] == pytest.approx(-43.9667)

        updated = upsert_user_settings(
            conn,
            home_address="Av. Afonso Pena, 1500, Belo Horizonte - MG",
            cep="30130005",
            home_lat=-19.9245,
            home_lng=-43.9352,
        )
        assert updated["id"] == 1
        assert updated["home_address"] == "Av. Afonso Pena, 1500, Belo Horizonte - MG"
        assert updated["cep"] == "30130005"
        assert updated["home_lat"] == pytest.approx(-19.9245)
        assert updated["home_lng"] == pytest.approx(-43.9352)

        row_count = conn.execute("SELECT COUNT(*) FROM user_settings").fetchone()[0]
        assert row_count == 1


def test_init_db_migrates_legacy_stores_source_type_and_user_settings(tmp_path: Path) -> None:
    """S1C-6: Legacy DB without stores.source_type or user_settings upgrades idempotently preserving rows."""
    legacy_db = tmp_path / "legacy_s1c5.db"
    raw_conn = sqlite3.connect(legacy_db)
    raw_conn.executescript(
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
            branch_address TEXT,
            branch_neighborhood TEXT,
            latitude REAL,
            longitude REAL,
            maps_url TEXT,
            seller_id TEXT NOT NULL DEFAULT '1',
            sales_channel TEXT NOT NULL DEFAULT '1',
            region_id TEXT,
            cookies_json TEXT NOT NULL DEFAULT '{}',
            user_agent TEXT,
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            target_query TEXT NOT NULL,
            unit_type TEXT,
            category TEXT,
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
            shipping_estimate TEXT,
            in_store_now INTEGER NOT NULL DEFAULT 0 CHECK (in_store_now IN (0, 1)),
            price REAL,
            list_price REAL,
            unit_price REAL,
            unit_type TEXT,
            wholesale_price REAL,
            wholesale_min_qty INTEGER,
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(sku_link_id, scraped_date)
        );
        INSERT INTO stores (id, slug, name, base_url, adapter_type)
        VALUES (1, 'carrefour', 'Carrefour', 'https://carrefourbrfood.vtexcommercestable.com.br', 'vtex');
        INSERT INTO products (id, name, target_query, unit_type, category)
        VALUES (1, 'Arroz Legacy 5kg', 'arroz 5kg', 'kg', 'Mercearia & Grãos');
        INSERT INTO sku_links (id, product_id, store_id, sku_id, title)
        VALUES (1, 1, 1, 'crf-legacy', 'Arroz Legacy 5kg');
        INSERT INTO price_history (sku_link_id, scraped_date, in_stock, in_store_now, price, unit_price, unit_type)
        VALUES (1, '2026-12-10', 1, 1, 22.50, 4.50, 'kg');
        """
    )
    raw_conn.commit()
    raw_conn.close()

    init_db(legacy_db)
    init_db(legacy_db)

    from backend.database import get_user_settings

    with get_db(legacy_db) as db:
        store_cols = {
            row["name"]
            for row in db.execute("PRAGMA table_info(stores)").fetchall()
        }
        assert "source_type" in store_cols

        stores = {s["slug"]: s for s in list_stores(db)}
        assert stores["carrefour"]["source_type"] == "vtex"
        assert {"carrefour", "supernosso", "atacadao", "apoio"} <= set(stores)

        watchlist = list_watchlist(db)
        assert len(watchlist) == 1
        assert watchlist[0]["sku_links"][0]["source_type"] == "vtex"
        assert watchlist[0]["sku_links"][0]["latest_price"]["price"] == 22.50

        settings = get_user_settings(db)
        assert settings["id"] == 1
        assert settings["cep"] == "31270110"


def test_create_manual_store_slug_generation_and_duplicate_checks(
    isolated_db_path: Path,
) -> None:
    """S1C-6: create_manual_store generates NFD slugs, deduplicates, and guards explicit duplicates."""
    from backend.database import DuplicateSlugError, create_manual_store

    init_db()
    with get_db() as conn:
        first = create_manual_store(
            conn,
            name="Sacolão do Zé (Pampulha)",
            branch_name="Unidade Ouro Preto",
            branch_address="Rua Conceição do Mato Dentro, 250",
            branch_neighborhood="Ouro Preto",
            cep="31310240",
            latitude=-19.8742,
            longitude=-43.9815,
        )
        assert first["store_slug"] == "sacolao-do-ze-pampulha"
        assert first["source_type"] == "manual"
        assert first["pickup_point_id"] == "manual:sacolao-do-ze-pampulha"
        assert first["pickup_branch_name"] == "Unidade Ouro Preto"
        assert first["branch_neighborhood"] == "Ouro Preto"
        assert first["maps_url"] == "https://www.google.com/maps/search/?api=1&query=-19.8742,-43.9815"

        second = create_manual_store(conn, name="Sacolão do Zé (Pampulha)", cep="31310240")
        assert second["store_slug"] == "sacolao-do-ze-pampulha-2"
        assert second["pickup_branch_name"] == "Sacolão do Zé (Pampulha)"

        with pytest.raises(DuplicateSlugError):
            create_manual_store(conn, name="Outro", slug="sacolao-do-ze-pampulha")

        with pytest.raises(ValueError, match="Invalid slug"):
            create_manual_store(conn, name="Inválida", slug="Bad Slug!")


def test_log_manual_price_upserts_and_compare_price_age_days(
    isolated_db_path: Path,
) -> None:
    """S1C-6: log_manual_price obeys ADR-003, supports replace_today, and populates price_age_days."""
    from datetime import date, timedelta

    from backend.database import create_manual_store, log_manual_price

    init_db()
    today = date.fromisoformat(local_today())
    today_str = today.isoformat()
    stale_15d = (today - timedelta(days=15)).isoformat()
    stale_45d = (today - timedelta(days=45)).isoformat()

    with get_db() as conn:
        create_manual_store(
            conn,
            name="Açougue Bom Corte",
            slug="bom-corte",
            cep="31270110",
            latitude=-19.862,
            longitude=-43.968,
        )

        with pytest.raises(LookupError):
            log_manual_price(conn, store_slug="nao-existe", product_name="Alcatra", price=39.9)
        with pytest.raises(ValueError, match="not a manual store"):
            log_manual_price(conn, store_slug="carrefour", product_name="Alcatra", price=39.9)

        created = log_manual_price(
            conn,
            store_slug="bom-corte",
            product_name="Banana Prata 1kg",
            category="Hortifrúti",
            price=6.99,
            unit_type="kg",
        )
        pid = int(created["id"])
        assert created["category"] == "Hortifrúti"
        assert len(created["sku_links"]) == 1
        link = created["sku_links"][0]
        assert link["source_type"] == "manual"
        assert link["sku_id"] == f"manual-bom-corte-p{pid}"
        assert link["latest_price"]["scraped_date"] == today_str
        assert link["latest_price"]["in_store_now"] == 1
        assert link["latest_price"]["price"] == pytest.approx(6.99)
        assert link["latest_price"]["unit_price"] == pytest.approx(6.99)
        assert link["latest_price"]["unit_type"] == "kg"

        # Higher intra-day price with replace_today=False keeps ADR-003 daily low
        kept = log_manual_price(
            conn,
            store_slug="bom-corte",
            product_id=pid,
            price=7.99,
            replace_today=False,
        )
        assert kept["sku_links"][0]["latest_price"]["price"] == pytest.approx(6.99)

        # Lower intra-day price replaces daily low
        lowered = log_manual_price(
            conn,
            store_slug="bom-corte",
            product_id=pid,
            price=5.49,
            replace_today=False,
        )
        assert lowered["sku_links"][0]["latest_price"]["price"] == pytest.approx(5.49)

        # Typo fix via replace_today=True overwrites even when higher, keeping single SKU series
        fixed = log_manual_price(
            conn,
            store_slug="bom-corte",
            product_id=pid,
            price=6.20,
            replace_today=True,
        )
        assert len(fixed["sku_links"]) == 1
        assert fixed["sku_links"][0]["latest_price"]["price"] == pytest.approx(6.20)

        hist = get_product_history(conn, pid, days=30)
        assert hist is not None
        assert len(hist["series"]) == 1
        assert hist["series"][0]["source_type"] == "manual"

        # Log 15-day-old and 45-day-old manual prices to test price_age_days beyond 14d & 30d window
        p_15 = log_manual_price(
            conn,
            store_slug="bom-corte",
            product_name="Patinho Moído 1kg",
            price=34.90,
            scraped_date=stale_15d,
        )
        p_45 = log_manual_price(
            conn,
            store_slug="bom-corte",
            product_name="Coxão Mole 1kg",
            price=39.90,
            scraped_date=stale_45d,
        )

        compare = get_watchlist_compare(conn, days=30)
        by_pid = {p["product_id"]: p for p in compare["products"]}
        assert by_pid[pid]["offers"][0]["source_type"] == "manual"
        assert by_pid[pid]["offers"][0]["price_age_days"] == 0
        assert by_pid[p_15["id"]]["offers"][0]["price_age_days"] == 15
        assert by_pid[p_45["id"]]["offers"][0]["price"] == pytest.approx(39.90)
        assert by_pid[p_45["id"]]["offers"][0]["price_age_days"] == 45


def test_pack_size_variance_and_best_unit_value(isolated_db_path: Path) -> None:
    """S1C-7: Detect pack-size variance (avoiding 5kg vs 5000g false positives) and best unit value."""
    init_db()
    today = local_today()
    with get_db() as conn:
        # 1. Differing pack sizes: 500g (higher sticker, lower unit) vs 250g (lower sticker, higher unit)
        cafe = create_product(conn, name="Café Pilão", target_query="cafe pilao", unit_type="kg")
        c_cafe = link_sku(
            conn,
            product_id=cafe["id"],
            store_slug="carrefour",
            sku_id="crf-cafe-500",
            title="Café Pilão Tradicional 500g",
            measurement_unit="g",
            unit_multiplier=500.0,
        )
        s_cafe = link_sku(
            conn,
            product_id=cafe["id"],
            store_slug="supernosso",
            sku_id="sn-cafe-250",
            title="Café Pilão Tradicional 250g",
            measurement_unit="g",
            unit_multiplier=250.0,
        )
        upsert_price_history(
            conn,
            sku_link_id=c_cafe["id"],
            scraped_date=today,
            in_stock=True,
            price=22.00,
            unit_price=44.00,
            unit_type="kg",
        )
        upsert_price_history(
            conn,
            sku_link_id=s_cafe["id"],
            scraped_date=today,
            in_stock=True,
            price=13.00,
            unit_price=52.00,
            unit_type="kg",
        )

        # 2. Equivalent physical pack sizes: 5kg vs 5000g -> NO variance
        arroz = create_product(conn, name="Arroz Tipo 1", target_query="arroz 5kg", unit_type="kg")
        c_arroz = link_sku(
            conn,
            product_id=arroz["id"],
            store_slug="carrefour",
            sku_id="crf-arroz-5kg",
            title="Arroz Branco 5kg",
            measurement_unit="kg",
            unit_multiplier=5.0,
        )
        a_arroz = link_sku(
            conn,
            product_id=arroz["id"],
            store_slug="atacadao",
            sku_id="atc-arroz-5000g",
            title="Arroz Branco 5000g",
            measurement_unit="g",
            unit_multiplier=5000.0,
        )
        upsert_price_history(
            conn,
            sku_link_id=c_arroz["id"],
            scraped_date=today,
            in_stock=True,
            price=25.00,
            unit_price=5.00,
            unit_type="kg",
        )
        upsert_price_history(
            conn,
            sku_link_id=a_arroz["id"],
            scraped_date=today,
            in_stock=True,
            price=24.00,
            unit_price=4.80,
            unit_type="kg",
        )

        # 3. Unparseable title pack sizes with differing unit_multiplier -> variance True
        biscoito = create_product(conn, name="Biscoito", target_query="biscoito")
        link_sku(
            conn,
            product_id=biscoito["id"],
            store_slug="carrefour",
            sku_id="crf-bisc-5",
            title="Biscoito Cream Cracker",
            unit_multiplier=5.0,
        )
        link_sku(
            conn,
            product_id=biscoito["id"],
            store_slug="supernosso",
            sku_id="sn-bisc-2",
            title="Biscoito Cream Cracker",
            unit_multiplier=2.0,
        )

        # 4. Mixed unit_price availability: best sticker (apoio, no unit_price) vs best unit_value (atacadao)
        azeite = create_product(conn, name="Azeite", target_query="azeite")
        ap_az = link_sku(
            conn,
            product_id=azeite["id"],
            store_slug="apoio",
            sku_id="ap-az",
            title="Azeite Importado",
        )
        at_az = link_sku(
            conn,
            product_id=azeite["id"],
            store_slug="atacadao",
            sku_id="at-az-500",
            title="Azeite Importado 500ml",
            measurement_unit="ml",
            unit_multiplier=500.0,
        )
        sn_az = link_sku(
            conn,
            product_id=azeite["id"],
            store_slug="supernosso",
            sku_id="sn-az-250",
            title="Azeite Importado 250ml",
            measurement_unit="ml",
            unit_multiplier=250.0,
        )
        upsert_price_history(conn, sku_link_id=ap_az["id"], scraped_date=today, in_stock=True, price=15.00)
        upsert_price_history(
            conn,
            sku_link_id=at_az["id"],
            scraped_date=today,
            in_stock=True,
            price=32.00,
            unit_price=64.00,
            unit_type="L",
        )
        upsert_price_history(
            conn,
            sku_link_id=sn_az["id"],
            scraped_date=today,
            in_stock=True,
            price=18.00,
            unit_price=72.00,
            unit_type="L",
        )

        compare = get_watchlist_compare(conn, days=30)
        by_pid = {p["product_id"]: p for p in compare["products"]}

        cafe_row = by_pid[cafe["id"]]
        assert cafe_row["has_pack_size_variance"] is True
        assert cafe_row["best_unit_value_store_slug"] == "carrefour"
        cafe_offers = {o["store_slug"]: o for o in cafe_row["offers"]}
        assert cafe_offers["carrefour"]["is_best_unit_value"] is True
        assert cafe_offers["carrefour"]["measurement_unit"] == "g"
        assert cafe_offers["carrefour"]["unit_multiplier"] == 500.0
        assert cafe_offers["supernosso"]["is_best_unit_value"] is False

        arroz_row = by_pid[arroz["id"]]
        assert arroz_row["has_pack_size_variance"] is False
        assert arroz_row["best_unit_value_store_slug"] == "atacadao"

        biscoito_row = by_pid[biscoito["id"]]
        assert biscoito_row["has_pack_size_variance"] is True
        assert biscoito_row["best_unit_value_store_slug"] is None

        azeite_row = by_pid[azeite["id"]]
        assert azeite_row["best_store_slug"] == "apoio"
        assert azeite_row["best_unit_value_store_slug"] == "atacadao"
        azeite_offers = {o["store_slug"]: o for o in azeite_row["offers"]}
        assert azeite_offers["atacadao"]["is_best_unit_value"] is True
        assert azeite_offers["supernosso"]["is_best_unit_value"] is False
        assert azeite_offers["apoio"]["is_best_unit_value"] is False


def test_expand_contract_store_rules_and_transport_cost_migration(tmp_path: Path) -> None:
    """S1C-8: Expand-Contract migrations add store rules (atacadao=250.0) & transport_cost_per_km idempotently."""
    from backend.database import get_user_settings, update_store_rules, upsert_user_settings

    # 1. Fresh DB seed checks
    fresh_db = tmp_path / "fresh_s1c8.db"
    init_db(fresh_db)
    with get_db(fresh_db) as conn:
        stores = {s["slug"]: s for s in list_stores(conn)}
        assert stores["atacadao"]["min_order_delivery"] == pytest.approx(250.0)
        assert stores["carrefour"]["min_order_delivery"] == pytest.approx(0.0)
        assert stores["carrefour"]["min_order_pickup"] == pytest.approx(0.0)
        assert stores["carrefour"]["base_delivery_fee"] is None
        assert stores["carrefour"]["free_delivery_above"] is None
        settings = get_user_settings(conn)
        assert settings["transport_cost_per_km"] == pytest.approx(1.20)

    # 2. Legacy pre-S1C-8 DB migration preserving existing rows
    legacy_db = tmp_path / "legacy_s1c7.db"
    raw_conn = sqlite3.connect(legacy_db)
    raw_conn.executescript(
        """
        CREATE TABLE stores (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            base_url TEXT NOT NULL,
            adapter_type TEXT NOT NULL DEFAULT 'vtex',
            source_type TEXT NOT NULL DEFAULT 'vtex' CHECK (source_type IN ('vtex', 'manual')),
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE user_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            home_address TEXT NOT NULL,
            cep TEXT NOT NULL,
            home_lat REAL NOT NULL,
            home_lng REAL NOT NULL,
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE store_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            store_id INTEGER NOT NULL UNIQUE REFERENCES stores(id) ON DELETE CASCADE,
            cep TEXT NOT NULL,
            pickup_point_id TEXT,
            pickup_branch_name TEXT,
            branch_address TEXT,
            branch_neighborhood TEXT,
            latitude REAL,
            longitude REAL,
            maps_url TEXT,
            seller_id TEXT NOT NULL DEFAULT '1',
            sales_channel TEXT NOT NULL DEFAULT '1',
            region_id TEXT,
            cookies_json TEXT NOT NULL DEFAULT '{}',
            user_agent TEXT,
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            target_query TEXT NOT NULL,
            unit_type TEXT,
            category TEXT,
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
            shipping_estimate TEXT,
            in_store_now INTEGER NOT NULL DEFAULT 0 CHECK (in_store_now IN (0, 1)),
            price REAL,
            list_price REAL,
            unit_price REAL,
            unit_type TEXT,
            wholesale_price REAL,
            wholesale_min_qty INTEGER,
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(sku_link_id, scraped_date)
        );
        INSERT INTO stores (id, slug, name, base_url, adapter_type, source_type)
        VALUES
            (1, 'carrefour', 'Carrefour', 'https://carrefourbrfood.vtexcommercestable.com.br', 'vtex', 'vtex'),
            (2, 'atacadao', 'Atacadão', 'https://www.atacadao.com.br', 'vtex', 'vtex');
        INSERT INTO user_settings (id, home_address, cep, home_lat, home_lng)
        VALUES (1, 'Rua Legacy, 10', '31270110', -19.8659, -43.9721);
        INSERT INTO products (id, name, target_query, unit_type, category)
        VALUES (1, 'Feijão 1kg', 'feijao 1kg', 'kg', 'Mercearia & Grãos');
        INSERT INTO sku_links (id, product_id, store_id, sku_id, title)
        VALUES (1, 1, 2, 'atc-feijao', 'Feijão 1kg');
        INSERT INTO price_history (sku_link_id, scraped_date, in_stock, in_store_now, price)
        VALUES (1, '2026-12-10', 1, 1, 7.50);
        """
    )
    raw_conn.commit()
    raw_conn.close()

    init_db(legacy_db)
    init_db(legacy_db)

    with get_db(legacy_db) as conn:
        stores = {s["slug"]: s for s in list_stores(conn)}
        assert stores["atacadao"]["min_order_delivery"] == pytest.approx(250.0)
        assert stores["carrefour"]["min_order_delivery"] == pytest.approx(0.0)
        assert get_user_settings(conn)["transport_cost_per_km"] == pytest.approx(1.20)
        assert get_user_settings(conn)["home_address"] == "Rua Legacy, 10"
        assert list_watchlist(conn)[0]["sku_links"][0]["latest_price"]["price"] == pytest.approx(7.50)

        # User overrides atacadao min_order_delivery to 0.0 and sets transport_cost_per_km = 1.75
        updated_store = update_store_rules(
            conn,
            "atacadao",
            fields_set={"min_order_delivery", "base_delivery_fee", "free_delivery_above"},
            min_order_delivery=0.0,
            base_delivery_fee=14.90,
            free_delivery_above=200.0,
        )
        assert updated_store is not None
        assert updated_store["min_order_delivery"] == pytest.approx(0.0)
        assert updated_store["base_delivery_fee"] == pytest.approx(14.90)
        assert updated_store["free_delivery_above"] == pytest.approx(200.0)

        upsert_user_settings(
            conn,
            home_address="Rua Nova, 20",
            cep="30130151",
            home_lat=-19.9367,
            home_lng=-43.9347,
            transport_cost_per_km=1.75,
        )
        # Legacy 4-arg caller without transport_cost_per_km preserves 1.75
        preserved = upsert_user_settings(
            conn,
            home_address="Rua Nova, 21",
            cep="30130151",
            home_lat=-19.9367,
            home_lng=-43.9347,
        )
        assert preserved["transport_cost_per_km"] == pytest.approx(1.75)

    # Re-running init_db must NOT clobber user edit of min_order_delivery=0.0
    init_db(legacy_db)
    with get_db(legacy_db) as conn:
        stores_after = {s["slug"]: s for s in list_stores(conn)}
        assert stores_after["atacadao"]["min_order_delivery"] == pytest.approx(0.0)
        assert stores_after["atacadao"]["base_delivery_fee"] == pytest.approx(14.90)


def test_init_db_repairs_legacy_indaia_default_coords_only_for_default_address(
    tmp_path: Path,
) -> None:
    """Expand-Contract: init_db repairs (-19.8659, -43.9721) to (-19.8634, -43.9667) only for default address."""
    from backend.database import get_user_settings, upsert_user_settings
    from backend.models import DEFAULT_HOME_ADDRESS

    db_path = tmp_path / "repair_indaia.db"
    init_db(db_path)

    # Simulate legacy DB row with default address + old Indaia coords
    with get_db(db_path) as conn:
        upsert_user_settings(
            conn,
            home_address=DEFAULT_HOME_ADDRESS,
            cep="31270110",
            home_lat=-19.8659,
            home_lng=-43.9721,
        )

    init_db(db_path)
    init_db(db_path)

    with get_db(db_path) as conn:
        repaired = get_user_settings(conn)
        assert repaired["home_lat"] == pytest.approx(-19.8634)
        assert repaired["home_lng"] == pytest.approx(-43.9667)

        # Custom address with legacy coords must NOT be overwritten
        upsert_user_settings(
            conn,
            home_address="Rua Personalizada, 99, Belo Horizonte - MG",
            cep="31270110",
            home_lat=-19.8659,
            home_lng=-43.9721,
        )

    init_db(db_path)
    with get_db(db_path) as conn:
        custom = get_user_settings(conn)
        assert custom["home_lat"] == pytest.approx(-19.8659)
        assert custom["home_lng"] == pytest.approx(-43.9721)
